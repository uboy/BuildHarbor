from pathlib import Path

import pytest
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


def _client(tmp_path: Path, **app_kwargs: object) -> TestClient:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    app = create_app(
        pr_resolver=FakePRResolver(),
        seed_config=_seed(),
        job_repo=repo,
        **app_kwargs,
    )
    return TestClient(app)


def test_login_endpoint_disabled_without_credentials(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 401


def test_create_app_rejects_partial_login_config(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="both username and password sha256"):
        _ = _client(tmp_path, login_username="admin")


def test_create_app_rejects_invalid_password_sha256(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="64 hex chars"):
        _ = _client(
            tmp_path,
            login_username="admin",
            login_password_sha256="not-a-hash",
            login_access_token="token",
        )
