import time
from pathlib import Path

from starlette.testclient import TestClient

from backend.app import create_app
from backend.config import SeedConfig
from backend.pr_resolver import PullRequestMeta
from backend.storage import SQLiteJobRepository


class FakePRResolver:
    def resolve(self, pr_url: str) -> PullRequestMeta:
        return PullRequestMeta(
            provider="gitcode",
            host="gitcode.com",
            project_path="openharmony/arkui_ace_engine",
            mr_iid=pr_url.rstrip("/").split("/")[-1],
            target_branch="master",
            source_branch="feature/x",
            title="ok",
            web_url=pr_url,
        )


def _seed() -> SeedConfig:
    return SeedConfig.model_validate(
        {
            "branches": [{"name": "master", "active": True}],
            "servers": [{"name": "build-01", "host": "10.0.0.11", "max_parallel_jobs": 1, "slots_per_branch": 1}],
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


def _create_client(
    tmp_path: Path,
    *,
    scheduler_auto_start: bool,
    admin_token: str | None = None,
    poll_interval_sec: float = 0.05,
    stale_agent_timeout_sec: int = 0,
) -> TestClient:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    app = create_app(
        pr_resolver=FakePRResolver(),
        seed_config=_seed(),
        job_repo=repo,
        scheduler_auto_start=scheduler_auto_start,
        scheduler_poll_interval_sec=poll_interval_sec,
        scheduler_max_dispatch_per_tick=2,
        scheduler_stale_agent_timeout_sec=stale_agent_timeout_sec,
        admin_token=admin_token,
    )
    return TestClient(app)


def _create_job(client: TestClient, mr_iid: str) -> str:
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": f"https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/{mr_iid}",
            "requested_server": "AUTO",
        },
    )
    assert response.status_code == 201
    return response.json()["job_id"]


def test_scheduler_worker_admin_controls(tmp_path: Path) -> None:
    with _create_client(tmp_path, scheduler_auto_start=False, admin_token="adm-token") as client:
        no_auth = client.get("/api/v1/admin/scheduler/status")
        assert no_auth.status_code == 401

        status = client.get("/api/v1/admin/scheduler/status", headers={"Authorization": "Bearer adm-token"})
        assert status.status_code == 200
        assert status.json()["scheduler_worker"]["running"] is False

        started = client.post("/api/v1/admin/scheduler/start", headers={"Authorization": "Bearer adm-token"})
        assert started.status_code == 200
        assert started.json()["started"] is True
        assert started.json()["scheduler_worker"]["running"] is True

        stopped = client.post("/api/v1/admin/scheduler/stop", headers={"Authorization": "Bearer adm-token"})
        assert stopped.status_code == 200
        assert stopped.json()["scheduler_worker"]["running"] is False


def test_scheduler_worker_auto_dispatches_without_manual_tick(tmp_path: Path) -> None:
    with _create_client(tmp_path, scheduler_auto_start=True, poll_interval_sec=0.02) as client:
        job_id = _create_job(client, "9001")

        deadline = time.monotonic() + 2.0
        status = "QUEUED"
        while time.monotonic() < deadline:
            current = client.get(f"/api/v1/jobs/{job_id}")
            assert current.status_code == 200
            status = current.json()["status"]
            if status == "ASSIGNED":
                break
            time.sleep(0.05)

        assert status == "ASSIGNED"


def test_scheduler_worker_requeues_assigned_job_for_stale_agent(tmp_path: Path) -> None:
    with _create_client(
        tmp_path,
        scheduler_auto_start=True,
        poll_interval_sec=0.02,
        stale_agent_timeout_sec=1,
    ) as client:
        hb = client.post(
            "/api/v1/agent/heartbeat",
            json={"server_name": "build-01", "agent_version": "test-agent", "payload": {"boot": True}},
        )
        assert hb.status_code == 200

        job_id = _create_job(client, "9002")

        deadline = time.monotonic() + 2.0
        status = "QUEUED"
        while time.monotonic() < deadline:
            current = client.get(f"/api/v1/jobs/{job_id}")
            assert current.status_code == 200
            status = current.json()["status"]
            if status == "ASSIGNED":
                break
            time.sleep(0.05)
        assert status == "ASSIGNED"

        time.sleep(1.2)

        deadline = time.monotonic() + 2.0
        status = "ASSIGNED"
        while time.monotonic() < deadline:
            current = client.get(f"/api/v1/jobs/{job_id}")
            assert current.status_code == 200
            status = current.json()["status"]
            if status == "QUEUED":
                break
            time.sleep(0.05)
        assert status == "QUEUED"

        metrics = client.get("/api/v1/admin/metrics")
        assert metrics.status_code == 200
        scheduler_stats = metrics.json()["scheduler_worker"]
        assert int(scheduler_stats["recovered_total"]) >= 1
