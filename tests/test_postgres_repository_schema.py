import sys
from types import SimpleNamespace

import pytest

from backend.storage import PostgresJobRepository


class _FakeCursor:
    def __init__(self, existing_tables: set[str]) -> None:
        self._existing_tables = existing_tables
        self._rows: list[dict[str, str]] = []

    def execute(self, sql: str, params: tuple[object, ...]) -> None:
        normalized = " ".join(sql.lower().split())
        if "from information_schema.tables" in normalized:
            requested = {str(item) for item in params}
            self._rows = [{"table_name": name} for name in self._existing_tables if name in requested]
            return
        self._rows = []

    def fetchall(self) -> list[dict[str, str]]:
        return list(self._rows)

    def fetchone(self):  # type: ignore[no-untyped-def]
        if not self._rows:
            return None
        return self._rows[0]


class _FakeConnection:
    def __init__(self, existing_tables: set[str]) -> None:
        self._existing_tables = existing_tables

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._existing_tables)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _install_fake_psycopg(monkeypatch, existing_tables: set[str]) -> None:  # type: ignore[no-untyped-def]
    fake_psycopg = SimpleNamespace(
        connect=lambda *_args, **_kwargs: _FakeConnection(existing_tables),
    )
    fake_psycopg_rows = SimpleNamespace(dict_row=object())
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", fake_psycopg_rows)


def test_postgres_repository_schema_guard_passes_when_tables_exist(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _install_fake_psycopg(monkeypatch, set(PostgresJobRepository.REQUIRED_TABLES))
    repo = PostgresJobRepository("postgresql://user:pass@localhost:5432/buildharbor")
    assert repo is not None


def test_postgres_repository_schema_guard_fails_when_table_missing(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    missing = "job_logs"
    existing = set(PostgresJobRepository.REQUIRED_TABLES) - {missing}
    _install_fake_psycopg(monkeypatch, existing)

    with pytest.raises(RuntimeError, match=missing):
        PostgresJobRepository("postgresql://user:pass@localhost:5432/buildharbor")
