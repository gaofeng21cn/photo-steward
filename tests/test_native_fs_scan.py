from __future__ import annotations

import os
from pathlib import Path

import pytest

from tools.icloud_photo_sync.fingerprint import FingerprintService
from tools.icloud_photo_sync.folder_sync import _collect_tree, _python_collect_tree
from tools.icloud_photo_sync.native_scan import resolve_opl_fs_scan_bin
from tools.icloud_photo_sync.state import StateStore


def test_native_collect_tree_matches_python_reference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "photos_root"
    (root / "2026" / "12").mkdir(parents=True)
    (root / "2026" / "12" / "IMG_0001.JPG").write_bytes(b"img-bytes-0001")
    (root / "2026" / "12" / ".DS_Store").write_bytes(b"ignored")
    os.symlink("IMG_0001.JPG", root / "2026" / "12" / "alias.JPG")
    os.symlink("../../../../outside_secret", root / "2026" / "12" / "bad_escape")

    py_files, py_dirs, py_unresolved = _python_collect_tree(root)
    cur_files, cur_dirs, cur_unresolved = _collect_tree(root)
    assert cur_files == py_files
    assert cur_dirs == py_dirs
    assert cur_unresolved == py_unresolved

    monkeypatch.setenv("OPL_FS_SCAN_DISABLE", "1")
    assert resolve_opl_fs_scan_bin() is None
    fb_files, fb_dirs, fb_unresolved = _collect_tree(root)
    assert fb_files == py_files
    assert fb_dirs == py_dirs
    assert fb_unresolved == py_unresolved


def test_fingerprint_service_batch_prewarm(tmp_path: Path) -> None:
    nas = tmp_path / "nas"
    nas.mkdir()
    entries: list[tuple[str, Path]] = []
    for idx in range(6):
        p = nas / f"photo_{idx}.bin"
        p.write_bytes(f"payload-{idx}".encode("utf-8") * 64)
        entries.append((p.name, p))

    store = StateStore(tmp_path / "state.sqlite3")
    try:
        svc = FingerprintService(store)
        warmed = svc.prewarm_batch("nas", entries)
        if resolve_opl_fs_scan_bin() is not None:
            assert warmed == 6
        for key, path in entries:
            fp = svc.fingerprint_path("nas", key, path)
            assert len(fp.sha256) == 64
            assert fp.bytes_count == path.stat().st_size
    finally:
        store.close()
