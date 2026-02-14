from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from backend.migrations import DEFAULT_MIGRATIONS_DIR, run_postgres_migrations


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BuildHarbor Postgres migration runner")
    parser.add_argument("--database-url", default=os.getenv("BUILDHARBOR_DATABASE_URL"))
    parser.add_argument("--migrations-dir", default=str(DEFAULT_MIGRATIONS_DIR))
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    return build_arg_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    database_url = (args.database_url or "").strip()
    if not database_url:
        raise SystemExit("database URL is required (use --database-url or BUILDHARBOR_DATABASE_URL)")

    applied = run_postgres_migrations(
        database_url=database_url,
        migrations_dir=Path(args.migrations_dir),
    )
    if applied:
        print(f"Applied migrations ({len(applied)}):")
        for item in applied:
            print(f"- {item}")
    else:
        print("No new migrations to apply.")


if __name__ == "__main__":
    main()
