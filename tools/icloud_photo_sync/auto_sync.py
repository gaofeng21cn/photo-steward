"""Low-friction tiered auto-sync coordinator for Photo Steward."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
from typing import Any, Callable

from .jobs import run_apply_job, run_plan_job
from .metadata_sync import run_metadata_sync
from .modern_ops import probe_photos_library_watermark
from .mounts import inspect_mount


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _mount_smb_headless(smb_url: str, timeout_sec: int = 30) -> bool:
    escaped = smb_url.replace("\\", "\\\\").replace('"', '\\"')
    try:
        proc = subprocess.run(
            ["osascript", "-e", f'mount volume "{escaped}"'],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _send_notification(title: str, message: str) -> None:
    esc_title = title.replace("\\", "\\\\").replace('"', '\\"')
    esc_msg = message.replace("\\", "\\\\").replace('"', '\\"')
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{esc_msg}" with title "{esc_title}"'],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _metadata_succeeded(meta_result: dict[str, Any] | None) -> bool:
    if meta_result is None:
        return True
    if not isinstance(meta_result, dict):
        return False
    if meta_result.get("status") in {"warning", "failed", "partial", "error"}:
        return False
    if meta_result.get("photokit_warning") and meta_result.get("sqlite_warning"):
        return False
    albums = meta_result.get("albums")
    if isinstance(albums, dict):
        projection = albums.get("projection")
        if isinstance(projection, dict) and projection.get("status") == "failed":
            return False
    return True


def _load_rolling_delete_ledger(
    ledger_path: Path,
    *,
    now: datetime,
    window_hours: float,
) -> list[dict[str, Any]]:
    if not ledger_path.is_file():
        return []
    try:
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = raw.get("entries") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return []
    cutoff = now - timedelta(hours=window_hours)
    kept: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        ts = _parse_iso_utc(entry.get("at"))
        if ts is None or ts < cutoff:
            continue
        try:
            count = max(0, int(entry.get("count", 0)))
            nbytes = max(0, int(entry.get("bytes", 0)))
        except (TypeError, ValueError):
            continue
        kept.append({
            "at": entry["at"],
            "count": count,
            "bytes": nbytes,
            "plan_id": str(entry.get("plan_id") or ""),
        })
    return kept


def _record_rolling_delete(
    ledger_path: Path,
    *,
    now: datetime,
    window_hours: float,
    count: int,
    nbytes: int,
    plan_id: str,
) -> None:
    if count <= 0 and nbytes <= 0:
        return
    entries = _load_rolling_delete_ledger(ledger_path, now=now, window_hours=window_hours)
    entries.append({
        "at": now.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "count": max(0, int(count)),
        "bytes": max(0, int(nbytes)),
        "plan_id": plan_id,
    })
    _atomic_write_json(ledger_path, {"window_hours": window_hours, "entries": entries})


def _has_pending_plan(status_dir: Path) -> bool:
    plan_status = status_dir / "latest_plan.json"
    if not plan_status.is_file():
        return False
    try:
        data = json.loads(plan_status.read_text(encoding="utf-8"))
        return bool(data.get("pending_plan_dir"))
    except (OSError, json.JSONDecodeError):
        return False


def run_auto_sync(
    *,
    library_path: Path,
    db_path: Path | None,
    nas_root: Path,
    deleted_root: Path,
    logs_root: Path,
    state_db: Path,
    status_dir: Path,
    stage_dir: Path,
    nas_mount_root: Path,
    expected_nas_filesystem: str = "smbfs",
    max_auto_delete_count: int = 30,
    max_auto_delete_bytes: int = 2_147_483_648,
    rolling_window_hours: float = 24.0,
    max_rolling_auto_delete_count: int | None = None,
    max_rolling_auto_delete_bytes: int | None = None,
    smb_url: str | None = None,
    auto_mount: bool = False,
    nas_ssh_host: str | None = None,
    nas_home_path: str | None = None,
    edited_root: Path | None = None,
    albums_root: Path | None = None,
    export_metadata: bool = True,
    include_edited: bool = True,
    project_albums: bool = True,
    force: bool = False,
    dry_run: bool = False,
    notify: bool = False,
    watermark_probe: Callable[..., dict[str, Any]] = probe_photos_library_watermark,
    mount_probe: Callable[..., dict[str, Any]] = inspect_mount,
    mount_runner: Callable[[str], bool] = _mount_smb_headless,
    plan_job_runner: Callable[..., Path] = run_plan_job,
    apply_job_runner: Callable[..., Path] = run_apply_job,
    metadata_sync_runner: Callable[..., dict[str, Any]] = run_metadata_sync,
    notifier: Callable[[str, str], None] = _send_notification,
) -> dict[str, Any]:
    """Run watermark-gated, threshold-guarded single-flight auto-sync."""
    status_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_db.parent / "auto_sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {
                "status": "skipped_locked",
                "checked_at": _utc_now_iso(),
                "exit_code": 0,
                "reason": "another auto_sync process holds auto_sync.lock",
            }

        status_file = status_dir / "latest_auto_sync.json"
        watermark_file = status_dir / "photos_watermark.json"

        def persist(payload: dict[str, Any]) -> dict[str, Any]:
            payload.setdefault("checked_at", _utc_now_iso())
            _atomic_write_json(status_file, payload)
            return payload

        try:
            wm = watermark_probe(db_path or library_path, state_file=watermark_file, record=False)
        except Exception as exc:  # noqa: BLE001
            return persist({
                "status": "failed",
                "exit_code": 1,
                "stage": "watermark",
                "error": str(exc),
            })

        if not wm.get("changed", True) and not force and not _has_pending_plan(status_dir):
            return persist({
                "status": "noop_unchanged",
                "exit_code": 0,
                "watermark_sha256": wm.get("watermark_sha256"),
                "active_count": wm.get("active_count"),
            })

        mount_ok = False
        mount_error = ""
        try:
            mount_probe(nas_mount_root, expected_filesystems=(expected_nas_filesystem,), require_writable=True)
            mount_ok = True
        except Exception as exc:  # noqa: BLE001
            mount_error = str(exc)

        if not mount_ok and auto_mount and smb_url:
            if mount_runner(smb_url):
                try:
                    mount_probe(nas_mount_root, expected_filesystems=(expected_nas_filesystem,), require_writable=True)
                    mount_ok = True
                    mount_error = ""
                except Exception as exc:  # noqa: BLE001
                    mount_error = str(exc)
            else:
                mount_error = f"headless SMB mount failed for {smb_url}"

        if not mount_ok:
            return persist({
                "status": "deferred_mount_offline",
                "exit_code": 75,
                "reason": mount_error or "NAS mount unavailable",
                "watermark_sha256": wm.get("watermark_sha256"),
            })

        try:
            plan_dir = plan_job_runner(
                library_path=library_path,
                db_path=db_path,
                nas_root=nas_root,
                logs_root=logs_root,
                state_db=state_db,
                stage_dir=stage_dir,
                status_dir=status_dir,
                nas_mount_root=nas_mount_root,
                expected_nas_filesystem=expected_nas_filesystem,
            )
            summary = json.loads((Path(plan_dir) / "plan_summary.json").read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return persist({
                "status": "failed",
                "exit_code": 1,
                "stage": "plan",
                "error": str(exc),
            })

        mirror_count = int(summary.get("mirror_count", 0))
        delete_count = int(summary.get("delete_count", 0))
        delete_bytes = int(summary.get("delete_bytes", 0))
        unresolved_count = int(summary.get("unresolved_count", 0))

        def maybe_run_metadata() -> dict[str, Any] | None:
            if not (export_metadata or include_edited or project_albums):
                return None
            return metadata_sync_runner(
                library_path=library_path,
                db_path=db_path,
                nas_root=nas_root,
                quarantine_root=deleted_root,
                receipts_root=logs_root,
                state_db=state_db,
                status_dir=status_dir,
                stage_dir=stage_dir,
                edited_root=edited_root,
                albums_root=albums_root,
                nas_ssh_host=nas_ssh_host,
                nas_home_path=nas_home_path,
                enable_xmp=export_metadata,
                enable_edited=include_edited,
                enable_albums=project_albums,
                dry_run=dry_run,
            )

        if mirror_count == 0 and delete_count == 0 and unresolved_count == 0:
            meta_result = None
            try:
                meta_result = maybe_run_metadata()
            except Exception as exc:  # noqa: BLE001
                meta_result = {"status": "warning", "error": str(exc)}
            meta_ok = _metadata_succeeded(meta_result)
            watermark_recorded = False
            if not dry_run and meta_ok:
                watermark_probe(db_path or library_path, state_file=watermark_file, record=True)
                watermark_recorded = True
            return persist({
                "status": "in_sync",
                "exit_code": 0,
                "plan_dir": str(plan_dir),
                "summary": summary,
                "metadata": meta_result,
                "metadata_retry_pending": not meta_ok,
                "watermark_recorded": watermark_recorded,
                "watermark_sha256": wm.get("watermark_sha256"),
            })

        now_utc = datetime.now(timezone.utc)
        delete_ledger_file = status_dir / "auto_delete_ledger.json"
        effective_rolling_count = (
            max_auto_delete_count if max_rolling_auto_delete_count is None else max_rolling_auto_delete_count
        )
        effective_rolling_bytes = (
            max_auto_delete_bytes if max_rolling_auto_delete_bytes is None else max_rolling_auto_delete_bytes
        )
        recent_deletes = _load_rolling_delete_ledger(
            delete_ledger_file,
            now=now_utc,
            window_hours=rolling_window_hours,
        )
        recent_delete_count = sum(item["count"] for item in recent_deletes)
        recent_delete_bytes = sum(item["bytes"] for item in recent_deletes)
        projected_delete_count = recent_delete_count + delete_count
        projected_delete_bytes = recent_delete_bytes + delete_bytes

        hold_reasons: list[str] = []
        if unresolved_count > 0:
            hold_reasons.append(f"unresolved_count={unresolved_count}")
        if delete_count > max_auto_delete_count:
            hold_reasons.append(f"delete_count={delete_count}>{max_auto_delete_count}")
        if delete_bytes > max_auto_delete_bytes:
            hold_reasons.append(f"delete_bytes={delete_bytes}>{max_auto_delete_bytes}")
        if delete_count > 0 and projected_delete_count > effective_rolling_count:
            hold_reasons.append(f"rolling_delete_count={projected_delete_count}>{effective_rolling_count}")
        if delete_bytes > 0 and projected_delete_bytes > effective_rolling_bytes:
            hold_reasons.append(f"rolling_delete_bytes={projected_delete_bytes}>{effective_rolling_bytes}")
        if dry_run:
            hold_reasons.append("dry_run")

        if hold_reasons:
            if notify and not dry_run:
                notifier(
                    "Photo Steward 待审计划",
                    f"发现 +{mirror_count} / 待隔离 -{delete_count} / 未决 {unresolved_count}（{', '.join(hold_reasons)}）",
                )
            return persist({
                "status": "held_for_review",
                "exit_code": 0,
                "plan_dir": str(plan_dir),
                "summary": summary,
                "hold_reasons": hold_reasons,
                "watermark_sha256": wm.get("watermark_sha256"),
            })

        try:
            receipt_path = apply_job_runner(
                plan_dir=Path(plan_dir),
                nas_root=nas_root,
                deleted_root=deleted_root,
                state_db=state_db,
                status_dir=status_dir,
                library_path=library_path,
                db_path=db_path,
                nas_mount_root=nas_mount_root,
                expected_nas_filesystem=expected_nas_filesystem,
            )
            receipt = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return persist({
                "status": "failed",
                "exit_code": 1,
                "stage": "apply",
                "plan_dir": str(plan_dir),
                "error": str(exc),
            })

        if receipt.get("status") != "success":
            return persist({
                "status": "failed",
                "exit_code": 1,
                "stage": "apply_receipt",
                "plan_dir": str(plan_dir),
                "receipt_path": str(receipt_path),
                "receipt_status": receipt.get("status"),
            })

        deleted_summary = receipt.get("deleted") if isinstance(receipt.get("deleted"), dict) else {}
        applied_delete_count = int(deleted_summary.get("moved", delete_count))
        applied_delete_bytes = int(deleted_summary.get("bytes", delete_bytes))
        _record_rolling_delete(
            delete_ledger_file,
            now=datetime.now(timezone.utc),
            window_hours=rolling_window_hours,
            count=applied_delete_count,
            nbytes=applied_delete_bytes,
            plan_id=str(receipt.get("plan_id") or summary.get("plan_id") or ""),
        )

        meta_result = None
        try:
            meta_result = maybe_run_metadata()
        except Exception as exc:  # noqa: BLE001
            meta_result = {"status": "warning", "error": str(exc)}

        meta_ok = _metadata_succeeded(meta_result)
        watermark_recorded = False
        if meta_ok:
            watermark_probe(db_path or library_path, state_file=watermark_file, record=True)
            watermark_recorded = True
        if notify:
            notifier(
                "Photo Steward 已自动同步",
                f"新增镜像 {mirror_count} 张，隔离 {delete_count} 张",
            )
        return persist({
            "status": "auto_applied",
            "exit_code": 0,
            "plan_dir": str(plan_dir),
            "receipt_path": str(receipt_path),
            "summary": summary,
            "receipt": receipt,
            "metadata": meta_result,
            "metadata_retry_pending": not meta_ok,
            "watermark_recorded": watermark_recorded,
            "watermark_sha256": wm.get("watermark_sha256"),
        })
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()
