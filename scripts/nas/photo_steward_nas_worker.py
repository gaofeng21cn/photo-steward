#!/usr/bin/env python3
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_UNSAFE_SEGMENT_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Photo Steward NAS-side maintenance.")
    parser.add_argument("--nas-home", type=Path, default=Path.home())
    parser.add_argument("--onedrive-root", type=Path)
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument("--apply-retention", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--today", type=date.fromisoformat)
    parser.add_argument("--rsync-bin", default="/usr/bin/rsync")
    parser.add_argument("--albums-manifest", type=Path)
    parser.add_argument("--albums-root", type=Path)
    parser.add_argument("--project-albums-only", action="store_true")
    return parser.parse_args()


def _sanitize_album_dir_name(title: str) -> str:
    cleaned = _UNSAFE_SEGMENT_RE.sub("_", title.strip()).strip(". ").replace("..", "_")
    return cleaned or "Untitled_Album"


def _allocate_album_filename(rel_path: str, used: set[str]) -> str:
    p = Path(rel_path)
    candidate = p.name
    if candidate not in used:
        used.add(candidate)
        return candidate
    stem, suffix = p.stem, p.suffix
    idx = 2
    while True:
        alt = f"{stem}__{idx}{suffix}"
        if alt not in used:
            used.add(alt)
            return alt
        idx += 1


def project_albums_hardlinks(
    photos_root: Path,
    albums_root: Path,
    manifest_path: Path,
    dry_run: bool = False,
) -> dict[str, object]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    albums = manifest.get("albums") if isinstance(manifest, dict) else []
    if not isinstance(albums, list):
        raise ValueError("albums manifest missing albums list")

    if not dry_run:
        albums_root.mkdir(parents=True, exist_ok=True)
    linked = 0
    unchanged = 0
    removed = 0
    missing_source = 0
    expected_targets: set[Path] = set()

    for album in albums:
        dir_name = _sanitize_album_dir_name(str(album.get("dir_name") or album.get("title") or "Untitled"))
        album_dir = albums_root / dir_name
        used_names: set[str] = set()
        for rel_str in sorted(album.get("relative_paths") or []):
            rel = Path(str(rel_str))
            if rel.is_absolute() or ".." in rel.parts:
                continue
            src = photos_root / rel
            if not src.is_file():
                missing_source += 1
                continue
            dst_name = _allocate_album_filename(rel.as_posix(), used_names)
            dst = album_dir / dst_name
            expected_targets.add(dst)
            try:
                src_stat = src.stat()
            except OSError:
                missing_source += 1
                continue
            if dst.exists() or dst.is_symlink():
                try:
                    dst_stat = dst.lstat()
                    if dst_stat.st_ino == src_stat.st_ino and dst_stat.st_dev == src_stat.st_dev:
                        unchanged += 1
                        continue
                except OSError:
                    pass
                if not dry_run:
                    dst.unlink(missing_ok=True)
            if dry_run:
                linked += 1
                continue
            album_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, dst)
                linked += 1
            except OSError as exc:
                if exc.errno in (errno.EXDEV, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EPERM, errno.EMLINK):
                    return {
                        "status": "hardlink_unsupported",
                        "reason": str(exc),
                        "linked": linked,
                        "unchanged": unchanged,
                        "removed": removed,
                        "missing_source": missing_source,
                    }
                raise

    if albums_root.is_dir():
        for dirpath, dirnames, filenames in os.walk(albums_root, topdown=False):
            cur = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "@eaDir"]
            for filename in filenames:
                if filename.startswith("."):
                    continue
                fpath = cur / filename
                if fpath not in expected_targets:
                    if not dry_run:
                        fpath.unlink(missing_ok=True)
                    removed += 1
            if cur != albums_root and not dry_run:
                try:
                    if not any(cur.iterdir()):
                        cur.rmdir()
                except OSError:
                    pass

    return {
        "status": "success",
        "albums_count": len(albums),
        "linked": linked,
        "unchanged": unchanged,
        "removed": removed,
        "missing_source": missing_source,
    }


def dated_candidates(root: Path, retention_days: int, today: date) -> list[Path]:
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or retention_days < 0:
        raise ValueError("retention_days must be a non-negative integer (>= 0)")
    cutoff = today - timedelta(days=retention_days)
    candidates: list[Path] = []
    if not root.exists():
        return candidates
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        try:
            parsed = date.fromisoformat(child.name)
        except ValueError:
            continue
        if parsed < cutoff:
            candidates.append(child)
    return candidates


