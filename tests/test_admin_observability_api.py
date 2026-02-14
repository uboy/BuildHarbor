from pathlib import Path

from starlette.testclient import TestClient

from backend.app import create_app
from backend.config import SeedConfig
from backend.pr_resolver import PullRequestMeta
from backend.storage import SQLiteJobRepository


class FakePRResolver:
    def resolve(self, pr_url: str) -> PullRequestMeta:
        mr_iid = pr_url.rstrip("/").split("/")[-1]
        return PullRequestMeta(
            provider="gitcode",
            host="gitcode.com",
            project_path="openharmony/arkui_ace_engine",
            mr_iid=mr_iid,
            target_branch="master",
            source_branch="feature/x",
            title="ok",
            web_url=pr_url,
        )


def _seed() -> SeedConfig:
    return SeedConfig.model_validate(
        {
            "branches": [{"name": "master", "active": True}, {"name": "release-5.0", "active": True}],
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


def _client(tmp_path: Path) -> TestClient:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    return TestClient(create_app(pr_resolver=FakePRResolver(), seed_config=_seed(), job_repo=repo))


def test_branches_and_servers_inventory(tmp_path: Path) -> None:
    client = _client(tmp_path)

    branches = client.get("/api/v1/branches")
    assert branches.status_code == 200
    assert [item["name"] for item in branches.json()["items"]] == ["master", "release-5.0"]

    servers_before = client.get("/api/v1/servers")
    assert servers_before.status_code == 200
    assert len(servers_before.json()["items"]) == 2
    assert servers_before.json()["items"][0]["last_heartbeat"] is None

    heartbeat = client.post(
        "/api/v1/agent/heartbeat",
        json={"server_name": "build-01", "agent_version": "1.2.3", "payload": {"slots": 2}},
    )
    assert heartbeat.status_code == 200

    servers_after = client.get("/api/v1/servers")
    assert servers_after.status_code == 200
    build01 = [item for item in servers_after.json()["items"] if item["name"] == "build-01"][0]
    assert build01["agent_version"] == "1.2.3"
    assert build01["last_heartbeat"] is not None
    assert isinstance(build01["heartbeat_lag_sec"], int)


def test_admin_slots_and_metrics(tmp_path: Path) -> None:
    client = _client(tmp_path)

    slots = client.get("/api/v1/admin/slots")
    assert slots.status_code == 200
    assert len(slots.json()["items"]) == 4
    assert all(item["state"] == "IDLE" for item in slots.json()["items"])

    create_1 = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/7001",
            "requested_server": "AUTO",
        },
    )
    create_2 = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/7002",
            "requested_server": "AUTO",
        },
    )
    assert create_1.status_code == 201
    assert create_2.status_code == 201

    dispatch = client.post("/api/v1/admin/scheduler/dispatch")
    assert dispatch.status_code == 200
    assert dispatch.json()["dispatched"] is True

    metrics = client.get("/api/v1/admin/metrics")
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["jobs_by_status"]["ASSIGNED"] == 1
    assert body["jobs_by_status"]["QUEUED"] == 1
    assert body["queue_depth_by_branch"]["master"] == 1
    assert body["slot_state_counts"]["RESERVED"] == 1


def test_admin_agents_stale_flag(tmp_path: Path) -> None:
    client = _client(tmp_path)
    heartbeat = client.post(
        "/api/v1/agent/heartbeat",
        json={"server_name": "build-02", "agent_version": "1.0.0", "payload": {}},
    )
    assert heartbeat.status_code == 200

    agents = client.get("/api/v1/admin/agents?stale_after_sec=3600")
    assert agents.status_code == 200
    item = agents.json()["items"][0]
    assert item["server_name"] == "build-02"
    assert item["stale"] is False


def test_admin_metrics_rejects_invalid_stale_after_query(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/api/v1/admin/metrics?stale_after_sec=bad")
    assert response.status_code == 422
    assert "stale_after_sec" in response.json()["error"]
