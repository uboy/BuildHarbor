from pathlib import Path

from starlette.testclient import TestClient

from backend.app import AGENT_STEP_NAMES, create_app
from backend.config import SeedConfig
from backend.pr_resolver import PullRequestMeta
from backend.storage import SQLiteJobRepository


class FakePRResolver:
    def resolve(self, pr_url: str) -> PullRequestMeta:
        return PullRequestMeta(
            provider="gitcode",
            host="gitcode.com",
            project_path="openharmony/arkui_ace_engine",
            mr_iid=pr_url.rsplit("/", 1)[-1],
            target_branch="master",
            source_branch="feature/x",
            title="ok",
            web_url=pr_url,
        )


def _seed_one_server() -> SeedConfig:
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


def _client(tmp_path: Path) -> tuple[TestClient, SQLiteJobRepository]:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    client = TestClient(create_app(pr_resolver=FakePRResolver(), job_repo=repo, seed_config=_seed_one_server()))
    return client, repo


def _enqueue_and_assign(client: TestClient, mr_iid: str) -> str:
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": f"https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/{mr_iid}",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]
    dispatch = client.post("/api/v1/admin/scheduler/dispatch")
    assert dispatch.status_code == 200
    assert dispatch.json()["dispatched"] is True
    return job_id


def test_agent_claim_step_log_finish_flow(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    job_id = _enqueue_and_assign(client, "2001")

    heartbeat = client.post(
        "/api/v1/agent/heartbeat",
        json={"server_name": "build-01", "agent_version": "1.0.0", "payload": {"slots": 1}},
    )
    assert heartbeat.status_code == 200

    claim = client.post("/api/v1/agent/assignments/claim", json={"server_name": "build-01"})
    assert claim.status_code == 200
    assignment = claim.json()["assignment"]
    assert assignment is not None
    assert assignment["job_id"] == job_id
    assert len(assignment["steps"]) == len(AGENT_STEP_NAMES)

    step_running = client.post(
        f"/api/v1/agent/jobs/{job_id}/steps/1/status",
        json={"status": "RUNNING"},
    )
    assert step_running.status_code == 200
    step_done = client.post(
        f"/api/v1/agent/jobs/{job_id}/steps/1/status",
        json={"status": "SUCCESS", "duration_ms": 1000},
    )
    assert step_done.status_code == 200

    log_insert = client.post(
        f"/api/v1/agent/jobs/{job_id}/logs",
        json={"chunk_seq": 0, "step_seq": 1, "stream": "stdout", "text": "hello"},
    )
    assert log_insert.status_code == 200
    assert log_insert.json()["inserted"] is True

    event = client.post(
        f"/api/v1/agent/jobs/{job_id}/events",
        json={"event_type": "runner.note", "payload": {"k": "v"}, "step_seq": 1},
    )
    assert event.status_code == 200

    finished = client.post(f"/api/v1/agent/jobs/{job_id}/finish", json={"final_status": "SUCCESS"})
    assert finished.status_code == 200
    assert finished.json()["status"] == "SUCCESS"

    job = client.get(f"/api/v1/jobs/{job_id}")
    assert job.status_code == 200
    assert job.json()["status"] == "SUCCESS"
    assert job.json()["steps"][0]["status"] == "SUCCESS"


def test_agent_observes_cancel_signal_for_running_job(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    job_id = _enqueue_and_assign(client, "2002")

    claim = client.post("/api/v1/agent/assignments/claim", json={"server_name": "build-01"})
    assert claim.status_code == 200
    assert claim.json()["assignment"]["job_id"] == job_id

    cancel = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "CANCELING"

    control = client.get(f"/api/v1/agent/jobs/{job_id}/control")
    assert control.status_code == 200
    assert control.json()["cancel_requested"] is True

    finished = client.post(f"/api/v1/agent/jobs/{job_id}/finish", json={"final_status": "CANCELED"})
    assert finished.status_code == 200
    assert finished.json()["status"] == "CANCELED"


def test_cancel_queued_job_becomes_canceled_immediately(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/2003",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]

    cancel = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "CANCELED"

    control = client.get(f"/api/v1/agent/jobs/{job_id}/control")
    assert control.status_code == 200
    assert control.json()["cancel_requested"] is False

