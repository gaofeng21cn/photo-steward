from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess


def resolve_opl_fs_scan_bin() -> str | None:
    if os.environ.get("OPL_FS_SCAN_DISABLE", "").strip().lower() in {"1", "true", "yes"}:
        return None
    repo_root = Path(__file__).resolve().parents[2]
    candidates: list[Path] = []
    env_bin = os.environ.get("OPL_FS_SCAN_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    runtime_root = os.environ.get("PHOTO_STEWARD_RUNTIME_ROOT", "").strip()
    if runtime_root:
        candidates.append(Path(runtime_root).expanduser() / "bin" / "opl-fs-scan")
    candidates.append(repo_root / "bin" / "opl-fs-scan")
    candidates.append(repo_root / "native" / "opl-fs-scan" / "target" / "release" / "opl-fs-scan")
    candidates.append(Path.home() / ".local" / "bin" / "opl-fs-scan")
    which_bin = shutil.which("opl-fs-scan")
    if which_bin:
        candidates.append(Path(which_bin))
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def native_collect_tree(root: Path) -> tuple[dict[str, dict], set[str], list[dict]] | None:
    bin_path = resolve_opl_fs_scan_bin()
    if not bin_path:
        return None
    try:
        proc = subprocess.run(
            [bin_path, "collect-tree", "--root", str(root)],
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    files_list = payload.get("files_list")
    dirs_list = payload.get("directories")
    unresolved = payload.get("unresolved")
    if not isinstance(files_list, list) or not isinstance(dirs_list, list) or not isinstance(unresolved, list):
        return None
    files: dict[str, dict] = {}
    for entry in files_list:
        if isinstance(entry, dict) and isinstance(entry.get("normalized_relative_path"), str):
            files[entry["normalized_relative_path"]] = entry
    return files, {str(d) for d in dirs_list}, unresolved


def native_hash_batch(paths: list[Path]) -> dict[str, tuple[str, int]] | None:
    if not paths:
        return {}
    bin_path = resolve_opl_fs_scan_bin()
    if not bin_path:
        return None
    req = json.dumps({"paths": [str(p) for p in paths]}, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [bin_path, "hash-batch"],
            input=req,
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None
    out: dict[str, tuple[str, int]] = {}
    for row in rows:
        if (
            isinstance(row, dict)
            and row.get("error") is None
            and isinstance(row.get("path"), str)
            and isinstance(row.get("sha256"), str)
        ):
            out[row["path"]] = (row["sha256"], int(row.get("size") or 0))
    return out
