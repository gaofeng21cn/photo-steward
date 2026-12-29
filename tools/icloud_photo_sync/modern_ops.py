"""Modern incremental watermark, sharded NAS scrub, and read-only Immich external library presets."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _resolve_photos_sqlite(library_or_db: Path) -> Path:
    target = library_or_db.expanduser().resolve(strict=False)
    if target.is_file():
        return target
    candidate = target / "database" / "Photos.sqlite"
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"Photos.sqlite not found at {target}")


COREDATA_EPOCH_OFFSET = 978307200.0


def _coredata_ts_to_iso(value: float) -> str | None:
    if value <= 0:
        return None
    try:
        dt = datetime.fromtimestamp(value + COREDATA_EPOCH_OFFSET, tz=timezone.utc)
        return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        return None


def probe_photos_library_watermark(
    library_or_db: Path,
    *,
    state_file: Path | None = None,
    record: bool = False,
) -> dict[str, Any]:
    """Read ZASSET / ZGENERICASSET change watermark read-only (including WAL) to skip unchanged full scans."""
    db_file = _resolve_photos_sqlite(library_or_db)
    uri = f"file:{db_file.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        asset_table = ""
        cols: set[str] = set()
        for candidate_table in ("ZASSET", "ZGENERICASSET"):
            candidate_cols = {
                row[1]
                for row in conn.execute(f"PRAGMA table_info({candidate_table})").fetchall()
            }
            if candidate_cols:
                asset_table = candidate_table
                cols = candidate_cols
                break
        if not asset_table:
            raise ValueError(f"Neither ZASSET nor ZGENERICASSET table found in {db_file}")

        where_clause = "WHERE COALESCE(ZTRASHEDSTATE, 0) = 0" if "ZTRASHEDSTATE" in cols else ""
        mod_expr = "MAX(COALESCE(ZMODIFICATIONDATE, 0))" if "ZMODIFICATIONDATE" in cols else "0"
        add_expr = "MAX(COALESCE(ZADDEDDATE, 0))" if "ZADDEDDATE" in cols else "0"
        opt_expr = "MAX(COALESCE(Z_OPT, 0))" if "Z_OPT" in cols else "0"
        trashed_count = 0
        if "ZTRASHEDSTATE" in cols:
            trashed_row = conn.execute(
                f"SELECT COUNT(*) FROM {asset_table} WHERE COALESCE(ZTRASHEDSTATE, 0) != 0"
            ).fetchone()
            trashed_count = int(trashed_row[0] or 0) if trashed_row else 0

        hidden_count = 0
        if "ZHIDDEN" in cols:
            hidden_where = (
                "WHERE COALESCE(ZTRASHEDSTATE, 0) = 0 AND COALESCE(ZHIDDEN, 0) != 0"
                if "ZTRASHEDSTATE" in cols
                else "WHERE COALESCE(ZHIDDEN, 0) != 0"
            )
            hidden_row = conn.execute(
                f"SELECT COUNT(*) FROM {asset_table} {hidden_where}"
            ).fetchone()
            hidden_count = int(hidden_row[0] or 0) if hidden_row else 0

        row = conn.execute(
            f"SELECT COUNT(*), {mod_expr}, {add_expr}, {opt_expr} FROM {asset_table} {where_clause}"
        ).fetchone()
        active_count = int(row[0] or 0) if row else 0
        max_mod = float(row[1] or 0.0) if row else 0.0
        max_added = float(row[2] or 0.0) if row else 0.0
        max_opt = int(row[3] or 0) if row else 0
    finally:
        conn.close()

    token_raw = json.dumps(
        {
            "active_count": active_count,
            "trashed_count": trashed_count,
            "hidden_count": hidden_count,
            "max_modification_date": round(max_mod, 6),
            "max_added_date": round(max_added, 6),
            "max_z_opt": max_opt,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    watermark_digest = hashlib.sha256(token_raw.encode("utf-8")).hexdigest()

    previous_digest: str | None = None
    if state_file is not None and state_file.is_file():
        try:
            prev = json.loads(state_file.read_text(encoding="utf-8"))
            previous_digest = prev.get("watermark_sha256")
        except (OSError, json.JSONDecodeError):
            previous_digest = None

    changed = previous_digest != watermark_digest
    payload: dict[str, Any] = {
        "db_path": str(db_file),
        "asset_table": asset_table,
        "checked_at": _utc_now_iso(),
        "active_count": active_count,
        "trashed_count": trashed_count,
        "hidden_count": hidden_count,
        "max_modification_date": round(max_mod, 6),
        "max_modification_iso": _coredata_ts_to_iso(max_mod),
        "max_added_date": round(max_added, 6),
        "max_added_iso": _coredata_ts_to_iso(max_added),
        "max_z_opt": max_opt,
        "watermark_sha256": watermark_digest,
        "previous_watermark_sha256": previous_digest,
        "changed": changed,
        "recorded": False,
    }
    if record and state_file is not None:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(state_file)
        payload["recorded"] = True
        payload["state_file"] = str(state_file)
    return payload


def parse_shard_spec(spec: str) -> tuple[int, int]:
    parts = spec.strip().split("/")
    if len(parts) != 2:
        raise ValueError("Shard must be formatted as INDEX/TOTAL (e.g. 0/7 or 1/7)")
    idx, total = int(parts[0]), int(parts[1])
    if total < 1 or idx < 0 or idx >= total:
        raise ValueError(f"Invalid shard bounds: {spec} (require 0 <= INDEX < TOTAL)")
    return idx, total


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _shard_for_rel(rel_posix: str, shard_total: int) -> int:
    digest = hashlib.sha256(rel_posix.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return val % shard_total


def scrub_mirror_shard(
    mirror_root: Path,
    *,
    shard_spec: str = "0/7",
    expected_manifest: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify deterministic shard of NAS mirror files without saturating full-disk SMB I/O."""
    root = mirror_root.expanduser().resolve(strict=False)
    if not root.is_dir():
        raise FileNotFoundError(f"Mirror root directory does not exist: {root}")
    shard_index, shard_total = parse_shard_spec(shard_spec)

    checked_files = 0
    checked_bytes = 0
    corrupted: list[dict[str, str]] = []
    missing: list[str] = []
    zero_byte: list[str] = []

    if expected_manifest is not None:
        for rel_posix, expected_sha in sorted(expected_manifest.items()):
            if _shard_for_rel(rel_posix, shard_total) != shard_index:
                continue
            target = root / rel_posix
            if not target.is_file():
                missing.append(rel_posix)
                continue
            size = target.stat().st_size
            checked_files += 1
            checked_bytes += size
            if size == 0:
                zero_byte.append(rel_posix)
            actual_sha = _file_sha256(target)
            norm_expected = expected_sha.removeprefix("sha256:")
            if norm_expected and actual_sha != norm_expected:
                corrupted.append({
                    "path": rel_posix,
                    "expected_sha256": norm_expected,
                    "actual_sha256": actual_sha,
                })
    else:
        for file_path in sorted(root.rglob("*")):
            if not file_path.is_file() or file_path.name.startswith("."):
                continue
            rel_posix = file_path.relative_to(root).as_posix()
            if _shard_for_rel(rel_posix, shard_total) != shard_index:
                continue
            size = file_path.stat().st_size
            checked_files += 1
            checked_bytes += size
            if size == 0:
                zero_byte.append(rel_posix)
            _ = _file_sha256(file_path)

    healthy = not corrupted and not missing and not zero_byte
    return {
        "status": "healthy" if healthy else "degraded",
        "mirror_root": str(root),
        "shard": f"{shard_index}/{shard_total}",
        "checked_at": _utc_now_iso(),
        "checked_files": checked_files,
        "checked_bytes": checked_bytes,
        "missing": missing,
        "corrupted": corrupted,
        "zero_byte": zero_byte,
    }