def rsync_tree(source: Path, target: Path, dry_run: bool, rsync_bin: str) -> dict[str, object]:
    if not source.is_dir():
        return {
            "source": str(source),
            "target": str(target),
            "status": "missing_source",
            "exit_code": 66,
        }

    if dry_run and not target.is_dir():
        return {
            "source": str(source),
            "target": str(target),
            "status": "missing_target",
            "exit_code": 66,
        }
    target.mkdir(parents=True, exist_ok=True)
    command = [rsync_bin, "-a", "--exclude=.DS_Store"]
    if dry_run:
        command.append("--dry-run")
    command.extend([f"{source}/", f"{target}/"])
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    return {
        "source": str(source),
        "target": str(target),
        "status": "success" if proc.returncode == 0 else "failed",
        "exit_code": proc.returncode,
        "command": command,
        "stderr": proc.stderr,
    }


def main() -> int:
    args = parse_args()
    if args.retention_days < 0:
        print(f"invalid --retention-days: {args.retention_days} (must be >= 0)", file=sys.stderr)
        return 2
    now = datetime.now(timezone.utc).astimezone()
    today = args.today or now.date()
    nas_home = args.nas_home.expanduser().resolve()
    onedrive_root = (args.onedrive_root or nas_home / "OneDrive/Backup/icloud-photo-sync").expanduser().resolve()
    photos_root = nas_home / "Photos"
    quarantine_root = nas_home / "Photos_DeletedFromICloud"
    receipts_root = nas_home / "Photos_SyncLogs"

    if args.project_albums_only:
        manifest_path = (args.albums_manifest or receipts_root / "latest_albums_manifest.json").expanduser().resolve()
        albums_root = (args.albums_root or nas_home / "Photos_Albums").expanduser().resolve()
        if not manifest_path.is_file():
            print(json.dumps({"status": "failed", "reason": f"manifest not found: {manifest_path}"}))
            return 1
        result = project_albums_hardlinks(photos_root, albums_root, manifest_path, dry_run=args.dry_run)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("status") in {"success", "hardlink_unsupported"} else 1

    backup_results = [
        rsync_tree(photos_root, onedrive_root / "Photos", args.dry_run, args.rsync_bin),
        rsync_tree(quarantine_root, onedrive_root / "Photos_DeletedFromICloud", args.dry_run, args.rsync_bin),
        rsync_tree(receipts_root, onedrive_root / "Photos_SyncLogs", args.dry_run, args.rsync_bin),
    ]
    backup_status = "success" if all(item["exit_code"] == 0 for item in backup_results) else "failed"

    candidates = dated_candidates(quarantine_root, args.retention_days, today)
    deleted: list[str] = []
    retention_errors: list[dict[str, str]] = []
    retention_status = "audit_only"
    if args.apply_retention:
        retention_status = "dry_run" if args.dry_run else "success"
        if not args.dry_run:
            for candidate in candidates:
                try:
                    shutil.rmtree(candidate)
                    deleted.append(candidate.name)
                except OSError as exc:
                    retention_errors.append({"root": candidate.name, "error": str(exc)})
            if retention_errors:
                retention_status = "failed"

    overall_status = "success" if backup_status == "success" and not retention_errors else "failed"

    receipt = {
        "schema_version": 1,
        "job_id": now.strftime("nas-maintenance-%Y%m%dT%H%M%S%z"),
        "started_at": now.isoformat(),
        "finished_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "status": overall_status,
        "authority": "icloud_photos",
        "nas_role": "mirror",
        "onedrive_role": "off_site_backup",
        "worker_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "dry_run": args.dry_run,
        "backup": {
            "status": backup_status,
            "results": backup_results,
        },
        "retention": {
            "status": retention_status,
            "retention_days": args.retention_days,
            "candidate_roots": [candidate.name for candidate in candidates],
            "deleted_roots": deleted,
            "errors": retention_errors,
        },
    }

    receipt_dir = receipts_root / today.isoformat()
    receipt_path = receipt_dir / f"{receipt['job_id']}.json"
    try:
        receipt_dir.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"cannot write NAS receipt {receipt_path}: {exc}", file=sys.stderr)
        return 1
    print(receipt_path)
    return 0 if overall_status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
