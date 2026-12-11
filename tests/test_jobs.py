import json
from pathlib import Path

from tools.icloud_photo_sync.jobs import (
    record_job_failure,
    run_onedrive_backup_job,
    run_plan_job,
    run_todo_plan_job,
)


def test_run_plan_job_writes_success_status_and_overview(tmp_path: Path) -> None:
    logs_root = tmp_path / "logs"
    state_db = tmp_path / "state.sqlite3"
    status_dir = tmp_path / "status"
    plan_dir = logs_root / "2026-04-10" / "plan-1"
    plan_dir.mkdir(parents=True)
    (plan_dir / "plan_summary.json").write_text(
        json.dumps(
            {
                "plan_id": "plan-1",
                "mirror_count": 2,
                "mirror_bytes": 2048,
                "delete_count": 1,
                "delete_bytes": 512,
                "unresolved_count": 0,
                "binding_count": 3,
            }
        ),
        encoding="utf-8",
    )

    def fake_plan_runner(**kwargs):
        return plan_dir

    def fake_mount_probe(path, **kwargs):
        return {
            "checked_path": str(path),
            "mount_point": str(tmp_path),
            "mounted_from": "//user@nas/home",
            "filesystem": "smbfs",
            "options": [],
            "readable": True,
            "writable": True,
        }

    returned_plan_dir = run_plan_job(
        library_path=tmp_path / "Photos.photoslibrary",
        db_path=tmp_path / "Photos.sqlite",
        nas_root=tmp_path / "Photos",
        logs_root=logs_root,
        state_db=state_db,
        stage_dir=tmp_path / "stage",
        status_dir=status_dir,
        nas_mount_root=tmp_path,
        plan_runner=fake_plan_runner,
        mount_probe=fake_mount_probe,
    )

    latest = json.loads((status_dir / "latest_plan.json").read_text(encoding="utf-8"))
    overview = (status_dir / "latest_overview.md").read_text(encoding="utf-8")

    assert returned_plan_dir == plan_dir
    assert latest["status"] == "success"
    assert latest["plan_dir"] == str(plan_dir)
    assert latest["summary"]["mirror_count"] == 2
    assert latest["mount"]["mounted_from"] == "//user@nas/home"
    assert latest["last_success_at"] == latest["finished_at"]
    assert latest["consecutive_failures"] == 0
    assert latest["pending_plan_dir"] == str(plan_dir)
    assert "latest_plan.json" not in overview
    assert "mirror=2" in overview
    assert "mirror_bytes=2048" in overview
    assert "delete_bytes=512" in overview
    assert (status_dir / "latest_photo_overview.md").exists()
    assert (status_dir / "latest_todo_overview.md").exists()


