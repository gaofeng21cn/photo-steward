from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3

from tools.icloud_photo_sync.apply import execute_apply
from tools.icloud_photo_sync.fingerprint import FingerprintService
from tools.icloud_photo_sync.metadata_sync import (
    MANAGED_XMP_MARKER,
    build_albums_manifest,
    project_albums_hardlinks,
    read_sqlite_metadata,
    sync_edited_renditions,
    sync_xmp_sidecars,
)
from tools.icloud_photo_sync.runtime import _iter_nas_files
from tools.icloud_photo_sync.state import StateStore
from tools.icloud_photo_sync.utils import file_state_token, sha256_file


def test_iter_nas_files_ignores_xmp_and_apply_moves_companion_sidecar(tmp_path: Path) -> None:
    nas = tmp_path / "nas"
    deleted = tmp_path / "deleted"
    plan_dir = tmp_path / "plan"
    (nas / "2026/08").mkdir(parents=True)
    plan_dir.mkdir(parents=True)
    media = nas / "2026/08/IMG_0001.JPG"
    media.write_bytes(b"jpeg-bytes")
    sidecar = nas / "2026/08/IMG_0001.JPG.xmp"
    sidecar.write_text("<xmp/>", encoding="utf-8")

    store = StateStore(tmp_path / "state.sqlite3")
    nas_files = _iter_nas_files(nas, FingerprintService(store))
    store.close()
    assert [f.relative_path for f in nas_files] == ["2026/08/IMG_0001.JPG"]

    (plan_dir / "plan_summary.json").write_text(json.dumps({"plan_id": "p1"}), encoding="utf-8")
    (plan_dir / "mirror_to_nas.json").write_text(json.dumps({"items": []}), encoding="utf-8")
    (plan_dir / "move_to_nas_deleted_pool.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "relative_path": "2026/08/IMG_0001.JPG",
                        "sha256": sha256_file(media),
                        "bytes": media.stat().st_size,
                        "state_token": file_state_token(media),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    receipt = execute_apply(plan_dir, nas, deleted)
    assert receipt["status"] == "success"
    assert not media.exists()
    assert not sidecar.exists()
    assert list(deleted.rglob("IMG_0001.JPG.xmp"))


def test_xmp_sidecar_sync_is_idempotent_and_preserves_unmanaged(tmp_path: Path) -> None:
    nas = tmp_path / "nas"
    (nas / "2026/01").mkdir(parents=True)
    img1 = nas / "2026/01/A.jpg"
    img2 = nas / "2026/01/B.jpg"
    img1.write_bytes(b"aaa")
    img2.write_bytes(b"bbb")
    unmanaged = nas / "2026/01/B.jpg.xmp"
    unmanaged.write_text("<custom-user-xmp/>", encoding="utf-8")

    bindings = {"u1:0:A.jpg": "2026/01/A.jpg", "u2:0:B.jpg": "2026/01/B.jpg"}
    merged = {
        "u1": {
            "is_favorite": True,
            "title": "Sunset",
            "description": "Nice & warm",
            "keywords": ["travel"],
            "albums": ["Trip"],
            "creation_date": "2026-01-02T03:04:05Z",
        },
        "u2": {"is_favorite": False, "title": None, "description": None, "keywords": [], "albums": []},
    }

    r1 = sync_xmp_sidecars(nas_root=nas, bindings=bindings, merged_assets=merged)
    assert r1 == {"written": 1, "unchanged": 0, "removed": 0, "missing_media": 0}
    text = (nas / "2026/01/A.jpg.xmp").read_text(encoding="utf-8")
    assert MANAGED_XMP_MARKER in text
    assert 'xmp:Rating="5"' in text
    assert "Nice &amp; warm" in text
    assert "<rdf:li>Trip</rdf:li>" in text
    assert unmanaged.read_text(encoding="utf-8") == "<custom-user-xmp/>"

    r2 = sync_xmp_sidecars(nas_root=nas, bindings=bindings, merged_assets=merged)
    assert r2["unchanged"] == 1 and r2["written"] == 0

    merged["u1"] = {"is_favorite": False, "title": None, "description": None, "keywords": [], "albums": []}
    r3 = sync_xmp_sidecars(nas_root=nas, bindings=bindings, merged_assets=merged)
    assert r3["removed"] == 1
    assert not (nas / "2026/01/A.jpg.xmp").exists()
    assert unmanaged.exists()


def test_edited_renditions_export_and_quarantine_stale(tmp_path: Path) -> None:
    edited = tmp_path / "edited"
    quarantine = tmp_path / "quarantine"
    stage = tmp_path / "stage"
    state_file = tmp_path / "edited_state.json"
    edited.mkdir()
    stale = edited / "2025/01/OLD__edited.jpg"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")

    class FakeBackend:
        def export_edited_batch(self, requests: list[dict]) -> dict[str, dict]:
            out = {}
            for req in requests:
                p = Path(req["output_path"])
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"edited-pixels")
                out[req["request_id"]] = {"request_id": req["request_id"], "output_path": str(p), "error": None}
            return out

    bindings = {"u1:0:IMG_1.HEIC": "2026/05/IMG_1.HEIC"}
    merged = {
        "u1": {
            "local_identifier": "u1/L0/001",
            "has_edited": True,
            "edited_filename": "IMG_1.JPG",
            "edited_file_size": 13,
            "modification_date": "2026-05-01T00:00:00Z",
        }
    }
    res1 = sync_edited_renditions(
        edited_root=edited,
        quarantine_root=quarantine,
        bindings=bindings,
        merged_assets=merged,
        backend=FakeBackend(),  # type: ignore[arg-type]
        state_file=state_file,
        stage_dir=stage,
    )
    assert res1["exported"] == 1 and res1["quarantined"] == 1 and res1["failed"] == 0
    assert (edited / "2026/05/IMG_1__edited.JPG").read_bytes() == b"edited-pixels"
    assert not stale.exists()
    assert list(quarantine.rglob("OLD__edited.jpg"))

    res2 = sync_edited_renditions(
        edited_root=edited,
        quarantine_root=quarantine,
        bindings=bindings,
        merged_assets=merged,
        backend=FakeBackend(),  # type: ignore[arg-type]
        state_file=state_file,
        stage_dir=stage,
    )
    assert res2["skipped_unchanged"] == 1 and res2["exported"] == 0


