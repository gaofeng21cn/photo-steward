from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class DeletedPoolCandidate:
    relative_root: str
    absolute_path: Path


def _parse_date_dir(name: str) -> date | None:
    try:
        return date.fromisoformat(name)
    except ValueError:
        return None


def _validate_retention_days(retention_days: int) -> int:
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or retention_days < 0:
        raise ValueError("retention_days must be a non-negative integer (>= 0)")
    return retention_days


def plan_deleted_pool_prune(
    *,
    deleted_root: Path,
    retention_days: int,
    today: date | None = None,
) -> list[DeletedPoolCandidate]:
    _validate_retention_days(retention_days)
    deleted_root = Path(deleted_root)
    today = today or date.today()
    cutoff = today - timedelta(days=retention_days)
    candidates: list[DeletedPoolCandidate] = []
    if not deleted_root.exists():
        return candidates

    for child in sorted(deleted_root.iterdir()):
        if not child.is_dir():
            continue
        parsed = _parse_date_dir(child.name)
        if parsed is None:
            continue
        if parsed < cutoff:
            candidates.append(DeletedPoolCandidate(relative_root=child.name, absolute_path=child))
    return candidates


def prune_deleted_pool(
    *,
    deleted_root: Path,
    logs_root: Path,
    retention_days: int,
    today: date | None = None,
    job_id: str | None = None,
    dry_run: bool = False,
) -> Path:
    _validate_retention_days(retention_days)
    today = today or date.today()
    job_id = job_id or datetime.now().astimezone().strftime("deleted-pool-prune-%Y%m%dT%H%M%S")
    candidates = plan_deleted_pool_prune(
        deleted_root=deleted_root,
        retention_days=retention_days,
        today=today,
    )

    deleted_roots: list[str] = []
    if not dry_run:
        for candidate in candidates:
            shutil.rmtree(candidate.absolute_path)
            deleted_roots.append(candidate.relative_root)

    payload = {
        "job_id": job_id,
        "status": "success",
        "retention_days": retention_days,
        "today": today.isoformat(),
        "dry_run": dry_run,
        "candidate_roots": [candidate.relative_root for candidate in candidates],
        "deleted_roots": deleted_roots,
    }

    receipt_dir = Path(logs_root) / today.isoformat()
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt_path = receipt_dir / f"{job_id}.json"
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=receipt_dir,
        prefix=f".{receipt_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        temporary = Path(handle.name)
    os.replace(temporary, receipt_path)
    return receipt_path
