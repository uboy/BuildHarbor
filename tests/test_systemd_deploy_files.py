from pathlib import Path


def test_backend_service_has_migration_prestart_hook() -> None:
    service = Path("deploy/systemd/buildharbor-backend.service").read_text(encoding="utf-8")
    assert "ExecStartPre=/bin/bash /opt/buildharbor/deploy/systemd/backend-prestart.sh" in service


def test_backend_prestart_runs_postgres_migrations_conditionally() -> None:
    script = Path("deploy/systemd/backend-prestart.sh").read_text(encoding="utf-8")
    assert "BUILDHARBOR_DATABASE_URL" in script
    assert "postgres://" in script
    assert "python3 -m backend.migrate" in script


def test_backend_env_example_mentions_database_settings() -> None:
    env_example = Path("deploy/systemd/backend.env.example").read_text(encoding="utf-8")
    assert "BUILDHARBOR_DATABASE_URL" in env_example
    assert "BUILDHARBOR_SQLITE_PATH" in env_example
