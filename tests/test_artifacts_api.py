import base64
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


def _client(tmp_path: Path) -> TestClient:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    return TestClient(create_app(pr_resolver=FakePRResolver(), seed_config=_seed(), job_repo=repo))


def _create_job(client: TestClient, mr_iid: str) -> str:
    created = client.post(
        "/api/v1/jobs",
        json={
            "pr_url": f"https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/{mr_iid}",
            "requested_server": "AUTO",
        },
    )
    assert created.status_code == 201
    return created.json()["job_id"]


def test_agent_upload_and_download_artifact(tmp_path: Path) -> None:
    client = _client(tmp_path)
    job_id = _create_job(client, "8001")

    content = b"artifact payload line"
    upload = client.post(
        f"/api/v1/agent/jobs/{job_id}/artifacts",
        json={
            "artifact_type": "build_log",
            "file_name": "build.log",
            "content_type": "text/plain",
            "content_base64": base64.b64encode(content).decode("ascii"),
            "exists_flag": True,
        },
    )
    assert upload.status_code == 201
    artifact_id = upload.json()["artifact_id"]
    assert upload.json()["size_bytes"] == len(content)
    assert upload.json()["exists_flag"] is True

    listing = client.get(f"/api/v1/jobs/{job_id}/artifacts")
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 1
    assert listing.json()["items"][0]["artifact_id"] == artifact_id

    metadata = client.get(f"/api/v1/jobs/{job_id}/artifacts/{artifact_id}")
    assert metadata.status_code == 200
    assert metadata.json()["file_name"] == "build.log"
    assert metadata.json()["artifact_type"] == "build_log"

    download = client.get(f"/api/v1/jobs/{job_id}/artifacts/{artifact_id}/download")
    assert download.status_code == 200
    assert download.content == content


def test_agent_upload_missing_artifact_metadata_only(tmp_path: Path) -> None:
    client = _client(tmp_path)
    job_id = _create_job(client, "8002")

    upload = client.post(
        f"/api/v1/agent/jobs/{job_id}/artifacts",
        json={
            "artifact_type": "sdk_log",
            "file_name": "sdk.log",
            "exists_flag": False,
        },
    )
    assert upload.status_code == 201
    artifact_id = upload.json()["artifact_id"]
    assert upload.json()["exists_flag"] is False

    download = client.get(f"/api/v1/jobs/{job_id}/artifacts/{artifact_id}/download")
    assert download.status_code == 404


def test_agent_upload_rejects_invalid_base64(tmp_path: Path) -> None:
    client = _client(tmp_path)
    job_id = _create_job(client, "8003")

    upload = client.post(
        f"/api/v1/agent/jobs/{job_id}/artifacts",
        json={
            "artifact_type": "build_log",
            "file_name": "build.log",
            "content_base64": "not-base64",
            "exists_flag": True,
        },
    )
    assert upload.status_code == 422
