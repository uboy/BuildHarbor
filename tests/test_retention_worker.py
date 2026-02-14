from datetime import UTC, datetime
from pathlib import Path

from starlette.testclient import TestClient

from backend.app import create_app
from backend.config import SeedConfig
from backend.pr_resolver import PullRequestMeta
from backend.retention import RetentionService
from backend.storage import JobCreateInput, SQLiteJobRepository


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


def test_retention_service_sweeps_logs_and_artifacts(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    created = repo.create_job(
        JobCreateInput(
            pr_url="https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/77",
            requested_server="AUTO",
            provider="gitcode",
            project_path="openharmony/arkui_ace_engine",
            mr_iid="77",
            target_branch="master",
        )
    )
    repo.append_log_chunk(job_id=created.id, chunk_seq=0, step_seq=1, stream="stdout", text="old log")

    rel_path = Path(created.id) / "build.log"
    file_path = artifacts_dir / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("artifact", encoding="utf-8")
    artifact = repo.register_artifact(
        job_id=created.id,
        artifact_type="build.log",
        file_name="build.log",
        content_type="text/plain",
        storage_path=rel_path.as_posix(),
        size_bytes=8,
        sha256="deadbeef",
        exists_flag=True,
    )

    old_iso = "2000-01-01T00:00:00+00:00"
    with repo._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE job_logs SET created_at = ? WHERE job_id = ?", (old_iso, created.id))
        conn.execute("UPDATE job_artifacts SET created_at = ? WHERE id = ?", (old_iso, artifact.id))

    retention = RetentionService(
        job_repo=repo,
        artifacts_dir=artifacts_dir,
        logs_ttl_sec=1,
        artifacts_ttl_sec=1,
        artifact_batch_size=100,
    )
    result = retention.sweep_once(now=datetime.now(tz=UTC))

    assert result.log_chunks_deleted == 1
    assert result.artifacts_deleted == 1
    assert result.artifact_files_deleted == 1
    assert result.artifact_files_missing == 0
    assert repo.list_log_chunks(job_id=created.id) == []
    assert repo.list_artifacts(created.id) == []
    assert not file_path.exists()


def test_retention_admin_api_run_requires_admin_token(tmp_path: Path) -> None:
    repo = SQLiteJobRepository(tmp_path / "jobs.sqlite3")
    app = create_app(
        pr_resolver=FakePRResolver(),
        seed_config=_seed(),
        job_repo=repo,
        admin_token="adm-token",
        retention_logs_ttl_sec=1,
        retention_artifacts_ttl_sec=1,
    )
    client = TestClient(app)

    no_auth = client.post("/api/v1/admin/retention/run", json={})
    assert no_auth.status_code == 401

    wrong = client.post("/api/v1/admin/retention/run", headers={"Authorization": "Bearer wrong"}, json={})
    assert wrong.status_code == 403

    good = client.post("/api/v1/admin/retention/run", headers={"Authorization": "Bearer adm-token"}, json={})
    assert good.status_code == 200
    assert "retention_worker" in good.json()