def test_album_hardlink_projection_and_sqlite_reader(tmp_path: Path) -> None:
    photos = tmp_path / "Photos"
    albums_root = tmp_path / "Photos_Albums"
    (photos / "2026/06").mkdir(parents=True)
    still = photos / "2026/06/IMG_9.HEIC"
    mov = photos / "2026/06/IMG_9.MOV"
    still.write_bytes(b"still")
    mov.write_bytes(b"mov")

    manifest = build_albums_manifest(
        albums=[{"album_id": "a1", "title": "Family/2026", "asset_uuids": ["u9"]}],
        bindings={"u9:0:IMG_9.HEIC": "2026/06/IMG_9.HEIC", "u9:1:IMG_9.MOV": "2026/06/IMG_9.MOV"},
    )
    manifest_path = tmp_path / "albums.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    p1 = project_albums_hardlinks(photos_root=photos, albums_root=albums_root, manifest_path=manifest_path)
    assert p1["status"] == "success" and p1["linked"] == 2
    dst_still = albums_root / "Family_2026" / "IMG_9.HEIC"
    assert dst_still.stat().st_ino == still.stat().st_ino
    assert still.stat().st_nlink == 2

    # Remove album and confirm stale hardlink is cleaned without deleting source.
    manifest_path.write_text(json.dumps({"albums": []}), encoding="utf-8")
    p2 = project_albums_hardlinks(photos_root=photos, albums_root=albums_root, manifest_path=manifest_path)
    assert p2["removed"] == 2
    assert still.is_file() and mov.is_file()

    # Verify read_sqlite_metadata dynamic schema discovery
    lib_db = tmp_path / "Test.photoslibrary" / "database" / "Photos.sqlite"
    lib_db.parent.mkdir(parents=True)
    conn = sqlite3.connect(lib_db)
    conn.executescript(
        """
        CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZFAVORITE INTEGER, ZTRASHEDSTATE INTEGER);
        CREATE TABLE ZADDITIONALASSETATTRIBUTES (Z_PK INTEGER PRIMARY KEY, ZASSET INTEGER, ZTITLE TEXT, ZASSETDESCRIPTION INTEGER);
        CREATE TABLE ZASSETDESCRIPTION (Z_PK INTEGER PRIMARY KEY, ZLONGDESCRIPTION TEXT);
        CREATE TABLE ZKEYWORD (Z_PK INTEGER PRIMARY KEY, ZTITLE TEXT);
        CREATE TABLE Z_1KEYWORDS (Z_1ASSETATTRIBUTES INTEGER, Z_53KEYWORDS INTEGER);
        CREATE TABLE ZGENERICALBUM (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZTITLE TEXT, ZKIND INTEGER, ZTRASHEDSTATE INTEGER);
        CREATE TABLE Z_33KEYASSETS (Z_33ALBUMSBEINGKEYASSETS INTEGER, Z_3KEYASSETS INTEGER);
        CREATE TABLE Z_34ASSETS (Z_34ALBUMS INTEGER, Z_3ASSETS INTEGER);
        INSERT INTO ZASSET VALUES (1, 'UUID-1', 1, 0);
        INSERT INTO ZASSETDESCRIPTION VALUES (10, 'Beach sunset');
        INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (100, 1, 'Golden', 10);
        INSERT INTO ZKEYWORD VALUES (5, 'vacation');
        INSERT INTO Z_1KEYWORDS VALUES (100, 5);
        INSERT INTO ZGENERICALBUM VALUES (20, 'ALB-1', 'Summer', 2, 0);
        INSERT INTO Z_34ASSETS VALUES (20, 1);
        """
    )
    conn.commit()
    conn.close()
    meta = read_sqlite_metadata(lib_db)
    assert meta["assets"]["UUID-1"]["is_favorite"] is True
    assert meta["assets"]["UUID-1"]["title"] == "Golden"
    assert meta["assets"]["UUID-1"]["description"] == "Beach sunset"
    assert meta["assets"]["UUID-1"]["keywords"] == ["vacation"]
    assert meta["assets"]["UUID-1"]["albums"] == ["Summer"]
    assert meta["albums"][0]["title"] == "Summer"


