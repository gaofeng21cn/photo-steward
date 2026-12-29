from __future__ import annotations

from pathlib import Path
import stat

import pytest

from tools.icloud_photo_sync.photos_backend import (
    MEDIA_SUBTYPE_PHOTO_LIVE,
    MEDIA_TYPE_IMAGE,
    OSXPhotosBackend,
    PhotosAuthorizationError,
    RESOURCE_TYPE_PAIRED_VIDEO,
    RESOURCE_TYPE_PHOTO,
)


def _write_fake_photokit_helper(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_native_photokit_backend_lists_and_exports_without_osxphotos(tmp_path: Path) -> None:
    helper = _write_fake_photokit_helper(
        tmp_path / "fake-photokit",
        """
import json, pathlib, sys

cmd = sys.argv[1]
if cmd == "list":
    print(json.dumps([
        {
            "asset_local_identifier": "UUID-A/L0/001",
            "asset_uuid": "UUID-A",
            "media_type": 1,
            "media_subtypes": 8,
            "creation_date": "2026-01-02T03:04:05Z",
            "modification_date": "2026-01-02T03:04:05Z",
            "resource_index": 0,
            "resource_type": 1,
            "original_filename": "IMG_8888.HEIC",
            "uniform_type_identifier": "public.heic",
            "file_size": 1234,
            "local_path": None,
        },
        {
            "asset_local_identifier": "UUID-A/L0/001",
            "asset_uuid": "UUID-A",
            "media_type": 1,
            "media_subtypes": 8,
            "creation_date": "2026-01-02T03:04:05Z",
            "modification_date": "2026-01-02T03:04:05Z",
            "resource_index": 1,
            "resource_type": 9,
            "original_filename": "IMG_8888.MOV",
            "uniform_type_identifier": "com.apple.quicktime-movie",
            "file_size": 5678,
            "local_path": None,
        },
    ]))
elif cmd == "export-batch":
    reqs = json.loads(sys.stdin.read())
    out = {}
    for r in reqs:
        if r["asset_local_identifier"].startswith("MISSING"):
            out[r["request_id"]] = {
                "request_id": r["request_id"],
                "output_path": None,
                "error": "asset not found",
            }
        else:
            dest = pathlib.Path(r["output_path"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(f"native-photokit-{r['resource_index']}".encode())
            out[r["request_id"]] = {
                "request_id": r["request_id"],
                "output_path": str(dest),
                "error": None,
            }
    print(json.dumps(out))
""",
    )

    backend = OSXPhotosBackend(library_path=tmp_path / "Photos.photoslibrary", helper_bin=helper)
    descriptors = backend.list_resources()
    assert len(descriptors) == 2
    assert descriptors[0].media_type == MEDIA_TYPE_IMAGE
    assert descriptors[0].media_subtypes == MEDIA_SUBTYPE_PHOTO_LIVE
    assert descriptors[0].resource_type == RESOURCE_TYPE_PHOTO
    assert descriptors[0].file_size == 1234
    assert descriptors[1].resource_type == RESOURCE_TYPE_PAIRED_VIDEO
    assert descriptors[1].file_size == 5678

    exported_still = backend.export_resource("UUID-A/L0/001", 0, tmp_path / "out" / "still.heic")
    assert exported_still.read_bytes() == b"native-photokit-0"

    batch = backend.export_resources_batch(
        [
            {
                "request_id": "live",
                "asset_local_identifier": "UUID-A/L0/001",
                "resource_index": 1,
                "output_path": str(tmp_path / "out" / "live.mov"),
            },
            {
                "request_id": "bad",
                "asset_local_identifier": "MISSING/L0/001",
                "resource_index": 0,
                "output_path": str(tmp_path / "out" / "bad.heic"),
            },
        ]
    )
    assert batch["live"]["error"] is None
    assert Path(batch["live"]["output_path"]).read_bytes() == b"native-photokit-1"
    assert batch["bad"]["output_path"] is None
    assert "asset not found" in batch["bad"]["error"]


def test_native_photokit_backend_normalizes_authorization_denial(tmp_path: Path) -> None:
    helper = _write_fake_photokit_helper(
        tmp_path / "denied-photokit",
        """
import sys
sys.stderr.write("photos authorization unavailable: PHAuthorizationStatus=2\\n")
raise SystemExit(2)
""",
    )
    backend = OSXPhotosBackend(library_path=tmp_path / "Photos.photoslibrary", helper_bin=helper)
    with pytest.raises(PhotosAuthorizationError, match="photos authorization unavailable"):
        backend.list_resources()


def test_resolve_native_backend_allows_default_library_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    helper = _write_fake_photokit_helper(tmp_path / "photo-steward-photokit", "raise SystemExit(0)\n")
    monkeypatch.setenv("PHOTO_STEWARD_PHOTOKIT_BIN", str(helper))
    lib = tmp_path / "Photos.photoslibrary"
    default_db = lib / "database" / "Photos.sqlite"
    assert OSXPhotosBackend(library_path=lib, db_path=default_db)._resolve_native_backend() is not None
    assert OSXPhotosBackend(library_path=lib, db_path=tmp_path / "custom.sqlite")._resolve_native_backend() is None
