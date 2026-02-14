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
    return TestClient(create_app(pr_resolver=FakePRResolver(), seed_config=_seed(), job_repo=repo))


def test_index_route_serves_frontend(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/")
    assert response.status_code == 200
    assert "BuildHarbor CI" in response.text
    assert '<script src="/app.js"></script>' in response.text


def test_app_js_route_serves_frontend_script(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/app.js")
    assert response.status_code == 200
    assert "(function ()" in response.text