def generate_immich_readonly_preset(
    mirror_root: Path,
    *,
    container_mount_path: str = "/usr/src/app/external/icloud-mirror",
    edited_root: Path | None = None,
    edited_container_mount_path: str = "/usr/src/app/external/icloud-edited",
) -> dict[str, str]:
    """Generate a strict read-only Immich External Library compose override & ignore rules."""
    host_path = mirror_root.expanduser().resolve(strict=False).as_posix()
    lines = [
        "# Generated by photo-steward immich-preset (iCloud Photos remains sole write authority)",
        "services:",
        "  immich-server:",
        "    volumes:",
        "      - type: bind",
        f'        source: "{host_path}"',
        f'        target: "{container_mount_path}"',
        "        read_only: true",
    ]
    result: dict[str, str] = {
        "host_mirror_root": host_path,
        "container_mount_path": container_mount_path,
        "mount_mode": "ro",
    }
    if edited_root is not None:
        edited_host_path = edited_root.expanduser().resolve(strict=False).as_posix()
        lines.extend([
            "      - type: bind",
            f'        source: "{edited_host_path}"',
            f'        target: "{edited_container_mount_path}"',
            "        read_only: true",
        ])
        result["host_edited_root"] = edited_host_path
        result["edited_container_mount_path"] = edited_container_mount_path
    lines.append("")
    compose_override = "\n".join(lines)
    immich_ignore = "\n".join([
        "# Exclude Photo Steward quarantine, staging, receipts, and Synology @eaDir from Immich indexing",
        "**/.DS_Store",
        "**/@eaDir/**",
        "**/.photo-steward*/**",
        "**/quarantine/**",
        "**/deleted_pool/**",
        "**/staging/**",
        "",
    ])
    result["compose_override_yaml"] = compose_override
    result["immichignore"] = immich_ignore
    return result
