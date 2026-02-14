from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from backend.storage import JobRepository, PostgresJobRepository, SQLiteJobRepository

DEFAULT_SQLITE_PATH = Path("data/buildharbor-dev.db")


def resolve_repository_target(database_url: str | None = None) -> tuple[str, str]:
    configured_url = database_url
    if configured_url is None:
        env_url = os.getenv("BUILDHARBOR_DATABASE_URL")
        configured_url = env_url.strip() if env_url else ""
    configured_url = configured_url.strip()

    if not configured_url:
        sqlite_path = os.getenv("BUILDHARBOR_SQLITE_PATH", str(DEFAULT_SQLITE_PATH)).strip()
        return ("sqlite", sqlite_path or str(DEFAULT_SQLITE_PATH))

    lowered = configured_url.lower()
    if lowered.startswith("postgresql://") or lowered.startswith("postgres://"):
        return ("postgres", configured_url)
    if lowered.startswith("sqlite:///"):
        return ("sqlite", configured_url.removeprefix("sqlite:///"))
    raise ValueError("unsupported BUILDHARBOR_DATABASE_URL scheme; expected postgresql:// or sqlite:///")


def create_job_repository(
    database_url: str | None = None,
    *,
    postgres_builder: Callable[[str], JobRepository] | None = None,
) -> JobRepository:
    target_type, target_value = resolve_repository_target(database_url)
    if target_type == "sqlite":
        return SQLiteJobRepository(Path(target_value))

    builder = postgres_builder or PostgresJobRepository
    return builder(target_value)
