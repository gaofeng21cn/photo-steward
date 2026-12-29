from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3

from tools.icloud_photo_sync.cli import main
from tools.icloud_photo_sync.modern_ops import (
    generate_immich_readonly_preset,
    probe_photos_library_watermark,
    scrub_mirror_shard,
)


def test_photos_watermark_detects_unchanged_and_modified_library(tmp_path: Path, capsys) -> None:
    lib_dir = tmp_path / "Test.photoslibrary" / "database"
    lib_dir.mkdir(parents=True)
    db_file = lib_dir / "Photos.sqlite"
    conn = sqlite3.connect(db_file)
    conn.execute(
        """
        CREATE TABLE ZGENERICASSET (
            Z_PK INTEGER PRIMARY KEY,
            Z_OPT INTEGER,
            ZTRASHEDSTATE INTEGER,
            ZADDEDDATE REAL,
            ZMODIFICATIONDATE REAL
        )
        """
    )
    conn.execute(
        "INSERT INTO ZGENERICASSET (Z_OPT, ZTRASHEDSTATE, ZADDEDDATE, ZMODIFICATIONDATE) VALUES (1, 0, 100.5, 200.25)"
    )
    conn.commit()
    conn.close()

    state_file = tmp_path / "watermark.json"
    first = probe_photos_library_watermark(lib_dir.parent, state_file=state_file, record=True)
    assert first["changed"] is True
    assert first["active_count"] == 1

    second = probe_photos_library_watermark(lib_dir.parent, state_file=state_file, record=False)
    assert second["changed"] is False
    assert second["watermark_sha256"] == first["watermark_sha256"]

    conn = sqlite3.connect(db_file)
    conn.execute("UPDATE ZGENERICASSET SET ZMODIFICATIONDATE = 350.75, Z_OPT = 2 WHERE Z_PK = 1")
    conn.commit()
    conn.close()

    rc = main(["watermark", "--library-path", str(lib_dir.parent), "--state-file", str(state_file), "--json"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["changed"] is True


def test_sharded_mirror_scrub_verifies_complete_weekly_coverage_and_flags_corruption(tmp_path: Path) -> None:
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    manifest: dict[str, str] = {}
    for i in range(14):
        rel = f"2026/12/IMG_{i:04d}.jpg"
        fp = mirror / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        payload = f"photo-bytes-{i}".encode("utf-8")
        fp.write_bytes(payload)
        manifest[rel] = hashlib.sha256(payload).hexdigest()

    total_checked = 0
    for idx in range(7):
        res = scrub_mirror_shard(mirror, shard_spec=f"{idx}/7", expected_manifest=manifest)
        assert res["status"] == "healthy"
        total_checked += res["checked_files"]
    assert total_checked == 14

    # Corrupt one file and ensure its shard catches the mismatch
    corrupt_rel = "2026/12/IMG_0000.jpg"
    (mirror / corrupt_rel).write_bytes(b"corrupted-bits")
    degraded_hits = 0
    for idx in range(7):
        res = scrub_mirror_shard(mirror, shard_spec=f"{idx}/7", expected_manifest=manifest)
        if res["status"] == "degraded":
            degraded_hits += 1
            assert res["corrupted"][0]["path"] == corrupt_rel
    assert degraded_hits == 1


def test_immich_readonly_preset_enforces_ro_bind_mount(tmp_path: Path) -> None:
    preset = generate_immich_readonly_preset(tmp_path / "NASPhotos", edited_root=tmp_path / "NASEdited")
    assert preset["mount_mode"] == "ro"
    assert "read_only: true" in preset["compose_override_yaml"]
    assert "/usr/src/app/external/icloud-edited" in preset["compose_override_yaml"]
    assert "quarantine" in preset["immichignore"]
    assert "@eaDir" in preset["immichignore"]


def test_photos_watermark_supports_modern_macos_zasset_schema(tmp_path: Path) -> None:
    lib_dir = tmp_path / "Modern.photoslibrary" / "database"
    lib_dir.mkdir(parents=True)
    db_file = lib_dir / "Photos.sqlite"
    conn = sqlite3.connect(db_file)
    conn.execute(
        """
        CREATE TABLE ZASSET (
            Z_PK INTEGER PRIMARY KEY,
            Z_OPT INTEGER,
            ZTRASHEDSTATE INTEGER,
            ZHIDDEN INTEGER,
            ZADDEDDATE REAL,
            ZMODIFICATIONDATE REAL
        )
        """
    )
    conn.execute(
        "INSERT INTO ZASSET (Z_OPT, ZTRASHEDSTATE, ZHIDDEN, ZADDEDDATE, ZMODIFICATIONDATE) VALUES (7, 0, 0, 818726400.0, 818726400.0)"
    )
    conn.execute(
        "INSERT INTO ZASSET (Z_OPT, ZTRASHEDSTATE, ZHIDDEN, ZADDEDDATE, ZMODIFICATIONDATE) VALUES (3, 0, 1, 818000000.0, 818000000.0)"
    )
    conn.execute(
        "INSERT INTO ZASSET (Z_OPT, ZTRASHEDSTATE, ZHIDDEN, ZADDEDDATE, ZMODIFICATIONDATE) VALUES (2, 1, 0, 817000000.0, 817000000.0)"
    )
    conn.commit()
    conn.close()

    res = probe_photos_library_watermark(lib_dir.parent)
    assert res["asset_table"] == "ZASSET"
    assert res["active_count"] == 2
    assert res["hidden_count"] == 1
    assert res["trashed_count"] == 1
    assert res["max_z_opt"] == 7
    assert res["max_modification_iso"] == "2026-12-12T00:00:00Z"
