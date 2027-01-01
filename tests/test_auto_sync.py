from __future__ import annotations

import fcntl
import json
from pathlib import Path

from tools.icloud_photo_sync.auto_sync import run_auto_sync


def _base_kwargs(tmp_path: Path) -> dict:
    nas = tmp_path / "nas"
    photos = nas / "Photos"
    deleted = nas / "Deleted"
    logs = nas / "Logs"
    state_dir = tmp_path / "state"
    stage_dir = tmp_path / "stage"
    for d in (photos, deleted, logs, state_dir, stage_dir):
        d.mkdir(parents=True, exist_ok=True)
    return {
        "library_path": tmp_path / "Lib.photoslibrary",
        "db_path": tmp_path / "Lib.photoslibrary" / "database" / "Photos.sqlite",
        "nas_root": photos,
        "deleted_root": deleted,
        "logs_root": logs,
        "state_db": state_dir / "state.sqlite3",
        "status_dir": state_dir / "status",
        "stage_dir": stage_dir,
        "nas_mount_root": nas,
        "expected_nas_filesystem": "smbfs",
        "mount_probe": lambda *a, **kw: {"mount_point": str(nas), "filesystem": "smbfs", "readable": True, "writable": True},
    }


def _write_plan(plan_dir: Path, summary: dict) -> Path:
    plan_dir.mkdir(parents=True, exist_ok=True)
    (plan_dir / "plan_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return plan_dir


def test_auto_sync_skips_when_watermark_unchanged(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    called = {"plan": 0}
    res = run_auto_sync(
        **kw,
        watermark_probe=lambda *a, **k: {"changed": False, "watermark_sha256": "abc", "active_count": 10},
        plan_job_runner=lambda **k: called.__setitem__("plan", called["plan"] + 1) or _write_plan(tmp_path / "p", {}),
    )
    assert res["status"] == "noop_unchanged"
    assert called["plan"] == 0


def test_auto_sync_skips_when_lock_held(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    lock_file = kw["state_db"].parent / "auto_sync.lock"
    with lock_file.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        res = run_auto_sync(
            **kw,
            watermark_probe=lambda *a, **k: {"changed": True, "watermark_sha256": "abc"},
        )
    assert res["status"] == "skipped_locked"


def test_auto_sync_defers_when_mount_offline(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    records = []

    def wm(*a, record=False, **k):
        records.append(record)
        return {"changed": True, "watermark_sha256": "w1"}

    def offline_probe(*a, **k):
        raise RuntimeError("offline")

    kw["mount_probe"] = offline_probe
    res = run_auto_sync(
        **kw,
        auto_mount=True,
        smb_url="smb://user@nas/home",
        mount_runner=lambda url: False,
        watermark_probe=wm,
    )
    assert res["status"] == "deferred_mount_offline"
    assert res["exit_code"] == 75
    assert records == [False]


def test_auto_sync_auto_applies_safe_plan_and_advances_watermark_last(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    events: list[str] = []

    def wm(*a, record=False, **k):
        events.append(f"wm:{record}")
        return {"changed": True, "watermark_sha256": "w2"}

    def plan_runner(**k):
        events.append("plan")
        return _write_plan(
            tmp_path / "plan1",
            {"plan_id": "plan1", "mirror_count": 3, "delete_count": 2, "delete_bytes": 1000, "unresolved_count": 0},
        )

    def apply_runner(**k):
        events.append("apply")
        rp = tmp_path / "plan1" / "apply_receipt.json"
        rp.write_text(json.dumps({"plan_id": "plan1", "status": "success"}), encoding="utf-8")
        return rp

    def meta_runner(**k):
        events.append("meta")
        return {"status": "success"}

    res = run_auto_sync(
        **kw,
        max_auto_delete_count=10,
        max_auto_delete_bytes=10000,
        watermark_probe=wm,
        plan_job_runner=plan_runner,
        apply_job_runner=apply_runner,
        metadata_sync_runner=meta_runner,
    )
    assert res["status"] == "auto_applied"
    assert events == ["wm:False", "plan", "apply", "meta", "wm:True"]


def test_auto_sync_holds_plan_over_threshold_or_unresolved(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    records: list[bool] = []
    notified: list[str] = []

    def wm(*a, record=False, **k):
        records.append(record)
        return {"changed": True, "watermark_sha256": "w3"}

    applied = {"n": 0}

    def apply_runner(**k):
        applied["n"] += 1
        return tmp_path / "nope"

    res = run_auto_sync(
        **kw,
        max_auto_delete_count=5,
        max_auto_delete_bytes=1000,
        notify=True,
        notifier=lambda t, m: notified.append(f"{t}:{m}"),
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-hold",
            {"plan_id": "plan-hold", "mirror_count": 1, "delete_count": 12, "delete_bytes": 500, "unresolved_count": 1},
        ),
        apply_job_runner=apply_runner,
    )
    assert res["status"] == "held_for_review"
    assert "unresolved_count=1" in res["hold_reasons"]
    assert "delete_count=12>5" in res["hold_reasons"]
    assert applied["n"] == 0
    assert records == [False]
    assert len(notified) == 1


def test_auto_sync_does_not_advance_watermark_on_failed_apply(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    records: list[bool] = []

    def wm(*a, record=False, **k):
        records.append(record)
        return {"changed": True, "watermark_sha256": "w4"}

    def apply_runner(**k):
        rp = tmp_path / "plan-fail" / "apply_receipt.json"
        rp.write_text(json.dumps({"plan_id": "plan-fail", "status": "partial"}), encoding="utf-8")
        return rp

    res = run_auto_sync(
        **kw,
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-fail",
            {"plan_id": "plan-fail", "mirror_count": 1, "delete_count": 0, "delete_bytes": 0, "unresolved_count": 0},
        ),
        apply_job_runner=apply_runner,
    )
    assert res["status"] == "failed"
    assert res["stage"] == "apply_receipt"
    assert records == [False]


def test_auto_sync_does_not_advance_watermark_when_metadata_fails_and_retries(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)
    records: list[bool] = []
    meta_calls = {"n": 0}

    def wm(*a, record=False, **k):
        records.append(record)
        return {"changed": True, "watermark_sha256": "w-meta"}

    def failing_meta(**k):
        meta_calls["n"] += 1
        raise RuntimeError("xmp write failed")

    def apply_runner(**k):
        rp = tmp_path / "plan-meta" / "apply_receipt.json"
        rp.write_text(json.dumps({"plan_id": "plan-meta", "status": "success", "deleted": {"moved": 0, "bytes": 0}}), encoding="utf-8")
        return rp

    # Run 1: auto_applied with metadata exception -> watermark NOT recorded
    res1 = run_auto_sync(
        **kw,
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-meta",
            {"plan_id": "plan-meta", "mirror_count": 1, "delete_count": 0, "delete_bytes": 0, "unresolved_count": 0},
        ),
        apply_job_runner=apply_runner,
        metadata_sync_runner=failing_meta,
    )
    assert res1["status"] == "auto_applied"
    assert res1["metadata_retry_pending"] is True
    assert res1["watermark_recorded"] is False
    assert records == [False]

    # Run 2: in_sync branch retries metadata, returns status=failed -> watermark still NOT recorded
    res2 = run_auto_sync(
        **kw,
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-insync",
            {"plan_id": "plan-insync", "mirror_count": 0, "delete_count": 0, "delete_bytes": 0, "unresolved_count": 0},
        ),
        metadata_sync_runner=lambda **k: {"status": "failed", "error": "still down"},
    )
    assert res2["status"] == "in_sync"
    assert res2["metadata_retry_pending"] is True
    assert res2["watermark_recorded"] is False
    assert records == [False, False]

    # Run 3: metadata succeeds -> watermark advances
    res3 = run_auto_sync(
        **kw,
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-insync",
            {"plan_id": "plan-insync", "mirror_count": 0, "delete_count": 0, "delete_bytes": 0, "unresolved_count": 0},
        ),
        metadata_sync_runner=lambda **k: {"status": "success"},
    )
    assert res3["metadata_retry_pending"] is False
    assert res3["watermark_recorded"] is True
    assert records == [False, False, False, True]


def test_auto_sync_enforces_rolling_24h_delete_quota(tmp_path: Path) -> None:
    kw = _base_kwargs(tmp_path)

    def wm(*a, record=False, **k):
        return {"changed": True, "watermark_sha256": "w-quota"}

    def apply_runner(plan_dir: Path, **k):
        rp = plan_dir / "apply_receipt.json"
        summary = json.loads((plan_dir / "plan_summary.json").read_text(encoding="utf-8"))
        rp.write_text(
            json.dumps({
                "plan_id": summary["plan_id"],
                "status": "success",
                "deleted": {"moved": summary["delete_count"], "bytes": summary["delete_bytes"]},
            }),
            encoding="utf-8",
        )
        return rp

    res1 = run_auto_sync(
        **kw,
        max_auto_delete_count=30,
        max_auto_delete_bytes=10_000,
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-q1",
            {"plan_id": "plan-q1", "mirror_count": 0, "delete_count": 30, "delete_bytes": 300, "unresolved_count": 0},
        ),
        apply_job_runner=apply_runner,
        metadata_sync_runner=lambda **k: {"status": "success"},
    )
    assert res1["status"] == "auto_applied"

    res2 = run_auto_sync(
        **kw,
        max_auto_delete_count=30,
        max_auto_delete_bytes=10_000,
        watermark_probe=wm,
        plan_job_runner=lambda **k: _write_plan(
            tmp_path / "plan-q2",
            {"plan_id": "plan-q2", "mirror_count": 0, "delete_count": 1, "delete_bytes": 10, "unresolved_count": 0},
        ),
        apply_job_runner=apply_runner,
        metadata_sync_runner=lambda **k: {"status": "success"},
    )
    assert res2["status"] == "held_for_review"
    assert any("rolling_delete_count=31>30" in r for r in res2["hold_reasons"])
