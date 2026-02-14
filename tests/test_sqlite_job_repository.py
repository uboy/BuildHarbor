from datetime import UTC, datetime
from pathlib import Path

from backend.storage import JobCreateInput, SQLiteJobRepository


def test_repository_persists_jobs_across_instances(tmp_path: Path) -> None:
    db_file = tmp_path / "jobs.db"
    repo_one = SQLiteJobRepository(db_file)
    created = repo_one.create_job(
        JobCreateInput(
            pr_url="https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/10",
            requested_server="AUTO",
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="10",
            target_branch="master",
        )
    )

    repo_two = SQLiteJobRepository(db_file)
    fetched = repo_two.get_job(created.id)
    assert fetched is not None
    assert fetched.id == created.id
    assert fetched.target_branch == "master"


def test_repository_retry_creates_linked_job(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    created = repo.create_job(
        JobCreateInput(
            pr_url="https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/11",
            requested_server="AUTO",
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="11",
            target_branch="master",
        )
    )
    retry = repo.retry_job(created.id, requested_server="build-02")
    assert retry is not None
    assert retry.id != created.id
    assert retry.parent_job_id == created.id
    assert retry.requested_server == "build-02"


def test_repository_requeues_assigned_jobs_for_stale_servers(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    repo.ensure_slots(["master"], {"build-01": 1})
    created = repo.create_job(
        JobCreateInput(
            pr_url="https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/12",
            requested_server="AUTO",
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="12",
            target_branch="master",
        )
    )
    assignment = repo.dispatch_next({"build-01": 1})
    assert assignment is not None

    recovered = repo.requeue_assigned_jobs_for_servers(["build-01"], reason="stale-test")
    assert recovered == 1

    refreshed = repo.get_job(created.id)
    assert refreshed is not None
    assert refreshed.status == "QUEUED"
    assert refreshed.assigned_server is None
    assert refreshed.assigned_slot_id is None

    slots = repo.list_slots(server_name="build-01", branch="master")
    assert len(slots) == 1
    assert slots[0].state == "IDLE"

    events = repo.list_events(job_id=created.id)
    event_types = [item.event_type for item in events]
    assert "job.requeued.stale_agent" in event_types


def test_repository_prune_job_logs_older_than(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    created = repo.create_job(
        JobCreateInput(
            pr_url="https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/13",
            requested_server="AUTO",
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="13",
            target_branch="master",
        )
    )
    inserted = repo.append_log_chunk(
        job_id=created.id,
        chunk_seq=0,
        step_seq=1,
        stream="stdout",
        text="old-line",
    )
    assert inserted is True

    old_iso = "2000-01-01T00:00:00+00:00"
    with repo._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE job_logs SET created_at = ? WHERE job_id = ?", (old_iso, created.id))

    deleted = repo.prune_job_logs_older_than(created_before=datetime.now(tz=UTC).isoformat())
    assert deleted == 1
    chunks = repo.list_log_chunks(job_id=created.id)
    assert chunks == []


def test_repository_list_and_delete_artifacts_for_retention(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    created = repo.create_job(
        JobCreateInput(
            pr_url="https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/14",
            requested_server="AUTO",
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="14",
            target_branch="master",
        )
    )
    artifact = repo.register_artifact(
        job_id=created.id,
        artifact_type="build.log",
        file_name="build.log",
        content_type="text/plain",
        storage_path="x/build.log",
        size_bytes=10,
        sha256="abc",
        exists_flag=True,
    )

    old_iso = "2000-01-01T00:00:00+00:00"
    with repo._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE job_artifacts SET created_at = ? WHERE id = ?", (old_iso, artifact.id))

    due = repo.list_artifacts_for_retention(created_before=datetime.now(tz=UTC).isoformat(), limit=10)
    assert len(due) == 1
    assert due[0].id == artifact.id

    deleted = repo.delete_artifacts_by_ids([artifact.id])
    assert deleted == 1
    remaining = repo.list_artifacts(created.id)
    assert remaining == []