def test_run_plan_job_writes_failure_status_and_reraises(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"

    def fake_plan_runner(**kwargs):
        raise RuntimeError("photos bridge denied")

    try:
        run_plan_job(
            library_path=tmp_path / "Photos.photoslibrary",
            db_path=tmp_path / "Photos.sqlite",
            nas_root=tmp_path / "Photos",
            logs_root=tmp_path / "logs",
            state_db=tmp_path / "state.sqlite3",
            stage_dir=tmp_path / "stage",
            status_dir=status_dir,
            plan_runner=fake_plan_runner,
        )
    except RuntimeError as exc:
        assert str(exc) == "photos bridge denied"
    else:
        raise AssertionError("expected RuntimeError")

    latest = json.loads((status_dir / "latest_plan.json").read_text(encoding="utf-8"))
    assert latest["status"] == "failed"
    assert latest["exit_code"] == 1
    assert "photos bridge denied" in latest["message"]


def test_run_todo_plan_job_writes_success_status_and_overview(tmp_path: Path) -> None:
    logs_root = tmp_path / "folder_sync_logs"
    status_dir = tmp_path / "status"
    plan_dir = logs_root / "2026-04-10" / "todo-plan-1"
    plan_dir.mkdir(parents=True)
    (plan_dir / "plan_summary.json").write_text(
        json.dumps(
            {
                "plan_id": "todo-plan-1",
                "copy_count": 3,
                "move_count": 1,
                "unresolved_count": 0,
                "source_file_count": 10,
                "target_file_count": 8,
            }
        ),
        encoding="utf-8",
    )

    def fake_folder_plan_runner(**kwargs):
        return plan_dir

    returned_plan_dir = run_todo_plan_job(
        source_root=tmp_path / "Documents" / "ToDo",
        target_root=tmp_path / "OneDrive" / "ToDo",
        review_root=tmp_path / "OneDrive" / "ToDo_Review",
        logs_root=logs_root,
        status_dir=status_dir,
        plan_runner=fake_folder_plan_runner,
    )

    latest = json.loads((status_dir / "latest_todo_plan.json").read_text(encoding="utf-8"))
    overview = (status_dir / "latest_overview.md").read_text(encoding="utf-8")

    assert returned_plan_dir == plan_dir
    assert latest["status"] == "success"
    assert latest["plan_dir"] == str(plan_dir)
    assert latest["summary"]["copy_count"] == 3
    assert "## todo_plan" in overview
    assert "copy=3" in overview
    assert "move=1" in overview


def test_run_todo_plan_job_writes_failure_status_and_reraises(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"

    def fake_folder_plan_runner(**kwargs):
        raise RuntimeError("folder sync denied")

    try:
        run_todo_plan_job(
            source_root=tmp_path / "Documents" / "ToDo",
            target_root=tmp_path / "OneDrive" / "ToDo",
            review_root=tmp_path / "OneDrive" / "ToDo_Review",
            logs_root=tmp_path / "folder_sync_logs",
            status_dir=status_dir,
            plan_runner=fake_folder_plan_runner,
        )
    except RuntimeError as exc:
        assert str(exc) == "folder sync denied"
    else:
        raise AssertionError("expected RuntimeError")

    latest = json.loads((status_dir / "latest_todo_plan.json").read_text(encoding="utf-8"))
    assert latest["status"] == "failed"
    assert latest["exit_code"] == 1
    assert "folder sync denied" in latest["message"]


def test_failure_preserves_previous_success_and_pending_plan(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"
    plan_dir = tmp_path / "logs" / "plan-1"
    plan_dir.mkdir(parents=True)
    (plan_dir / "plan_summary.json").write_text(
        json.dumps({"mirror_count": 1, "delete_count": 0, "unresolved_count": 0}),
        encoding="utf-8",
    )

    run_plan_job(
        library_path=tmp_path / "library",
        db_path=tmp_path / "db",
        nas_root=tmp_path / "Photos",
        logs_root=tmp_path / "logs",
        state_db=tmp_path / "state.db",
        stage_dir=tmp_path / "stage",
        status_dir=status_dir,
        plan_runner=lambda **kwargs: plan_dir,
    )

    def fail_plan(**kwargs):
        raise RuntimeError("mount disappeared")

    try:
        run_plan_job(
            library_path=tmp_path / "library",
            db_path=tmp_path / "db",
            nas_root=tmp_path / "Photos",
            logs_root=tmp_path / "logs",
            state_db=tmp_path / "state.db",
            stage_dir=tmp_path / "stage",
            status_dir=status_dir,
            plan_runner=fail_plan,
        )
    except RuntimeError:
        pass

    latest = json.loads((status_dir / "latest_plan.json").read_text(encoding="utf-8"))
    assert latest["status"] == "failed"
    assert latest["consecutive_failures"] == 1
    assert latest["last_success"]["plan_dir"] == str(plan_dir)
    assert latest["pending_plan_dir"] == str(plan_dir)


def test_record_job_failure_preserves_last_success(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"
    plan_dir = tmp_path / "logs" / "plan-1"
    plan_dir.mkdir(parents=True)
    (plan_dir / "plan_summary.json").write_text(
        json.dumps({"mirror_count": 0, "delete_count": 0, "unresolved_count": 0}),
        encoding="utf-8",
    )
    run_plan_job(
        library_path=tmp_path / "library",
        db_path=tmp_path / "db",
        nas_root=tmp_path / "Photos",
        logs_root=tmp_path / "logs",
        state_db=tmp_path / "state.db",
        stage_dir=tmp_path / "stage",
        status_dir=status_dir,
        plan_runner=lambda **kwargs: plan_dir,
    )

    record_job_failure(
        status_dir=status_dir,
        job_name="plan",
        message="NAS mount preflight failed",
        exit_code=75,
    )

    latest = json.loads((status_dir / "latest_plan.json").read_text(encoding="utf-8"))
    assert latest["status"] == "failed"
    assert latest["exit_code"] == 75
    assert latest["message"] == "NAS mount preflight failed"
    assert latest["last_success"]["plan_dir"] == str(plan_dir)
    assert latest["last_success_at"] is not None
    assert latest["consecutive_failures"] == 1
    assert latest["pending_plan_dir"] is None


def test_onedrive_job_raises_for_failed_receipt_after_writing_status(tmp_path: Path) -> None:
    logs_root = tmp_path / "logs"
    status_dir = tmp_path / "status"
    receipt_path = logs_root / "receipt.json"
    receipt_path.parent.mkdir()
    receipt_path.write_text(
        json.dumps({"status": "failed", "results": [{"status": "missing_source"}]}),
        encoding="utf-8",
    )

    try:
        run_onedrive_backup_job(
            nas_root=tmp_path / "Photos",
            deleted_root=tmp_path / "Deleted",
            logs_root=logs_root,
            onedrive_root=tmp_path / "OneDrive",
            status_dir=status_dir,
            backup_runner=lambda **kwargs: receipt_path,
        )
    except RuntimeError as exc:
        assert "incomplete" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")

    latest = json.loads((status_dir / "latest_onedrive.json").read_text(encoding="utf-8"))
    assert latest["status"] == "failed"
    assert latest["exit_code"] == 1
    assert latest["receipt_path"] == str(receipt_path)


def test_concurrent_status_writes_preserve_all_jobs_and_overview(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    status_dir = tmp_path / "status"
    plan_dir = tmp_path / "logs" / "plan-concurrent"
    todo_dir = tmp_path / "todo_logs" / "todo-concurrent"
    plan_dir.mkdir(parents=True)
    todo_dir.mkdir(parents=True)
    (plan_dir / "plan_summary.json").write_text(
        json.dumps({"mirror_count": 4, "delete_count": 0, "unresolved_count": 0}),
        encoding="utf-8",
    )
    (todo_dir / "plan_summary.json").write_text(
        json.dumps({"copy_count": 2, "move_count": 1, "unresolved_count": 0}),
        encoding="utf-8",
    )

    def run_plan_worker() -> None:
        run_plan_job(
            library_path=tmp_path / "lib",
            db_path=tmp_path / "db",
            nas_root=tmp_path / "Photos",
            logs_root=tmp_path / "logs",
            state_db=tmp_path / "state.db",
            stage_dir=tmp_path / "stage",
            status_dir=status_dir,
            plan_runner=lambda **kwargs: plan_dir,
        )

    def run_todo_worker() -> None:
        run_todo_plan_job(
            source_root=tmp_path / "src",
            target_root=tmp_path / "dst",
            review_root=tmp_path / "rev",
            logs_root=tmp_path / "todo_logs",
            status_dir=status_dir,
            plan_runner=lambda **kwargs: todo_dir,
        )

    def run_failure_worker() -> None:
        for _ in range(5):
            record_job_failure(
                status_dir=status_dir,
                job_name="onedrive",
                message="transient timeout",
                exit_code=1,
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(run_plan_worker),
            pool.submit(run_todo_worker),
            pool.submit(run_failure_worker),
        ]
        for fut in futures:
            fut.result()

    onedrive = json.loads((status_dir / "latest_onedrive.json").read_text(encoding="utf-8"))
    assert onedrive["consecutive_failures"] == 5
    overview = (status_dir / "latest_overview.md").read_text(encoding="utf-8")
    assert "## plan" in overview
    assert "## todo_plan" in overview
    assert "## onedrive" in overview
    assert list(status_dir.glob("*.tmp-*")) == []
