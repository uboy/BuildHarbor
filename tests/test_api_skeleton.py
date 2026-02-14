import hashlib
from pathlib import Path

from starlette.testclient import TestClient

from backend.app import create_app
from backend.config import SeedConfig
from backend.pr_resolver import PullRequestMeta
from backend.storage import SQLiteJobRepository


class FakePRResolver:
    def resolve(self, pr_url: str) -> PullRequestMeta:
        if pr_url == "not-a-url":
            raise ValueError("PR URL must be HTTPS")
        if "unsupported-branch" in pr_url:
            return PullRequestMeta(
                provider="gitcode",
                host="gitcode.com",
                project_path="openharmony/arkui_ace_engine",
                mr_iid="777",
                target_branch="release-5.0",
                source_branch="feature/x",
                title="unsupported",
                web_url=pr_url,
            )
        if "unknown-repo" in pr_url:
            return PullRequestMeta(
                provider="gitcode",
                host="gitcode.com",
                project_path="openharmony/unknown_repo",
                mr_iid="888",
                target_branch="master",
                source_branch="feature/x",
                title="unknown repo",
                web_url=pr_url,
            )
        return PullRequestMeta(
            provider="gitcode",
            host="gitcode.com",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="42",
            target_branch="master",
            source_branch="feature/x",
            title="ok",
            web_url=pr_url,
        )


def _client(
    tmp_path: Path,
    seed_config: SeedConfig | None = None,
    *,
    login_username: str | None = None,
    login_password_sha256: str | None = None,
    login_access_token: str | None = None,
) -> TestClient:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    return TestClient(
        create_app(
            pr_resolver=FakePRResolver(),
            job_repo=repo,
            seed_config=seed_config,
            login_username=login_username,
            login_password_sha256=login_password_sha256,
            login_access_token=login_access_token,
        )
    )


def _tiny_seed() -> SeedConfig:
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


def test_health_endpoint(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_login_endpoint_success(tmp_path: Path) -> None:
    password = "admin-pass"
    password_sha256 = hashlib.sha256(password.encode("utf-8")).hexdigest()
    client = _client(
        tmp_path,
        login_username="admin",
        login_password_sha256=password_sha256,
        login_access_token="login-token-admin",
    )
    response = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
    assert response.status_code == 200
    assert response.json()["access_token"] == "login-token-admin"


def test_login_endpoint_invalid_credentials(tmp_path: Path) -> None:
    password_sha256 = hashlib.sha256("admin-pass".encode("utf-8")).hexdigest()
    client = _client(
        tmp_path,
        login_username="admin",
        login_password_sha256=password_sha256,
        login_access_token="login-token-admin",
    )
    response = client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong"})
    assert response.status_code == 401


def test_create_job_contract_auto_server(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/1234",
            "requested_server": "AUTO",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "QUEUED"
    assert body["target_branch"] == "master"
    assert body["requested_server"] == "AUTO"
    assert body["project_path"] == "openharmony/arkui_ace_engine"
    assert body["provider"] == "gitcode"
    assert body["job_id"]


def test_create_job_contract_selected_server(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42",
            "requested_server": "build-03",
        },
    )
    assert response.status_code == 201
    assert response.json()["requested_server"] == "build-03"


def test_create_job_rejects_invalid_pr_url(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "not-a-url",
            "requested_server": "AUTO",
        },
    )
    assert response.status_code == 422


def test_create_job_rejects_invalid_server_selector(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42",
            "requested_server": "random-server",
        },
    )
    assert response.status_code == 422


def test_create_job_rejects_unknown_repo_mapping(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/unknown-repo/merge_requests/42?mode=unknown-repo",
            "requested_server": "AUTO",
        },
    )
    assert response.status_code == 422
    assert "no active repo mapping" in response.json()["error"]


def test_create_job_rejects_unsupported_target_branch(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42?mode=unsupported-branch",
            "requested_server": "AUTO",
        },
    )
    assert response.status_code == 422
    assert "unsupported target branch" in response.json()["error"]


def test_list_jobs_returns_created_jobs(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for mr_iid in ("1", "2"):
        response = client.post(
            "/api/v1/jobs",
            json={
                "pr_url": f"https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/{mr_iid}",
                "requested_server": "AUTO",
            },
        )
        assert response.status_code == 201

    listing = client.get("/api/v1/jobs")
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert len(items) == 2


def test_get_job_returns_single_job(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/99",
            "requested_server": "build-02",
        },
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]

    fetched = client.get(f"/api/v1/jobs/{job_id}")
    assert fetched.status_code == 200
    assert fetched.json()["job_id"] == job_id
    assert fetched.json()["requested_server"] == "build-02"


def test_retry_job_creates_new_job_with_parent_link(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/101",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    original_job_id = created.json()["job_id"]

    retried = client.post(f"/api/v1/jobs/{original_job_id}/retry", json={"requested_server": "build-01"})
    assert retried.status_code == 201
    body = retried.json()
    assert body["job_id"] != original_job_id
    assert body["parent_job_id"] == original_job_id
    assert body["requested_server"] == "build-01"


def test_dispatch_endpoint_assigns_queued_job(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/110",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]

    dispatch = client.post("/api/v1/admin/scheduler/dispatch")
    assert dispatch.status_code == 200
    assert dispatch.json()["dispatched"] is True

    fetched = client.get(f"/api/v1/jobs/{job_id}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "ASSIGNED"
    assert fetched.json()["assigned_server"] is not None
    assert fetched.json()["assigned_slot_id"] is not None


def test_dispatch_respects_requested_server_when_busy(tmp_path: Path) -> None:
    client = _client(tmp_path, seed_config=_tiny_seed())
    first = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/201",
            "requested_server": "build-01",
        },
    )
    assert first.status_code == 201

    second = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/202",
            "requested_server": "build-01",
        },
    )
    assert second.status_code == 201
    second_job_id = second.json()["job_id"]

    first_dispatch = client.post("/api/v1/admin/scheduler/dispatch")
    assert first_dispatch.status_code == 200
    assert first_dispatch.json()["dispatched"] is True
    assert first_dispatch.json()["assignment"]["server_name"] == "build-01"

    second_dispatch = client.post("/api/v1/admin/scheduler/dispatch")
    assert second_dispatch.status_code == 200
    assert second_dispatch.json()["dispatched"] is False

    second_job = client.get(f"/api/v1/jobs/{second_job_id}")
    assert second_job.status_code == 200
    assert second_job.json()["status"] == "QUEUED"


def test_list_jobs_rejects_invalid_limit_query(tmp_path: Path) -> None:
    client = _client(tmp_path)
    response = client.get("/api/v1/jobs?limit=bad")
    assert response.status_code == 422
    assert "limit" in response.json()["error"]


def test_job_logs_rejects_invalid_from_seq_query(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/303",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]

    response = client.get(f"/api/v1/jobs/{job_id}/logs?from_seq=oops")
    assert response.status_code == 422
    assert "from_seq" in response.json()["error"]


def test_job_stream_rejects_invalid_max_wait_sec_query(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/304",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    job_id = created.json()["job_id"]

    response = client.get(f"/api/v1/jobs/{job_id}/logs/stream?max_wait_sec=wrong")
    assert response.status_code == 422
    assert "max_wait_sec" in response.json()["error"]