def test_run_metadata_sync_end_to_end_with_state_store(tmp_path: Path) -> None:
    from tools.icloud_photo_sync.metadata_sync import run_metadata_sync

    nas = tmp_path / "nas"
    photos = nas / "Photos"
    albums = nas / "Photos_Albums"
    quarantine = nas / "Quarantine"
    receipts = nas / "Receipts"
    state_dir = tmp_path / "state"
    (photos / "2026/07").mkdir(parents=True)
    img = photos / "2026/07/DEMO.JPG"
    img.write_bytes(b"demo")
    state_db = state_dir / "state.sqlite3"
    store = StateStore(state_db)
    store.upsert_bindings({"UUID-E2E:0:DEMO.JPG": "2026/07/DEMO.JPG"}, "p-e2e")
    store.close()

    lib_db = tmp_path / "Lib.photoslibrary" / "database" / "Photos.sqlite"
    lib_db.parent.mkdir(parents=True)
    conn = sqlite3.connect(lib_db)
    conn.executescript(
        """
        CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZFAVORITE INTEGER, ZTRASHEDSTATE INTEGER);
        CREATE TABLE ZGENERICALBUM (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZTITLE TEXT, ZKIND INTEGER, ZTRASHEDSTATE INTEGER);
        CREATE TABLE Z_34ASSETS (Z_34ALBUMS INTEGER, Z_3ASSETS INTEGER);
        INSERT INTO ZASSET VALUES (1, 'UUID-E2E', 1, 0);
        INSERT INTO ZGENERICALBUM VALUES (2, 'ALB-E2E', 'Trips', 2, 0);
        INSERT INTO Z_34ASSETS VALUES (2, 1);
        """
    )
    conn.commit()
    conn.close()

    class DeniedBackend:
        def list_metadata(self):
            raise RuntimeError("photos authorization unavailable")

    res = run_metadata_sync(
        library_path=lib_db.parent.parent,
        db_path=lib_db,
        nas_root=photos,
        quarantine_root=quarantine,
        receipts_root=receipts,
        state_db=state_db,
        status_dir=state_dir / "status",
        stage_dir=tmp_path / "stage",
        albums_root=albums,
        enable_edited=False,
        photos_backend=DeniedBackend(),  # type: ignore[arg-type]
    )
    assert res["binding_count"] == 1
    assert res["xmp"]["written"] == 1
    assert res["albums"]["projection"]["linked"] == 1
    assert (albums / "Trips" / "DEMO.JPG").stat().st_ino == img.stat().st_ino
