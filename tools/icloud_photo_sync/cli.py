from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import sqlite3
import sys
from pathlib import Path

from .config import (
    ConfigError,
    activate_config,
    load_config,
    resolve_config_path,
    write_default_config,
    write_setup_config,
)
from .deleted_pool import prune_deleted_pool
from .folder_sync import apply_folder_plan, plan_folder_sync
from .google_review import apply_google_review_rebucket, plan_google_review_rebucket
from .jobs import (
    record_job_failure,
    run_apply_job,
    run_deleted_pool_job,
    run_onedrive_backup_job,
    run_plan_job,
    run_todo_plan_job,
)
from .auto_sync import run_auto_sync
from .metadata_sync import run_metadata_sync
from .mounts import MountContractError, inspect_mount
from .modern_ops import (
    generate_immich_readonly_preset,
    probe_photos_library_watermark,
    scrub_mirror_shard,
)
from .onedrive import run_onedrive_backup
from .plan_details import build_plan_details
from .review import apply_reviewed_plan, plan_view, status_view
from .runtime import run_apply, run_plan
from . import installation



def _add_nas_mount_contract(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--nas-mount-root", type=Path)
    parser.add_argument("--expected-nas-filesystem")


def _preflight_nas(args: argparse.Namespace) -> dict:
    return inspect_mount(
        args.nas_mount_root,
        expected_filesystems=(args.expected_nas_filesystem,),
        require_writable=True,
    )


def _preflight_or_report(args: argparse.Namespace) -> dict | None:
    try:
        return _preflight_nas(args)
    except MountContractError as exc:
        print(f"NAS mount unavailable: {exc}", file=sys.stderr)
        return None


def _load_status_bundle(status_dir: Path, scope: str) -> dict:
    job_names = {
        "photo": ("plan", "apply", "deleted_pool", "onedrive"),
        "todo": ("todo_plan",),
        "all": ("plan", "apply", "deleted_pool", "onedrive", "todo_plan"),
    }[scope]
    jobs = {}
    for job_name in job_names:
        path = status_dir / f"latest_{job_name}.json"
        if path.exists():
            jobs[job_name] = json.loads(path.read_text(encoding="utf-8"))
    return {"scope": scope, "status_dir": str(status_dir), "jobs": jobs}


def _print_receipt_result(receipt_path: Path) -> int:
    print(receipt_path)
    payload = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    return 0 if payload.get("status") == "success" else 1


def _apply_config_defaults(args: argparse.Namespace, config) -> None:
    defaults = config.cli_defaults()
    common_fields = (
        "library_path",
        "db_path",
        "nas_mount_root",
        "nas_root",
        "deleted_root",
        "state_db",
        "status_dir",
        "stage_dir",
        "expected_nas_filesystem",
    )
    for field in common_fields:
        if hasattr(args, field) and getattr(args, field) is None:
            setattr(args, field, defaults[field])

    if hasattr(args, "logs_root") and args.logs_root is None:
        if args.command in {"folder-plan", "todo-plan", "todo-plan-job"}:
            args.logs_root = defaults["folder_logs_root"]
        elif args.command == "google-review-plan":
            args.logs_root = defaults["google_review_logs_root"]
        else:
            args.logs_root = defaults["logs_root"]

    if args.command == "backup-onedrive" and args.onedrive_root is None:
        args.onedrive_root = defaults["onedrive_root"]

    if args.command == "todo-plan-job":
        for field in ("source_root", "target_root", "review_root"):
            if getattr(args, field) is None:
                setattr(args, field, defaults[field])

    if args.command in {"todo-plan"}:
        for field in ("source_root", "target_root", "review_root"):
            if getattr(args, field) is None:
                setattr(args, field, defaults[field])

    if args.command == "auto-sync":
        for field in (
            "max_auto_delete_count",
            "max_auto_delete_bytes",
            "smb_url",
            "nas_ssh_host",
            "nas_home_path",
            "edited_root",
            "albums_root",
        ):
            if getattr(args, field) is None:
                setattr(args, field, defaults[field])

    if args.command == "sync-metadata":
        for field in ("nas_ssh_host", "nas_home_path", "edited_root", "albums_root"):
            if getattr(args, field) is None:
                setattr(args, field, defaults[field])


def _require_arguments(args: argparse.Namespace) -> None:
    required_fields = {
        "preflight": ("nas_mount_root", "expected_nas_filesystem"),
        "status": ("status_dir",),
        "record-failure": ("status_dir",),
        "latest-plan": ("logs_root",),
        "pending-plan": ("status_dir",),
        "review-view": ("nas_root", "deleted_root"),
        "apply-reviewed-plan": ("nas_root", "deleted_root", "state_db", "status_dir", "nas_mount_root", "expected_nas_filesystem"),
        "plan-details": ("nas_root",),
        "plan": (
            "library_path",
            "db_path",
            "nas_root",
            "logs_root",
            "state_db",
            "stage_dir",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "apply": ("nas_root", "deleted_root", "state_db", "nas_mount_root", "expected_nas_filesystem"),
        "plan-job": (
            "library_path",
            "db_path",
            "nas_root",
            "logs_root",
            "state_db",
            "status_dir",
            "stage_dir",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "apply-job": (
            "nas_root",
            "deleted_root",
            "state_db",
            "status_dir",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "prune-deleted-pool": (
            "deleted_root",
            "logs_root",
            "status_dir",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "backup-onedrive": (
            "nas_root",
            "deleted_root",
            "logs_root",
            "status_dir",
            "onedrive_root",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "folder-plan": ("source_root", "target_root", "review_root", "logs_root"),
        "google-review-plan": (
            "review_root",
            "nas_root",
            "logs_root",
            "state_db",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "todo-plan": ("source_root", "target_root", "review_root", "logs_root"),
        "todo-plan-job": ("source_root", "target_root", "review_root", "logs_root", "status_dir"),
        "auto-sync": (
            "library_path",
            "db_path",
            "nas_root",
            "deleted_root",
            "logs_root",
            "state_db",
            "status_dir",
            "stage_dir",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
        "sync-metadata": (
            "library_path",
            "db_path",
            "nas_root",
            "deleted_root",
            "logs_root",
            "state_db",
            "status_dir",
            "stage_dir",
            "nas_mount_root",
            "expected_nas_filesystem",
        ),
    }
    missing = [field for field in required_fields.get(args.command, ()) if getattr(args, field, None) is None]
    if missing:
        raise ConfigError(
            "missing configuration for "
            + ", ".join(missing)
            + "; complete config.toml or provide the explicit CLI options"
        )


def _handle_config_command(args: argparse.Namespace) -> int:
    config_path = resolve_config_path(args.config)
    if args.config_action == "path":
        print(config_path)
        return 0
    if args.config_action == "init":
        written_path = write_default_config(config_path, force=args.force)
        activate_config(written_path)
        print(written_path)
        return 0
    if args.config_action == "setup":
        written_path = write_setup_config(
            config_path,
            library_path=args.photos_library,
            nas_photos_path=args.nas_photos,
            force=args.force,
        )
        print(written_path)
        return 0
    if args.config_action == "activate":
        load_config(config_path)
        print(activate_config(config_path))
        return 0
    if args.config_action == "validate":
        print(json.dumps(load_config(config_path).summary(), ensure_ascii=False, indent=2))
        return 0
    return 1


def _latest_plan_dir(logs_root: Path) -> Path:
    candidates: list[tuple[int, Path]] = []
    for summary_path in logs_root.glob("*/**/plan_summary.json"):
        try:
            json.loads(summary_path.read_text(encoding="utf-8"))
            candidates.append((summary_path.stat().st_mtime_ns, summary_path.parent))
        except (OSError, json.JSONDecodeError):
            continue
    if not candidates:
        raise ConfigError(f"no readable plan_summary.json found under {logs_root}")
    return max(candidates, key=lambda candidate: candidate[0])[1]


def _non_negative_int(raw: str) -> int:
    value = int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="photo-steward")
    parser.add_argument(
        "--config",
        type=Path,
        help="private config.toml path; overrides PHOTO_STEWARD_CONFIG and the default user path",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    installation.configure_parser(subparsers.add_parser("installation", help="inspect and manage software installations without reading photo data"))

    config_parser = subparsers.add_parser("config", help="create, validate, or locate the private configuration")
    config_subparsers = config_parser.add_subparsers(dest="config_action", required=True)
    config_subparsers.add_parser("path")
    config_init_parser = config_subparsers.add_parser("init")
    config_init_parser.add_argument("--force", action="store_true")
    config_setup_parser = config_subparsers.add_parser(
        "setup",
        help="create a private profile from a Photos library and a mounted NAS photo directory",
    )
    config_setup_parser.add_argument("--photos-library", type=Path, required=True)
    config_setup_parser.add_argument("--nas-photos", type=Path, required=True)
    config_setup_parser.add_argument("--force", action="store_true")
    config_subparsers.add_parser("activate")
    config_subparsers.add_parser("validate")

    preflight_parser = subparsers.add_parser("preflight")
    _add_nas_mount_contract(preflight_parser)

    status_parser = subparsers.add_parser("status")
    status_parser.add_argument("--status-dir", type=Path)
    status_parser.add_argument("--scope", choices=("photo", "todo", "all"), default="photo")
    status_parser.add_argument("--format", choices=("json", "markdown"), default="json")
    status_parser.add_argument("--view", action="store_true")

    record_failure_parser = subparsers.add_parser("record-failure")
    record_failure_parser.add_argument("--status-dir", type=Path)
    record_failure_parser.add_argument("--job-name", required=True)
    record_failure_parser.add_argument("--message", required=True)
    record_failure_parser.add_argument("--exit-code", type=int, required=True)

    latest_plan_parser = subparsers.add_parser("latest-plan")
    latest_plan_parser.add_argument("--logs-root", type=Path)

    pending_plan_parser = subparsers.add_parser(
        "pending-plan",
        help="read the current plan awaiting review from the status owner",
    )
    pending_plan_parser.add_argument("--status-dir", type=Path)
    pending_plan_parser.add_argument("--nas-root", type=Path)
    pending_plan_parser.add_argument("--deleted-root", type=Path)
    pending_plan_parser.add_argument("--view", action="store_true")
    pending_plan_parser.add_argument("--plan-dir", default="", help="reopen this exact plan instead of the pending pointer")

    plan_details_parser = subparsers.add_parser(
        "plan-details",
        help="read the user-facing review projection for one exact plan",
    )
    plan_details_parser.add_argument("--plan-dir", type=Path, required=True)
    plan_details_parser.add_argument("--nas-root", type=Path)
    plan_details_parser.add_argument("--deleted-root", type=Path)

    review_view_parser = subparsers.add_parser("review-view", help="read the owner-owned shared review projection")
    review_view_parser.add_argument("--plan-dir", type=Path, required=True)
    review_view_parser.add_argument("--nas-root", type=Path)
    review_view_parser.add_argument("--deleted-root", type=Path)

    apply_reviewed_parser = subparsers.add_parser("apply-reviewed-plan", help="apply one exact reviewed plan")
    apply_reviewed_parser.add_argument("--plan-dir", type=Path, required=True)
    apply_reviewed_parser.add_argument("--plan-revision", required=True)
    apply_reviewed_parser.add_argument("--request-id", required=True)
    apply_reviewed_parser.add_argument("--contribution", action="store_true", help="return the shared contribution transport envelope")
    apply_reviewed_parser.add_argument("--nas-root", type=Path)
    apply_reviewed_parser.add_argument("--deleted-root", type=Path)
    apply_reviewed_parser.add_argument("--library-path", type=Path)
    apply_reviewed_parser.add_argument("--db-path", type=Path)
    apply_reviewed_parser.add_argument("--state-db", type=Path)
    apply_reviewed_parser.add_argument("--status-dir", type=Path)
    _add_nas_mount_contract(apply_reviewed_parser)

    plan_parser = subparsers.add_parser("plan")
    plan_parser.add_argument("--library-path", type=Path)
    plan_parser.add_argument("--db-path", type=Path)
    plan_parser.add_argument("--nas-root", type=Path)
    plan_parser.add_argument("--logs-root", type=Path)
    plan_parser.add_argument("--state-db", type=Path)
    plan_parser.add_argument("--stage-dir", type=Path)
    plan_parser.add_argument("--plan-id")
    _add_nas_mount_contract(plan_parser)

    apply_parser = subparsers.add_parser("apply")
    apply_parser.add_argument("--plan-dir", required=True)
    apply_parser.add_argument("--library-path", type=Path)
    apply_parser.add_argument("--db-path", type=Path)
    apply_parser.add_argument("--nas-root", type=Path)
    apply_parser.add_argument("--deleted-root", type=Path)
    apply_parser.add_argument("--state-db", type=Path)
    _add_nas_mount_contract(apply_parser)

    plan_job_parser = subparsers.add_parser("plan-job")
    plan_job_parser.add_argument("--library-path", type=Path)
    plan_job_parser.add_argument("--db-path", type=Path)
    plan_job_parser.add_argument("--nas-root", type=Path)
    plan_job_parser.add_argument("--logs-root", type=Path)
    plan_job_parser.add_argument("--state-db", type=Path)
    plan_job_parser.add_argument("--status-dir", type=Path)
    plan_job_parser.add_argument("--stage-dir", type=Path)
    plan_job_parser.add_argument("--plan-id")
    _add_nas_mount_contract(plan_job_parser)

    apply_job_parser = subparsers.add_parser("apply-job")
    apply_job_parser.add_argument("--plan-dir", required=True)
    apply_job_parser.add_argument("--library-path", type=Path)
    apply_job_parser.add_argument("--db-path", type=Path)
    apply_job_parser.add_argument("--nas-root", type=Path)
    apply_job_parser.add_argument("--deleted-root", type=Path)
    apply_job_parser.add_argument("--state-db", type=Path)
    apply_job_parser.add_argument("--status-dir", type=Path)
    _add_nas_mount_contract(apply_job_parser)

    prune_parser = subparsers.add_parser("prune-deleted-pool")
    prune_parser.add_argument("--deleted-root", type=Path)
    prune_parser.add_argument("--logs-root", type=Path)
    prune_parser.add_argument("--status-dir", type=Path)
    prune_parser.add_argument("--retention-days", type=_non_negative_int, default=30)
    prune_parser.add_argument("--job-id")
    prune_parser.add_argument("--dry-run", action="store_true")
    _add_nas_mount_contract(prune_parser)

    backup_parser = subparsers.add_parser("backup-onedrive")
    backup_parser.add_argument("--nas-root", type=Path)
    backup_parser.add_argument("--deleted-root", type=Path)
    backup_parser.add_argument("--logs-root", type=Path)
    backup_parser.add_argument("--status-dir", type=Path)
    backup_parser.add_argument("--onedrive-root", type=Path)
    backup_parser.add_argument("--job-id")
    backup_parser.add_argument("--dry-run", action="store_true")
    _add_nas_mount_contract(backup_parser)

    folder_plan_parser = subparsers.add_parser("folder-plan")
    folder_plan_parser.add_argument("--source-root", type=Path, required=True)
    folder_plan_parser.add_argument("--target-root", type=Path, required=True)
    folder_plan_parser.add_argument("--review-root", type=Path, required=True)
    folder_plan_parser.add_argument("--logs-root", type=Path)
    folder_plan_parser.add_argument("--plan-id")

    folder_apply_parser = subparsers.add_parser("folder-apply")
    folder_apply_parser.add_argument("--plan-dir", required=True)

    google_review_plan_parser = subparsers.add_parser("google-review-plan")
    google_review_plan_parser.add_argument("--review-root", type=Path, required=True)
    google_review_plan_parser.add_argument("--nas-root", type=Path)
    google_review_plan_parser.add_argument("--logs-root", type=Path)
    google_review_plan_parser.add_argument("--state-db", type=Path)
    google_review_plan_parser.add_argument("--plan-id")
    _add_nas_mount_contract(google_review_plan_parser)

    google_review_apply_parser = subparsers.add_parser("google-review-apply")
    google_review_apply_parser.add_argument("--plan-dir", required=True)

    todo_plan_parser = subparsers.add_parser("todo-plan")
    todo_plan_parser.add_argument("--source-root", type=Path)
    todo_plan_parser.add_argument("--target-root", type=Path)
    todo_plan_parser.add_argument("--review-root", type=Path)
    todo_plan_parser.add_argument("--logs-root", type=Path)
    todo_plan_parser.add_argument("--plan-id")

    todo_apply_parser = subparsers.add_parser("todo-apply")
    todo_apply_parser.add_argument("--plan-dir", required=True)

    todo_plan_job_parser = subparsers.add_parser("todo-plan-job")
    todo_plan_job_parser.add_argument("--source-root", type=Path)
    todo_plan_job_parser.add_argument("--target-root", type=Path)
    todo_plan_job_parser.add_argument("--review-root", type=Path)
    todo_plan_job_parser.add_argument("--logs-root", type=Path)
    todo_plan_job_parser.add_argument("--status-dir", type=Path)
    todo_plan_job_parser.add_argument("--plan-id")

    watermark_parser = subparsers.add_parser(
        "watermark",
        help="probe Photos.sqlite ZASSET/ZGENERICASSET change watermark read-only to skip unchanged full scans",
    )
    watermark_parser.add_argument("--library-path", type=Path)
    watermark_parser.add_argument("--db-path", type=Path)
    watermark_parser.add_argument("--state-file", type=Path)
    watermark_parser.add_argument("--record", action="store_true")
    watermark_parser.add_argument("--json", action="store_true")

    scrub_parser = subparsers.add_parser(
        "scrub",
        help="verify a deterministic shard (INDEX/TOTAL) of NAS mirror files",
    )
    scrub_parser.add_argument("--mirror-root", type=Path)
    scrub_parser.add_argument("--shard", default="0/7")
    scrub_parser.add_argument("--manifest", type=Path)
    scrub_parser.add_argument("--json", action="store_true")

    immich_parser = subparsers.add_parser(
        "immich-preset",
        help="generate a strict read-only (:ro) Immich External Library compose override",
    )
    immich_parser.add_argument("--mirror-root", type=Path, required=True)
    immich_parser.add_argument("--container-path", default="/usr/src/app/external/icloud-mirror")
    immich_parser.add_argument("--edited-root", type=Path)
    immich_parser.add_argument("--edited-container-path", default="/usr/src/app/external/icloud-edited")
    immich_parser.add_argument("--out", type=Path)
    immich_parser.add_argument("--json", action="store_true")

    auto_sync_parser = subparsers.add_parser(
        "auto-sync",
        help="run watermark-gated, threshold-guarded single-flight auto-sync",
    )
    auto_sync_parser.add_argument("--library-path", type=Path)
    auto_sync_parser.add_argument("--db-path", type=Path)
    auto_sync_parser.add_argument("--nas-root", type=Path)
    auto_sync_parser.add_argument("--deleted-root", type=Path)
    auto_sync_parser.add_argument("--logs-root", type=Path)
    auto_sync_parser.add_argument("--state-db", type=Path)
    auto_sync_parser.add_argument("--status-dir", type=Path)
    auto_sync_parser.add_argument("--stage-dir", type=Path)
    auto_sync_parser.add_argument("--max-auto-delete-count", type=int)
    auto_sync_parser.add_argument("--max-auto-delete-bytes", type=int)
    auto_sync_parser.add_argument("--smb-url")
    auto_sync_parser.add_argument("--auto-mount", action="store_true")
    auto_sync_parser.add_argument("--nas-ssh-host")
    auto_sync_parser.add_argument("--nas-home-path")
    auto_sync_parser.add_argument("--edited-root", type=Path)
    auto_sync_parser.add_argument("--albums-root", type=Path)
    auto_sync_parser.add_argument("--force", action="store_true")
    auto_sync_parser.add_argument("--dry-run", action="store_true")
    auto_sync_parser.add_argument("--no-metadata", action="store_true")
    auto_sync_parser.add_argument("--no-edited", action="store_true")
    auto_sync_parser.add_argument("--no-albums", action="store_true")
    auto_sync_parser.add_argument("--notify", action="store_true")
    auto_sync_parser.add_argument("--json", action="store_true")
    _add_nas_mount_contract(auto_sync_parser)

    meta_parser = subparsers.add_parser(
        "sync-metadata",
        help="sync XMP sidecars, edited renditions, and album manifest/hardlinks",
    )
    meta_parser.add_argument("--library-path", type=Path)
    meta_parser.add_argument("--db-path", type=Path)
    meta_parser.add_argument("--nas-root", type=Path)
    meta_parser.add_argument("--edited-root", type=Path)
    meta_parser.add_argument("--quarantine-root", dest="deleted_root", type=Path)
    meta_parser.add_argument("--logs-root", type=Path)
    meta_parser.add_argument("--state-db", type=Path)
    meta_parser.add_argument("--status-dir", type=Path)
    meta_parser.add_argument("--stage-dir", type=Path)
    meta_parser.add_argument("--albums-root", type=Path)
    meta_parser.add_argument("--nas-ssh-host")
    meta_parser.add_argument("--nas-home-path")
    meta_parser.add_argument("--no-xmp", action="store_true")
    meta_parser.add_argument("--no-edited", action="store_true")
    meta_parser.add_argument("--no-albums", action="store_true")
    meta_parser.add_argument("--dry-run", action="store_true")
    meta_parser.add_argument("--json", action="store_true")
    _add_nas_mount_contract(meta_parser)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "installation":
        try:
            print(json.dumps(installation.execute(args), ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError) as exc:
            print(json.dumps({"status": "rejected", "reason": str(exc)}))
            return 2

    if args.command == "config":
        try:
            return _handle_config_command(args)
        except ConfigError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    if args.command == "immich-preset":
        preset = generate_immich_readonly_preset(
            args.mirror_root,
            container_mount_path=args.container_path,
            edited_root=args.edited_root,
            edited_container_mount_path=args.edited_container_path,
        )
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(preset["compose_override_yaml"], encoding="utf-8")
            preset["written_to"] = str(args.out)
        if args.json or args.out is None:
            print(json.dumps(preset, ensure_ascii=False, indent=2))
        else:
            print(args.out)
        return 0

    if args.command in {"watermark", "scrub"}:
        try:
            if args.command == "watermark":
                target = args.db_path or args.library_path
                state_file = args.state_file
                if target is None or state_file is None:
                    try:
                        cfg = load_config(resolve_config_path(args.config))
                        defs = cfg.cli_defaults()
                        if target is None:
                            target = defs["db_path"] or defs["library_path"]
                        if state_file is None and defs.get("status_dir"):
                            state_file = Path(defs["status_dir"]) / "photos_watermark.json"
                    except ConfigError:
                        if target is None:
                            raise
                payload = probe_photos_library_watermark(target, state_file=state_file, record=args.record)
                print(json.dumps(payload, ensure_ascii=False, indent=2))
                return 0
            mirror = args.mirror_root
            if mirror is None:
                cfg = load_config(resolve_config_path(args.config))
                mirror = cfg.cli_defaults()["nas_root"]
            expected = json.loads(args.manifest.read_text(encoding="utf-8")) if args.manifest else None
            report = scrub_mirror_shard(mirror, shard_spec=args.shard, expected_manifest=expected)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["status"] == "healthy" else 1
        except (ConfigError, OSError, ValueError, sqlite3.Error) as exc:
            print(str(exc), file=sys.stderr)
            return 2

    try:
        config = load_config(resolve_config_path(args.config))
        _apply_config_defaults(args, config)
        _require_arguments(args)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.command == "preflight":
        payload = _preflight_or_report(args)
        if payload is None:
            return 75
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "status":
        if args.format == "json":
            status = _load_status_bundle(args.status_dir, args.scope)
            print(json.dumps(status_view(status) if args.view else status, ensure_ascii=False, indent=2))
            return 0
        overview_name = "latest_todo_overview.md" if args.scope == "todo" else "latest_photo_overview.md"
        overview_path = args.status_dir / overview_name
        if not overview_path.exists():
            print(f"status overview not found: {overview_path}", file=sys.stderr)
            return 1
        print(overview_path.read_text(encoding="utf-8"), end="")
        return 0

    if args.command == "record-failure":
        record_job_failure(
            status_dir=args.status_dir,
            job_name=args.job_name,
            message=args.message,
            exit_code=args.exit_code,
        )
        return 0

    if args.command == "latest-plan":
        try:
            print(_latest_plan_dir(args.logs_root))
        except ConfigError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0

    if args.command == "pending-plan":
        plan_status: dict = {}
        if args.plan_dir:
            pending = args.plan_dir
        else:
            try:
                plan_status = json.loads(
                    (args.status_dir / "latest_plan.json").read_text(encoding="utf-8")
                )
            except FileNotFoundError:
                print(json.dumps({
                    "state": "empty",
                    "reason": "status_owner_not_initialized",
                    "source_ref": str(args.status_dir),
                }, ensure_ascii=False, indent=2))
                return 0
            except (OSError, json.JSONDecodeError) as exc:
                print(f"cannot read pending plan: {exc}", file=sys.stderr)
                return 1
            pending = plan_status.get("pending_plan_dir")
        if not isinstance(pending, str) or not pending:
            print(json.dumps({
                "state": "empty",
                "reason": "no_plan_awaiting_review",
                "source_ref": str(args.status_dir),
            }, ensure_ascii=False, indent=2))
            return 0
        pending_path = Path(pending)
        if not args.plan_dir and not (pending_path / "plan_summary.json").is_file():
            summary = plan_status.get("summary") if isinstance(plan_status.get("summary"), dict) else {}
            plan_id = str(summary.get("plan_id") or pending_path.name)
            mount_info = plan_status.get("mount") if isinstance(plan_status.get("mount"), dict) else {}
            mount_point = str(mount_info.get("mount_point") or pending_path.parent)
            if args.view:
                output = {
                    "state": "ready",
                    "data": {
                        "items": [{
                            "id": plan_id,
                            "title": "照片镜像计划（存储卷离线）",
                            "summary": (
                                f"待审计划 {plan_id}（镜像 {summary.get('mirror_count', 0)}，"
                                f"隔离 {summary.get('delete_count', 0)}，未解决 {summary.get('unresolved_count', 0)}）"
                                f"位于 {pending}，当前存储卷 {mount_point} 未挂载或不可读，挂载后即可审阅并执行。"
                            ),
                            "status": "mount_unavailable",
                            "plan_dir": pending,
                            "evidence_refs": [str(args.status_dir / "latest_plan.json"), pending],
                            "actions": [],
                            "readback": {"ref": "photo.steward.v1#plan", "input": {}},
                        }]
                    },
                }
            else:
                output = {
                    "state": "unavailable",
                    "reason": "pending_plan_mount_unavailable",
                    "plan_dir": pending,
                    "source_ref": str(args.status_dir / "latest_plan.json"),
                    "summary": summary,
                }
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0
        try:
            payload = build_plan_details(pending_path, nas_root=args.nas_root, deleted_root=args.deleted_root)
        except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"cannot read pending plan: {exc}", file=sys.stderr)
            return 1
        output = plan_view(pending_path, payload) if args.view else {
            "state": "ready", "plan_dir": pending, "plan": payload,
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0

    if args.command == "plan-details":
        try:
            payload = build_plan_details(args.plan_dir, nas_root=args.nas_root, deleted_root=args.deleted_root)
        except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"cannot read plan details: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "review-view":
        try:
            details = build_plan_details(args.plan_dir, nas_root=args.nas_root, deleted_root=args.deleted_root)
            print(json.dumps(plan_view(args.plan_dir, details), ensure_ascii=False, indent=2))
        except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"cannot read review view: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "apply-reviewed-plan":
        try:
            with redirect_stdout(sys.stderr):
                result = apply_reviewed_plan(
                    plan_dir=args.plan_dir, plan_revision_value=args.plan_revision, request_id=args.request_id,
                    nas_root=args.nas_root, deleted_root=args.deleted_root,
                    preflight=lambda: _preflight_nas(args),
                    apply_runner=lambda snapshot: run_apply_job(
                        plan_dir=args.plan_dir, nas_root=args.nas_root, deleted_root=args.deleted_root,
                        state_db=args.state_db, status_dir=args.status_dir,
                        library_path=args.library_path, db_path=args.db_path,
                        nas_mount_root=args.nas_mount_root, expected_nas_filesystem=args.expected_nas_filesystem,
                        plan_snapshot=snapshot, expected_plan_revision=args.plan_revision,
                    ),
                )
        except (OSError, ValueError, KeyError) as exc:
            result = {"status": "rejected", "error": type(exc).__name__, "plan_dir": str(args.plan_dir)}
        ok = result.get("status") == "success"
        if args.contribution:
            output = {"schema_version": "opl-package-app-contribution-response.v1",
                      "ok": ok, "operation": "execute", "ref": "photo.steward.v1#plan.apply",
                      "result": result}
            if not ok:
                output["error"] = {"code": result.get("error", result.get("status", "apply_failed")),
                                   "message": "Inspect this exact plan and its receipt before another action.",
                                   "details": result}
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.command == "plan":
        if _preflight_or_report(args) is None:
            return 75
        plan_dir = run_plan(
            library_path=args.library_path,
            db_path=args.db_path,
            nas_root=args.nas_root,
            logs_root=args.logs_root,
            state_db=args.state_db,
            stage_dir=args.stage_dir,
            plan_id=args.plan_id,
        )
        print(plan_dir)
        return 0

    if args.command == "apply":
        if _preflight_or_report(args) is None:
            return 75
        receipt_path = run_apply(
            plan_dir=Path(args.plan_dir),
            nas_root=args.nas_root,
            deleted_root=args.deleted_root,
            state_db=args.state_db,
            library_path=args.library_path,
            db_path=args.db_path,
        )
        return _print_receipt_result(receipt_path)

    if args.command == "plan-job":
        try:
            plan_dir = run_plan_job(
                library_path=args.library_path,
                db_path=args.db_path,
                nas_root=args.nas_root,
                logs_root=args.logs_root,
                state_db=args.state_db,
                stage_dir=args.stage_dir,
                status_dir=args.status_dir,
                plan_id=args.plan_id,
                nas_mount_root=args.nas_mount_root,
                expected_nas_filesystem=args.expected_nas_filesystem,
            )
        except Exception as exc:  # noqa: BLE001
            print(str(exc), file=sys.stderr)
            return 1
        print(plan_dir)
        return 0

    if args.command == "apply-job":
        try:
            receipt_path = run_apply_job(
                plan_dir=Path(args.plan_dir),
                nas_root=args.nas_root,
                deleted_root=args.deleted_root,
                state_db=args.state_db,
                status_dir=args.status_dir,
                library_path=args.library_path,
                db_path=args.db_path,
                nas_mount_root=args.nas_mount_root,
                expected_nas_filesystem=args.expected_nas_filesystem,
            )
        except Exception as exc:  # noqa: BLE001
            print(str(exc), file=sys.stderr)
            return 1
        print(receipt_path)
        return 0

    if args.command == "prune-deleted-pool":
        try:
            receipt_path = run_deleted_pool_job(
                deleted_root=args.deleted_root,
                logs_root=args.logs_root,
                status_dir=args.status_dir,
                retention_days=args.retention_days,
                dry_run=args.dry_run,
                job_id=args.job_id,
                nas_mount_root=args.nas_mount_root,
                expected_nas_filesystem=args.expected_nas_filesystem,
            )
        except Exception as exc:  # noqa: BLE001
            print(str(exc), file=sys.stderr)
            return 1
        print(receipt_path)
        return 0

    if args.command == "backup-onedrive":
        try:
            receipt_path = run_onedrive_backup_job(
                nas_root=args.nas_root,
                deleted_root=args.deleted_root,
                logs_root=args.logs_root,
                onedrive_root=args.onedrive_root,
                status_dir=args.status_dir,
                dry_run=args.dry_run,
                job_id=args.job_id,
                nas_mount_root=args.nas_mount_root,
                expected_nas_filesystem=args.expected_nas_filesystem,
            )
        except Exception as exc:  # noqa: BLE001
            print(str(exc), file=sys.stderr)
            return 1
        print(receipt_path)
        return 0

    if args.command == "folder-plan":
        plan_dir = plan_folder_sync(
            source_root=args.source_root,
            target_root=args.target_root,
            review_root=args.review_root,
            logs_root=args.logs_root,
            plan_id=args.plan_id,
        )
        print(plan_dir)
        return 0

    if args.command == "folder-apply":
        receipt_path = apply_folder_plan(Path(args.plan_dir))
        return _print_receipt_result(receipt_path)

    if args.command == "google-review-plan":
        if _preflight_or_report(args) is None:
            return 75
        plan_dir = plan_google_review_rebucket(
            review_root=args.review_root,
            nas_root=args.nas_root,
            logs_root=args.logs_root,
            state_db=args.state_db,
            plan_id=args.plan_id,
        )
        print(plan_dir)
        return 0

    if args.command == "google-review-apply":
        receipt_path = apply_google_review_rebucket(Path(args.plan_dir))
        print(receipt_path)
        return 0

    if args.command == "todo-plan":
        plan_dir = plan_folder_sync(
            source_root=args.source_root,
            target_root=args.target_root,
            review_root=args.review_root,
            logs_root=args.logs_root,
            plan_id=args.plan_id,
        )
        print(plan_dir)
        return 0

    if args.command == "todo-apply":
        receipt_path = apply_folder_plan(Path(args.plan_dir))
        return _print_receipt_result(receipt_path)

    if args.command == "auto-sync":
        export_metadata = bool(config.export_metadata) and not args.no_metadata
        include_edited = bool(config.include_edited) and not args.no_edited
        project_albums = bool(config.project_albums) and not args.no_albums
        result = run_auto_sync(
            library_path=args.library_path,
            db_path=args.db_path,
            nas_root=args.nas_root,
            deleted_root=args.deleted_root,
            logs_root=args.logs_root,
            state_db=args.state_db,
            status_dir=args.status_dir,
            stage_dir=args.stage_dir,
            nas_mount_root=args.nas_mount_root,
            expected_nas_filesystem=args.expected_nas_filesystem,
            max_auto_delete_count=args.max_auto_delete_count,
            max_auto_delete_bytes=args.max_auto_delete_bytes,
            smb_url=args.smb_url,
            auto_mount=args.auto_mount,
            nas_ssh_host=args.nas_ssh_host,
            nas_home_path=args.nas_home_path,
            edited_root=args.edited_root,
            albums_root=args.albums_root,
            export_metadata=export_metadata,
            include_edited=include_edited,
            project_albums=project_albums,
            force=args.force,
            dry_run=args.dry_run,
            notify=args.notify,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result.get("exit_code", 0 if result.get("status") not in {"failed"} else 1))

    if args.command == "sync-metadata":
        if _preflight_or_report(args) is None:
            return 75
        result = run_metadata_sync(
            library_path=args.library_path,
            db_path=args.db_path,
            nas_root=args.nas_root,
            quarantine_root=args.deleted_root,
            receipts_root=args.logs_root,
            state_db=args.state_db,
            status_dir=args.status_dir,
            stage_dir=args.stage_dir,
            edited_root=args.edited_root,
            albums_root=args.albums_root,
            nas_ssh_host=args.nas_ssh_host,
            nas_home_path=args.nas_home_path,
            enable_xmp=not args.no_xmp,
            enable_edited=not args.no_edited,
            enable_albums=not args.no_albums,
            dry_run=args.dry_run,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "todo-plan-job":
        try:
            plan_dir = run_todo_plan_job(
                source_root=args.source_root,
                target_root=args.target_root,
                review_root=args.review_root,
                logs_root=args.logs_root,
                status_dir=args.status_dir,
                plan_id=args.plan_id,
            )
        except Exception as exc:  # noqa: BLE001
            print(str(exc), file=sys.stderr)
            return 1
        print(plan_dir)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
