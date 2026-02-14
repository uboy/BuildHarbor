from pathlib import Path

from backend.repository_factory import create_job_repository, resolve_repository_target
from backend.storage import SQLiteJobRepository


def test_resolve_repository_target_defaults_to_sqlite_env(monkeypatch) -> None:
    monkeypatch.delenv("BUILDHARBOR_DATABASE_URL", raising=False)
    monkeypatch.setenv("BUILDHARBOR_SQLITE_PATH", "tmp/jobs.sqlite3")
    kind, value = resolve_repository_target()
    assert kind == "sqlite"
    assert value == "tmp/jobs.sqlite3"


def test_resolve_repository_target_supports_postgres_url() -> None:
    kind, value = resolve_repository_target("postgresql://user:pass@localhost:5432/buildharbor")
    assert kind == "postgres"
    assert value.startswith("postgresql://")


def test_resolve_repository_target_rejects_unsupported_scheme() -> None:
    try:
        resolve_repository_target("mysql://localhost/db")
    except ValueError as exc:
        assert "unsupported" in str(exc)
    else:
        raise AssertionError("Expected ValueError for unsupported URL scheme")


def test_create_job_repository_sqlite_default(tmp_path: Path, monkeypatch) -> None:
    sqlite_path = tmp_path / "jobs.sqlite3"
    monkeypatch.delenv("BUILDHARBOR_DATABASE_URL", raising=False)
    monkeypatch.setenv("BUILDHARBOR_SQLITE_PATH", str(sqlite_path))
    repo = create_job_repository()
    assert isinstance(repo, SQLiteJobRepository)
    assert sqlite_path.exists()


def test_create_job_repository_uses_postgres_builder() -> None:
    captured: dict[str, str] = {}
    sentinel = object()

    def _builder(dsn: str):  # type: ignore[no-untyped-def]
        captured["dsn"] = dsn
        return sentinel

    repo = create_job_repository(
        "postgresql://user:pass@localhost:5432/buildharbor",
        postgres_builder=_builder,
    )
    assert repo is sentinel
    assert captured["dsn"].startswith("postgresql://")
