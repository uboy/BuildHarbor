from pathlib import Path
from datetime import UTC, datetime, timedelta

from backend.config import SeedConfig
from backend.scheduler import Scheduler
from backend.storage import JobCreateInput, SQLiteJobRepository


def _seed_two_branches() -> SeedConfig:
    return SeedConfig.model_validate(
        {
            "branches": [{"name": "master", "active": True}, {"name": "release-5.0", "active": True}],
            "servers": [{"name": "build-01", "host": "10.0.0.11", "max_parallel_jobs": 2, "slots_per_branch": 1}],
            "repo_mappings": [
                {
                    "provider": "gitcode",
                    "host": "gitcode.com",
                    "project_path": "openharmony/arkui_ace_engine",
                    "fetch_url": "https://gitcode.com/openharmony/arkui_ace_engine.git",
                    "workspace_rel_path": "arkui/ace_engine",
                    "active": True,
                }
            ],
        }
    )


def _seed_two_servers() -> SeedConfig:
    return SeedConfig.model_validate(
        {
            "branches": [{"name": "master", "active": True}],
            "servers": [
                {"name": "build-01", "host": "10.0.0.11", "max_parallel_jobs": 1, "slots_per_branch": 1},
                {"name": "build-02", "host": "10.0.0.12", "max_parallel_jobs": 1, "slots_per_branch": 1},
            ],
            "repo_mappings": [
                {
                    "provider": "gitcode",
                    "host": "gitcode.com",
                    "project_path": "openharmony/arkui_ace_engine",
                    "fetch_url": "https://gitcode.com/openharmony/arkui_ace_engine.git",
                    "workspace_rel_path": "arkui/ace_engine",
                    "active": True,
                }
            ],
        }
    )


def _create_job(repo: SQLiteJobRepository, mr_iid: str, branch: str, requested_server: str) -> str:
    created = repo.create_job(
        JobCreateInput(
            pr_url=f"https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/{mr_iid}",
            requested_server=requested_server,
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid=mr_iid,
            target_branch=branch,
        )
    )
    return created.id


def test_scheduler_assigns_each_branch_to_matching_slot(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    scheduler = Scheduler(repo, _seed_two_branches())

    first_job = _create_job(repo, mr_iid="1", branch="master", requested_server="AUTO")
    second_job = _create_job(repo, mr_iid="2", branch="release-5.0", requested_server="AUTO")

    first_dispatch = scheduler.dispatch_once()
    second_dispatch = scheduler.dispatch_once()
    assert first_dispatch.dispatched is True
    assert second_dispatch.dispatched is True

    master = repo.get_job(first_job)
    release = repo.get_job(second_job)
    assert master is not None
    assert release is not None
    assert master.status == "ASSIGNED"
    assert release.status == "ASSIGNED"
    assert first_dispatch.assignment is not None
    assert second_dispatch.assignment is not None
    assert first_dispatch.assignment.branch == "master"
    assert second_dispatch.assignment.branch == "release-5.0"


def test_scheduler_keeps_requested_server_job_queued_when_server_busy(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    scheduler = Scheduler(repo, _seed_two_servers())

    first_job = _create_job(repo, mr_iid="101", branch="master", requested_server="build-01")
    second_job = _create_job(repo, mr_iid="102", branch="master", requested_server="build-01")

    first_dispatch = scheduler.dispatch_once()
    second_dispatch = scheduler.dispatch_once()

    assert first_dispatch.dispatched is True
    assert first_dispatch.assignment is not None
    assert first_dispatch.assignment.server_name == "build-01"
    assert second_dispatch.dispatched is False

    first = repo.get_job(first_job)
    second = repo.get_job(second_job)
    assert first is not None
    assert second is not None
    assert first.status == "ASSIGNED"
    assert second.status == "QUEUED"


def test_scheduler_can_use_other_server_for_auto_job(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    scheduler = Scheduler(repo, _seed_two_servers())

    _ = _create_job(repo, mr_iid="201", branch="master", requested_server="build-01")
    auto_job = _create_job(repo, mr_iid="202", branch="master", requested_server="AUTO")

    first_dispatch = scheduler.dispatch_once()
    second_dispatch = scheduler.dispatch_once()
    assert first_dispatch.dispatched is True
    assert second_dispatch.dispatched is True
    assert first_dispatch.assignment is not None
    assert second_dispatch.assignment is not None
    assert first_dispatch.assignment.server_name == "build-01"
    assert second_dispatch.assignment.server_name == "build-02"

    auto = repo.get_job(auto_job)
    assert auto is not None
    assert auto.status == "ASSIGNED"
    assert auto.assigned_server == "build-02"


def test_scheduler_finds_stale_servers_and_blocks_dispatch(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.db")
    scheduler = Scheduler(repo, _seed_two_servers())

    repo.record_agent_heartbeat(server_name="build-01", agent_version="1.0.0", payload={})
    stale_now = datetime.now(tz=UTC) + timedelta(seconds=5)
    stale_servers = scheduler.find_stale_servers(stale_after_sec=1, now=stale_now)
    assert "build-01" in stale_servers

    job_id = _create_job(repo, mr_iid="301", branch="master", requested_server="AUTO")
    dispatch = scheduler.dispatch_once(blocked_servers=stale_servers)
    assert dispatch.dispatched is True
    assert dispatch.assignment is not None
    assert dispatch.assignment.server_name == "build-02"

    job = repo.get_job(job_id)
    assert job is not None
    assert job.assigned_server == "build-02"
