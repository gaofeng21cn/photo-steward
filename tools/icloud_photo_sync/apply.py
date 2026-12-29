from __future__ import annotations

import json
import os
import shutil
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Callable

from .utils import file_state_token, sha256_file


def _move_to_pool(source: Path, pool_root: Path, relative_path: str) -> Path:
    destination = pool_root / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    return destination


def _move_companion_sidecars(source: Path, pool_root: Path, relative_path: str) -> None:
    rel = Path(relative_path)
    candidates = [
        (source.with_name(f"{source.name}.xmp"), str(rel.with_name(f"{rel.name}.xmp"))),
        (source.with_suffix(".xmp"), str(rel.with_suffix(".xmp"))),
    ]
    seen: set[Path] = set()
    for sidecar_path, sidecar_rel in candidates:
        if sidecar_path in seen or not sidecar_path.is_file():
            continue
        seen.add(sidecar_path)
        _move_to_pool(sidecar_path, pool_root, sidecar_rel)


def execute_apply(
    plan_dir: Path,
    nas_root: Path,
    deleted_root: Path,
    exporter: Callable[[dict, Path], Path] | object | None = None,
    plan_snapshot: dict[str, bytes] | None = None,
    plan_revision_value: str | None = None,
) -> dict:
    plan_dir = Path(plan_dir)
    nas_root = Path(nas_root)
    deleted_root = Path(deleted_root)

    def payload(name: str) -> dict:
        data = plan_snapshot[name] if plan_snapshot is not None else (plan_dir / name).read_bytes()
        return json.loads(data)

    summary = payload("plan_summary.json")
    plan_id = summary["plan_id"]
    delete_items = list(payload("move_to_nas_deleted_pool.json").get("items", []))
    mirror_items = list(payload("mirror_to_nas.json").get("items", []))

    deleted_pool_relative_root = f"{date.today().isoformat()}/{plan_id}"
    deleted_pool_root = deleted_root / deleted_pool_relative_root

    receipt = {
        "plan_id": plan_id,
        "plan_revision": plan_revision_value,
        "deleted_pool_relative_root": deleted_pool_relative_root,
        "deleted": {"moved": 0, "bytes": 0, "guard_failed": 0, "missing": 0},
        "mirrored": {"copied": 0, "bytes": 0, "already_present": 0, "guard_failed": 0},
    }

    moved_delete_paths: set[str] = set()
    delete_map = {item["relative_path"]: item for item in delete_items}

    def execute_delete(item: dict) -> bool:
        relative_path = item["relative_path"]
        source = nas_root / relative_path
        if not source.exists():
            receipt["deleted"]["missing"] += 1
            return False
        if file_state_token(source) != item["state_token"]:
            receipt["deleted"]["guard_failed"] += 1
            return False
        _move_to_pool(source, deleted_pool_root, relative_path)
        _move_companion_sidecars(source, deleted_pool_root, relative_path)
        moved_delete_paths.add(relative_path)
        receipt["deleted"]["moved"] += 1
        receipt["deleted"]["bytes"] += int(item.get("bytes", 0))
        return True

    for item in delete_items:
        execute_delete(item)

    with TemporaryDirectory(prefix="icloud-photo-sync-apply-") as temp_root:
        temp_root_path = Path(temp_root)
        batch_exports: dict[str, Path] = {}
        if exporter is not None and hasattr(exporter, "export_batch"):
            remote_actions = [item for item in mirror_items if item["source_kind"] != "local_file"]
            batch_exports = getattr(exporter, "export_batch")(remote_actions, temp_root_path)

        for item in mirror_items:
            target = nas_root / item["target_relative_path"]
            target.parent.mkdir(parents=True, exist_ok=True)

            materialized: Path | None = None
            if item["source_kind"] == "local_file":
                source = Path(item["source_path"])
                if not source.exists() or file_state_token(source) != item["source_state_token"]:
                    receipt["mirrored"]["guard_failed"] += 1
                    continue
                materialized = source
            else:
                if exporter is None:
                    receipt["mirrored"]["guard_failed"] += 1
                    continue
                materialized = batch_exports.get(item["resource_key"])
                if materialized is None:
                    if callable(exporter):
                        materialized = exporter(item, temp_root_path)
                    else:
                        receipt["mirrored"]["guard_failed"] += 1
                        continue

            if sha256_file(materialized) != item["sha256"]:
                receipt["mirrored"]["guard_failed"] += 1
                continue

            if target.exists():
                if sha256_file(target) == item["sha256"]:
                    receipt["mirrored"]["already_present"] += 1
                    continue
                conflict = delete_map.get(item["target_relative_path"])
                if conflict and item["target_relative_path"] not in moved_delete_paths:
                    if not execute_delete(conflict):
                        receipt["mirrored"]["guard_failed"] += 1
                        continue
                elif not conflict:
                    receipt["mirrored"]["guard_failed"] += 1
                    continue

            shutil.copy2(materialized, target)
            if sha256_file(target) != item["sha256"]:
                receipt["mirrored"]["guard_failed"] += 1
                target.unlink(missing_ok=True)
                continue
            receipt["mirrored"]["copied"] += 1
            receipt["mirrored"]["bytes"] += int(item.get("bytes", 0))

    incomplete_count = (
        receipt["deleted"]["guard_failed"]
        + receipt["deleted"]["missing"]
        + receipt["mirrored"]["guard_failed"]
    )
    receipt["status"] = "success" if incomplete_count == 0 else "partial"
    receipt_path = plan_dir / "apply_receipt.json"
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=plan_dir,
        prefix=".apply_receipt.json.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        temporary = Path(handle.name)
    os.replace(temporary, receipt_path)
    return receipt
