from __future__ import annotations

from pathlib import Path
import sqlite3

from tools.icloud_photo_sync.photos_backend import (
    MEDIA_SUBTYPE_PHOTO_LIVE,
    MEDIA_TYPE_IMAGE,
    MEDIA_TYPE_VIDEO,
    OSXPhotosBackend,
    RESOURCE_TYPE_PAIRED_VIDEO,
    RESOURCE_TYPE_PHOTO,
    RESOURCE_TYPE_VIDEO,
    SQLitePhotosBackend,
)


def _create_synthetic_library(tmp_path: Path) -> Path:
    lib = tmp_path / "Synth.photoslibrary"
    (lib / "database").mkdir(parents=True)
    (lib / "originals" / "A").mkdir(parents=True)
    (lib / "originals" / "B").mkdir(parents=True)
    (lib / "resources" / "renders" / "A").mkdir(parents=True)
    (lib / "resources" / "renders" / "B").mkdir(parents=True)

    # Local originals & live paired MOV
    (lib / "originals" / "A" / "UUID-IMG.heic").write_bytes(b"img-orig")
    (lib / "originals" / "A" / "UUID-IMG_3.mov").write_bytes(b"live-mov")
    (lib / "originals" / "B" / "UUID-VID.mov").write_bytes(b"vid-orig")
    # Local edited renders
    (lib / "resources" / "renders" / "A" / "UUID-IMG_1_201_a.jpeg").write_bytes(b"img-edited")
    (lib / "resources" / "renders" / "B" / "UUID-VID_2_0_a.mov").write_bytes(b"vid-edited")

    db = lib / "database" / "Photos.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE ZASSET (
            Z_PK INTEGER PRIMARY KEY,
            ZUUID TEXT,
            ZDIRECTORY TEXT,
            ZFILENAME TEXT,
            ZKIND INTEGER,
            ZKINDSUBTYPE INTEGER,
            ZTRASHEDSTATE INTEGER,
            ZHIDDEN INTEGER,
            ZVISIBILITYSTATE INTEGER,
            ZBUNDLESCOPE INTEGER,
            ZADJUSTMENTSSTATE INTEGER,
            ZFAVORITE INTEGER,
            ZDATECREATED REAL,
            ZMODIFICATIONDATE REAL,
            ZLATITUDE REAL,
            ZLONGITUDE REAL
        );
        CREATE TABLE ZADDITIONALASSETATTRIBUTES (
            Z_PK INTEGER PRIMARY KEY,
            ZASSET INTEGER,
            ZORIGINALFILENAME TEXT,
            ZORIGINALFILESIZE INTEGER
        );
        INSERT INTO ZASSET VALUES (1, 'UUID-IMG', 'A', 'UUID-IMG.heic', 0, 2, 0, 0, 0, 0, 55, 1, 800000000.0, 800001000.0, 23.1, 113.2);
        INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (10, 1, 'IMG_1001.HEIC', 8);
        INSERT INTO ZASSET VALUES (2, 'UUID-VID', 'B', 'UUID-VID.mov', 1, 0, 0, 0, 0, 0, 10, 0, 800002000.0, 800002500.0, -180.0, -180.0);
        INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (20, 2, 'CLIP_2002.MOV', 8);
        -- Excluded assets: trashed, hidden, burst non-picked (visibility=2), cloud shared album (bundle_scope=2)
        INSERT INTO ZASSET VALUES (3, 'UUID-TRASH', 'A', 'missing.jpg', 0, 0, 1, 0, 0, 0, 0, 0, 800000000.0, 800000000.0, NULL, NULL);
        INSERT INTO ZASSET VALUES (4, 'UUID-HID', 'A', 'missing.jpg', 0, 0, 0, 1, 0, 0, 0, 0, 800000000.0, 800000000.0, NULL, NULL);
        INSERT INTO ZASSET VALUES (5, 'UUID-BURST', 'A', 'missing.jpg', 0, 0, 0, 0, 2, 0, 0, 0, 800000000.0, 800000000.0, NULL, NULL);
        INSERT INTO ZASSET VALUES (6, 'UUID-SHARED', 'A', 'missing.jpg', 0, 0, 0, 0, 0, 2, 0, 0, 800000000.0, 800000000.0, NULL, NULL);
        """
    )
    conn.commit()
    conn.close()
    return lib


def test_sqlite_photos_backend_lists_originals_live_mov_and_filters_hidden_shared(tmp_path: Path) -> None:
    lib = _create_synthetic_library(tmp_path)
    backend = SQLitePhotosBackend(lib)
    items = backend.list_resources()
    assert len(items) == 3

    still, paired, video = items
    assert still.asset_uuid == "UUID-IMG"
    assert still.media_type == MEDIA_TYPE_IMAGE
    assert still.media_subtypes == MEDIA_SUBTYPE_PHOTO_LIVE
    assert still.resource_type == RESOURCE_TYPE_PHOTO
    assert still.original_filename == "IMG_1001.HEIC"
    assert still.local_path == str(lib / "originals" / "A" / "UUID-IMG.heic")

    assert paired.asset_uuid == "UUID-IMG"
    assert paired.resource_index == 1
    assert paired.resource_type == RESOURCE_TYPE_PAIRED_VIDEO
    assert paired.original_filename == "IMG_1001.MOV"
    assert paired.local_path == str(lib / "originals" / "A" / "UUID-IMG_3.mov")

    assert video.asset_uuid == "UUID-VID"
    assert video.media_type == MEDIA_TYPE_VIDEO
    assert video.resource_type == RESOURCE_TYPE_VIDEO
    assert video.local_path == str(lib / "originals" / "B" / "UUID-VID.mov")


def test_sqlite_photos_backend_metadata_and_edited_export(tmp_path: Path) -> None:
    lib = _create_synthetic_library(tmp_path)
    backend = SQLitePhotosBackend(lib)
    meta = backend.list_metadata()
    img_meta = meta["assets"]["UUID-IMG"]
    vid_meta = meta["assets"]["UUID-VID"]
    assert img_meta["is_favorite"] is True
    assert img_meta["has_edited"] is True
    assert img_meta["edited_filename"] == "UUID-IMG_1_201_a.jpeg"
    assert img_meta["latitude"] == 23.1
    assert vid_meta["has_edited"] is True
    assert vid_meta["edited_filename"] == "UUID-VID_2_0_a.mov"
    assert vid_meta["latitude"] is None

    out_img = tmp_path / "out" / "img_edited.jpeg"
    out_vid = tmp_path / "out" / "vid_edited.mov"
    res = backend.export_edited_batch(
        [
            {"request_id": "i", "asset_local_identifier": "UUID-IMG/L0/001", "output_path": str(out_img)},
            {"request_id": "v", "asset_local_identifier": "UUID-VID/L0/001", "output_path": str(out_vid)},
        ]
    )
    assert res["i"]["error"] is None and out_img.read_bytes() == b"img-edited"
    assert res["v"]["error"] is None and out_vid.read_bytes() == b"vid-edited"


def test_sqlite_backend_gracefully_reports_photokit_auth_error_on_fallback(tmp_path: Path) -> None:
    from tools.icloud_photo_sync.photos_backend import PhotosAuthorizationError

    lib = _create_synthetic_library(tmp_path)

    class DeniedFallback:
        def export_edited_batch(self, requests):
            raise PhotosAuthorizationError("PHAuthorizationStatus=2")

        def export_resources_batch(self, requests):
            raise PhotosAuthorizationError("PHAuthorizationStatus=2")

    backend = SQLitePhotosBackend(lib, fallback_exporter=DeniedFallback())  # type: ignore[arg-type]
    out_local = tmp_path / "out" / "local_edited.jpeg"
    res = backend.export_edited_batch(
        [
            {"request_id": "ok", "asset_local_identifier": "UUID-IMG/L0/001", "output_path": str(out_local)},
            {"request_id": "missing", "asset_local_identifier": "UUID-MISSING/L0/001", "output_path": str(tmp_path / "out" / "m.jpg")},
        ]
    )
    assert res["ok"]["error"] is None and out_local.read_bytes() == b"img-edited"
    assert "PHAuthorizationStatus=2" in res["missing"]["error"]


def test_osxphotos_backend_auto_selects_sqlite_when_library_present(tmp_path: Path, monkeypatch) -> None:
    lib = _create_synthetic_library(tmp_path)
    monkeypatch.delenv("PHOTO_STEWARD_PHOTOS_BACKEND", raising=False)
    auto = OSXPhotosBackend(library_path=lib, db_path=lib / "database" / "Photos.sqlite")
    assert isinstance(auto._resolve_sqlite_backend(), SQLitePhotosBackend)
    assert len(auto.list_resources()) == 3

    # Explicit helper_bin must still bypass SQLite auto-selection for PhotoKit tests.
    explicit = OSXPhotosBackend(library_path=lib, helper_bin=tmp_path / "fake-photokit")
    assert explicit._resolve_sqlite_backend() is None
