from __future__ import annotations

from pathlib import Path
from typing import Any

DEFAULT_MIGRATIONS_DIR = Path("db/runtime_migrations")


def list_migration_files(migrations_dir: Path) -> list[Path]:
    if not migrations_dir.exists():
        raise FileNotFoundError(f"migrations directory does not exist: {migrations_dir}")
    files = sorted(path for path in migrations_dir.iterdir() if path.is_file() and path.suffix == ".sql")
    return files


def _load_psycopg() -> Any:
    try:
        import psycopg  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Migration runner requires psycopg package. Install with `pip install psycopg[binary]`.") from exc
    return psycopg


def run_postgres_migrations(
    database_url: str,
    *,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
    psycopg_module: Any | None = None,
) -> list[str]:
    normalized_url = database_url.strip()
    if not normalized_url.lower().startswith(("postgresql://", "postgres://")):
        raise ValueError("database_url must use postgresql:// or postgres:// scheme")

    migration_files = list_migration_files(migrations_dir)
    psycopg = psycopg_module or _load_psycopg()
    applied: list[str] = []

    with psycopg.connect(normalized_url) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            for migration_path in migration_files:
                version = migration_path.name
                cursor.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = %s LIMIT 1",
                    (version,),
                )
                if cursor.fetchone() is not None:
                    continue
                sql = migration_path.read_text(encoding="utf-8")
                cursor.execute(sql)
                cursor.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)",
                    (version,),
                )
                applied.append(version)
    return applied
