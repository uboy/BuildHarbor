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
            mr_iid="1",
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
    app = create_app(
        pr_resolver=FakePRResolver(),
        seed_config=_seed(),
        job_repo=repo,
        admin_token="adm-token",
        agent_token="agt-token",
    )
    return TestClient(app)


def test_admin_endpoint_requires_token(tmp_path: Path) -> None:
    client = _client(tmp_path)

    no_auth = client.post("/api/v1/admin/scheduler/dispatch")
    assert no_auth.status_code == 401

    wrong = client.post(
        "/api/v1/admin/scheduler/dispatch",
        headers={"Authorization": "Bearer wrong"},
    )
    assert wrong.status_code == 403

    good = client.post(
        "/api/v1/admin/scheduler/dispatch",
        headers={"Authorization": "Bearer adm-token"},
    )
    assert good.status_code == 200
    assert "dispatched" in good.json()


def test_agent_endpoint_requires_token(tmp_path: Path) -> None:
    client = _client(tmp_path)

    no_auth = client.post(
        "/api/v1/agent/heartbeat",
        json={"server_name": "build-01", "agent_version": "1.0.0", "payload": {}},
    )
    assert no_auth.status_code == 401

    wrong = client.post(
        "/api/v1/agent/heartbeat",
        headers={"Authorization": "Bearer wrong"},
        json={"server_name": "build-01", "agent_version": "1.0.0", "payload": {}},
    )
    assert wrong.status_code == 403

    good = client.post(
        "/api/v1/agent/heartbeat",
        headers={"Authorization": "Bearer agt-token"},
        json={"server_name": "build-01", "agent_version": "1.0.0", "payload": {}},
    )
    assert good.status_code == 200
    assert good.json()["ok"] is True

