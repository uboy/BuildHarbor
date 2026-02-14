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
            mr_iid=pr_url.rsplit("/", 1)[-1],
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


def _client(tmp_path: Path) -> TestClient:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    return TestClient(create_app(pr_resolver=FakePRResolver(), job_repo=repo, seed_config=_seed()))


def _create_running_job_with_logs(client: TestClient, mr_iid: str) -> str:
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

    claim = client.post("/api/v1/agent/assignments/claim", json={"server_name": "build-01"})
    assert claim.status_code == 200
    assert claim.json()["assignment"]["job_id"] == job_id

    step_running = client.post(f"/api/v1/agent/jobs/{job_id}/steps/1/status", json={"status": "RUNNING"})
    assert step_running.status_code == 200
    log_0 = client.post(
        f"/api/v1/agent/jobs/{job_id}/logs",
        json={"chunk_seq": 0, "step_seq": 1, "stream": "stdout", "text": "line one"},
    )
    assert log_0.status_code == 200
    event = client.post(
        f"/api/v1/agent/jobs/{job_id}/events",
        json={"event_type": "runner.note", "payload": {"msg": "hello"}, "step_seq": 1},
    )
    assert event.status_code == 200
    return job_id


def test_logs_and_events_snapshot_endpoints(tmp_path: Path) -> None:
    client = _client(tmp_path)
    job_id = _create_running_job_with_logs(client, "3001")

    logs = client.get(f"/api/v1/jobs/{job_id}/logs?from_seq=0&limit=10")
    assert logs.status_code == 200
    items = logs.json()["items"]
    assert len(items) == 1
    assert items[0]["chunk_seq"] == 0
    assert items[0]["text"] == "line one"

    events = client.get(f"/api/v1/jobs/{job_id}/events?after_id=0&limit=100")
    assert events.status_code == 200
    assert any(item["event_type"] == "runner.note" for item in events.json()["items"])


def test_logs_stream_snapshot_contains_status_and_logs(tmp_path: Path) -> None:
    client = _client(tmp_path)
    job_id = _create_running_job_with_logs(client, "3002")

    response = client.get(f"/api/v1/jobs/{job_id}/logs/stream?follow=false&from_seq=0&from_event_id=0")
    assert response.status_code == 200
    body = response.text
    assert "event: job.status" in body
    assert "event: log.chunk" in body
    assert '"chunk_seq": 0' in body


def test_logs_stream_terminal_emits_finished_event(tmp_path: Path) -> None:
    client = _client(tmp_path)
    job_id = _create_running_job_with_logs(client, "3003")
    finish = client.post(f"/api/v1/agent/jobs/{job_id}/finish", json={"final_status": "SUCCESS"})
    assert finish.status_code == 200

    response = client.get(
        f"/api/v1/jobs/{job_id}/logs/stream?follow=true&from_seq=1&from_event_id=999999&max_wait_sec=0"
    )
    assert response.status_code == 200
    body = response.text
    assert "event: job.finished" in body
    assert '"status": "SUCCESS"' in body
