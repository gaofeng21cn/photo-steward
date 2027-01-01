import hashlib
import json
from pathlib import Path

from tools.icloud_photo_sync.apply import execute_apply


def _state_token(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"


def test_execute_apply_moves_delete_candidates_and_copies_new_files(tmp_path: Path) -> None:
    nas_root = tmp_path / "Photos"
    deleted_root = tmp_path / "Photos_DeletedFromICloud"
    plan_dir = tmp_path / "plan"
    source_dir = tmp_path / "source"

    (nas_root / "2024" / "10").mkdir(parents=True)
    deleted_root.mkdir()
    plan_dir.mkdir()
    source_dir.mkdir()

    obsolete = nas_root / "2024" / "10" / "EXTRA.JPG"
    obsolete.write_bytes(b"obsolete")
    source = source_dir / "IMG_1002.JPG"
    source.write_bytes(b"new-photo")

    delete_manifest = {
        "items": [
            {
                "relative_path": "2024/10/EXTRA.JPG",
                "sha256": "b80cd861051aa5903ae63197c8a1e586800bfb3c45b8e3ab44e5892aa93f5975",
                "bytes": 8,
                "state_token": _state_token(obsolete),
            }
        ]
    }
    mirror_manifest = {
        "items": [
            {
                "resource_key": "asset-2:0:IMG_1002.JPG",
                "asset_local_identifier": "asset-2/L0/001",
                "resource_index": 0,
                "original_filename": "IMG_1002.JPG",
                "target_relative_path": "2024/10/IMG_1002.JPG",
                "sha256": "e6adb9d8170e72455af0bd0213571a746d7ac6b2897b1cc1389013c887db2063",
                "bytes": 9,
                "source_kind": "local_file",
                "source_path": str(source),
                "source_state_token": _state_token(source),
            }
        ]
    }

    summary = {"plan_id": "plan-1"}

    (plan_dir / "move_to_nas_deleted_pool.json").write_text(json.dumps(delete_manifest), encoding="utf-8")
    (plan_dir / "mirror_to_nas.json").write_text(json.dumps(mirror_manifest), encoding="utf-8")
    (plan_dir / "plan_summary.json").write_text(json.dumps(summary), encoding="utf-8")

    receipt = execute_apply(
        plan_dir=plan_dir,
        nas_root=nas_root,
        deleted_root=deleted_root,
    )

    assert receipt["deleted"]["moved"] == 1
    assert receipt["deleted"]["bytes"] == 8
    assert receipt["mirrored"]["copied"] == 1
    assert receipt["mirrored"]["bytes"] == 9
    assert (deleted_root / receipt["deleted_pool_relative_root"] / "2024" / "10" / "EXTRA.JPG").exists()
    assert (nas_root / "2024" / "10" / "IMG_1002.JPG").read_bytes() == b"new-photo"


def test_execute_apply_skips_delete_when_guard_fails(tmp_path: Path) -> None:
    nas_root = tmp_path / "Photos"
    deleted_root = tmp_path / "Photos_DeletedFromICloud"
    plan_dir = tmp_path / "plan"

    (nas_root / "2024" / "10").mkdir(parents=True)
    deleted_root.mkdir()
    plan_dir.mkdir()

    obsolete = nas_root / "2024" / "10" / "EXTRA.JPG"
    obsolete.write_bytes(b"changed")

    delete_manifest = {
        "items": [
            {
                "relative_path": "2024/10/EXTRA.JPG",
                "sha256": "wrong-hash",
                "bytes": 7,
                "state_token": "stale-token",
            }
        ]
    }
    (plan_dir / "move_to_nas_deleted_pool.json").write_text(json.dumps(delete_manifest), encoding="utf-8")
    (plan_dir / "mirror_to_nas.json").write_text(json.dumps({"items": []}), encoding="utf-8")
    (plan_dir / "plan_summary.json").write_text(json.dumps({"plan_id": "plan-2"}), encoding="utf-8")

    receipt = execute_apply(
        plan_dir=plan_dir,
        nas_root=nas_root,
        deleted_root=deleted_root,
    )

    assert receipt["deleted"]["guard_failed"] == 1
    assert obsolete.exists()


def test_execute_apply_accepts_legacy_manifests_without_bytes(tmp_path: Path) -> None:
    nas_root = tmp_path / "Photos"
    deleted_root = tmp_path / "Photos_DeletedFromICloud"
    plan_dir = tmp_path / "plan"
    source_dir = tmp_path / "source"
    nas_root.mkdir()
    deleted_root.mkdir()
    plan_dir.mkdir()
    source_dir.mkdir()

    source = source_dir / "IMG_1003.JPG"
    source.write_bytes(b"legacy")

    mirror_manifest = {
        "items": [
            {
                "resource_key": "asset-3:0:IMG_1003.JPG",
                "target_relative_path": "2024/10/IMG_1003.JPG",
                "sha256": hashlib.sha256(b"legacy").hexdigest(),
                "source_kind": "local_file",
                "source_path": str(source),
                "source_state_token": _state_token(source),
            }
        ]
    }
    (plan_dir / "move_to_nas_deleted_pool.json").write_text(
        json.dumps({"items": []}), encoding="utf-8"
    )
    (plan_dir / "mirror_to_nas.json").write_text(
        json.dumps(mirror_manifest), encoding="utf-8"
    )
    (plan_dir / "plan_summary.json").write_text(
        json.dumps({"plan_id": "legacy-plan"}), encoding="utf-8"
    )

    receipt = execute_apply(
        plan_dir=plan_dir,
        nas_root=nas_root,
        deleted_root=deleted_root,
    )

    assert receipt["status"] == "success"
    assert receipt["mirrored"]["copied"] == 1
    assert receipt["mirrored"]["bytes"] == 0


def test_execute_apply_defers_deletes_when_mirror_verification_fails(tmp_path: Path) -> None:
    nas_root = tmp_path / "Photos"
    deleted_root = tmp_path / "Photos_DeletedFromICloud"
    plan_dir = tmp_path / "plan"
    source_dir = tmp_path / "source"
    (nas_root / "2024" / "10").mkdir(parents=True)
    deleted_root.mkdir()
    plan_dir.mkdir()
    source_dir.mkdir()

    orig = nas_root / "2024" / "10" / "OLD_PATH.JPG"
    orig.write_bytes(b"original-photo")
    bad_source = source_dir / "CORRUPT.JPG"
    bad_source.write_bytes(b"corrupted")

    delete_manifest = {
        "items": [
            {
                "relative_path": "2024/10/OLD_PATH.JPG",
                "sha256": hashlib.sha256(b"original-photo").hexdigest(),
                "bytes": len(b"original-photo"),
                "state_token": _state_token(orig),
            }
        ]
    }
    mirror_manifest = {
        "items": [
            {
                "resource_key": "asset-9:0:OLD_PATH.JPG",
                "target_relative_path": "2024/10/NEW_PATH.JPG",
                "sha256": hashlib.sha256(b"expected-good").hexdigest(),
                "bytes": len(b"expected-good"),
                "source_kind": "local_file",
                "source_path": str(bad_source),
                "source_state_token": _state_token(bad_source),
            }
        ]
    }
    (plan_dir / "move_to_nas_deleted_pool.json").write_text(json.dumps(delete_manifest), encoding="utf-8")
    (plan_dir / "mirror_to_nas.json").write_text(json.dumps(mirror_manifest), encoding="utf-8")
    (plan_dir / "plan_summary.json").write_text(json.dumps({"plan_id": "plan-defer"}), encoding="utf-8")

    receipt = execute_apply(plan_dir=plan_dir, nas_root=nas_root, deleted_root=deleted_root)

    assert receipt["status"] == "partial"
    assert receipt["mirrored"]["guard_failed"] == 1
    assert receipt["deleted"]["moved"] == 0
    assert receipt["deleted"]["deferred"] == 1
    assert orig.exists()
    assert orig.read_bytes() == b"original-photo"
    assert not (deleted_root / receipt["deleted_pool_relative_root"] / "2024" / "10" / "OLD_PATH.JPG").exists()


def test_execute_apply_replaces_conflict_atomically_and_keeps_backup_in_pool(tmp_path: Path) -> None:
    nas_root = tmp_path / "Photos"
    deleted_root = tmp_path / "Photos_DeletedFromICloud"
    plan_dir = tmp_path / "plan"
    source_dir = tmp_path / "source"
    (nas_root / "2024" / "10").mkdir(parents=True)
    deleted_root.mkdir()
    plan_dir.mkdir()
    source_dir.mkdir()

    target = nas_root / "2024" / "10" / "SAME.JPG"
    target.write_bytes(b"old-version")
    sidecar = nas_root / "2024" / "10" / "SAME.JPG.xmp"
    sidecar.write_text("old-xmp", encoding="utf-8")
    good_source = source_dir / "SAME.JPG"
    good_source.write_bytes(b"new-version")

    delete_manifest = {
        "items": [
            {
                "relative_path": "2024/10/SAME.JPG",
                "sha256": hashlib.sha256(b"old-version").hexdigest(),
                "bytes": len(b"old-version"),
                "state_token": _state_token(target),
            }
        ]
    }
    mirror_manifest = {
        "items": [
            {
                "resource_key": "asset-10:0:SAME.JPG",
                "target_relative_path": "2024/10/SAME.JPG",
                "sha256": hashlib.sha256(b"new-version").hexdigest(),
                "bytes": len(b"new-version"),
                "source_kind": "local_file",
                "source_path": str(good_source),
                "source_state_token": _state_token(good_source),
            }
        ]
    }
    (plan_dir / "move_to_nas_deleted_pool.json").write_text(json.dumps(delete_manifest), encoding="utf-8")
    (plan_dir / "mirror_to_nas.json").write_text(json.dumps(mirror_manifest), encoding="utf-8")
    (plan_dir / "plan_summary.json").write_text(json.dumps({"plan_id": "plan-conflict-ok"}), encoding="utf-8")

    receipt = execute_apply(plan_dir=plan_dir, nas_root=nas_root, deleted_root=deleted_root)

    assert receipt["status"] == "success"
    assert receipt["mirrored"]["copied"] == 1
    assert receipt["deleted"]["moved"] == 1
    assert target.read_bytes() == b"new-version"
    pool_dir = deleted_root / receipt["deleted_pool_relative_root"] / "2024" / "10"
    assert (pool_dir / "SAME.JPG").read_bytes() == b"old-version"
    assert (pool_dir / "SAME.JPG.xmp").read_text(encoding="utf-8") == "old-xmp"


def test_execute_apply_keeps_original_on_failed_conflict_replacement(tmp_path: Path) -> None:
    nas_root = tmp_path / "Photos"
    deleted_root = tmp_path / "Photos_DeletedFromICloud"
    plan_dir = tmp_path / "plan"
    source_dir = tmp_path / "source"
    (nas_root / "2024" / "10").mkdir(parents=True)
    deleted_root.mkdir()
    plan_dir.mkdir()
    source_dir.mkdir()

    target = nas_root / "2024" / "10" / "SAME.JPG"
    target.write_bytes(b"old-version")
    bad_source = source_dir / "SAME.JPG"
    bad_source.write_bytes(b"bad-bytes")

    delete_manifest = {
        "items": [
            {
                "relative_path": "2024/10/SAME.JPG",
                "sha256": hashlib.sha256(b"old-version").hexdigest(),
                "bytes": len(b"old-version"),
                "state_token": _state_token(target),
            }
        ]
    }
    mirror_manifest = {
        "items": [
            {
                "resource_key": "asset-11:0:SAME.JPG",
                "target_relative_path": "2024/10/SAME.JPG",
                "sha256": hashlib.sha256(b"new-version").hexdigest(),
                "bytes": len(b"new-version"),
                "source_kind": "local_file",
                "source_path": str(bad_source),
                "source_state_token": _state_token(bad_source),
            }
        ]
    }
    (plan_dir / "move_to_nas_deleted_pool.json").write_text(json.dumps(delete_manifest), encoding="utf-8")
    (plan_dir / "mirror_to_nas.json").write_text(json.dumps(mirror_manifest), encoding="utf-8")
    (plan_dir / "plan_summary.json").write_text(json.dumps({"plan_id": "plan-conflict-fail"}), encoding="utf-8")

    receipt = execute_apply(plan_dir=plan_dir, nas_root=nas_root, deleted_root=deleted_root)

    assert receipt["status"] == "partial"
    assert receipt["mirrored"]["guard_failed"] == 1
    assert receipt["deleted"]["moved"] == 0
    assert target.read_bytes() == b"old-version"
