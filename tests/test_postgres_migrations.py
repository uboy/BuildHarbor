from pathlib import Path

import pytest

from backend.migrations import list_migration_files, run_postgres_migrations


class _FakeCursor:
    def __init__(self, applied_versions: set[str], executed_sql: list[tuple[str, tuple[object, ...]]]) -> None:
        self._applied_versions = applied_versions
        self._executed_sql = executed_sql
        self._fetchone: tuple[int] | None = None

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        return None

    def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
        payload = tuple(params or ())
        self._executed_sql.append((sql, payload))
        normalized = " ".join(sql.lower().split())
        if normalized.startswith("select 1 from schema_migrations where version = %s limit 1"):
            version = str(payload[0])
            self._fetchone = (1,) if version in self._applied_versions else None
            return
        if normalized.startswith("insert into schema_migrations"):
            version = str(payload[0])
            self._applied_versions.add(version)
        self._fetchone = None

    def fetchone(self) -> tuple[int] | None:
        return self._fetchone


class _FakeConnection:
    def __init__(self) -> None:
        self.applied_versions: set[str] = set()
        self.executed_sql: list[tuple[str, tuple[object, ...]]] = []

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.applied_versions, self.executed_sql)


class _FakePsycopg:
    def __init__(self) -> None:
        self.last_url: str | None = None
        self.connection = _FakeConnection()

    def connect(self, url: str) -> _FakeConnection:
        self.last_url = url
        return self.connection


def test_list_migration_files_returns_sorted_sql_only(tmp_path: Path) -> None:
    (tmp_path / "0020_two.sql").write_text("SELECT 2;", encoding="utf-8")
    (tmp_path / "0010_one.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "README.txt").write_text("ignore", encoding="utf-8")
    found = list_migration_files(tmp_path)
    assert [item.name for item in found] == ["0010_one.sql", "0020_two.sql"]


def test_run_postgres_migrations_applies_once(tmp_path: Path) -> None:
    (tmp_path / "0010_one.sql").write_text("CREATE TABLE t_one(id INT);", encoding="utf-8")
    (tmp_path / "0020_two.sql").write_text("CREATE TABLE t_two(id INT);", encoding="utf-8")
    fake = _FakePsycopg()

    first = run_postgres_migrations(
        "postgresql://user:pass@localhost:5432/buildharbor",
        migrations_dir=tmp_path,
        psycopg_module=fake,
    )
    second = run_postgres_migrations(
        "postgresql://user:pass@localhost:5432/buildharbor",
        migrations_dir=tmp_path,
        psycopg_module=fake,
    )

    assert first == ["0010_one.sql", "0020_two.sql"]
    assert second == []
    assert fake.last_url == "postgresql://user:pass@localhost:5432/buildharbor"


def test_run_postgres_migrations_rejects_non_postgres_url(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="postgres"):
        run_postgres_migrations("sqlite:///tmp/jobs.db", migrations_dir=tmp_path)
