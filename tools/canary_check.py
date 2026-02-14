from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from backend.storage import PostgresJobRepository


@dataclass(frozen=True, slots=True)
class CanaryCheckResult:
    name: str
    ok: bool
    details: str


@dataclass(frozen=True, slots=True)
class CanaryConfig:
    base_url: str
    admin_token: str | None
    timeout_sec: int
    stale_after_sec: int
    min_ready_agents: int
    database_url: str | None
    require_postgres: bool


class HttpTransport(Protocol):
    def get_json(self, url: str, headers: dict[str, str], timeout_sec: int) -> tuple[int, dict[str, Any]]:
        pass


class UrlLibHttpTransport:
    def get_json(self, url: str, headers: dict[str, str], timeout_sec: int) -> tuple[int, dict[str, Any]]:
        request = Request(url=url, headers=headers, method="GET")
        try:
            with urlopen(request, timeout=timeout_sec) as response:  # noqa: S310
                payload = json.loads(response.read().decode("utf-8"))
                return int(response.status), payload
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")
            try:
                payload = json.loads(body) if body else {}
            except json.JSONDecodeError:
                payload = {"raw": body}
            return int(exc.code), payload
        except URLError as exc:
            raise RuntimeError(f"HTTP request failed: {url}: {exc}") from exc


def normalize_base_url(base_url: str) -> str:
    return base_url.rstrip("/")


def build_headers(admin_token: str | None) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if admin_token:
        headers["Authorization"] = f"Bearer {admin_token}"
    return headers


def _check_health(transport: HttpTransport, config: CanaryConfig) -> CanaryCheckResult:
    status, payload = transport.get_json(
        f"{config.base_url}/api/v1/health",
        headers={"Accept": "application/json"},
        timeout_sec=config.timeout_sec,
    )
    if status != 200:
        return CanaryCheckResult(name="health", ok=False, details=f"status={status}")
    if str(payload.get("status")) != "ok":
        return CanaryCheckResult(name="health", ok=False, details=f"unexpected payload status={payload.get('status')}")
    return CanaryCheckResult(name="health", ok=True, details="ok")


def _check_scheduler_status(transport: HttpTransport, config: CanaryConfig) -> CanaryCheckResult:
    status, payload = transport.get_json(
        f"{config.base_url}/api/v1/admin/scheduler/status",
        headers=build_headers(config.admin_token),
        timeout_sec=config.timeout_sec,
    )
    if status != 200:
        return CanaryCheckResult(name="scheduler_status", ok=False, details=f"status={status}")
    worker = payload.get("scheduler_worker")
    if not isinstance(worker, dict):
        return CanaryCheckResult(name="scheduler_status", ok=False, details="missing scheduler_worker object")
    if "running" not in worker:
        return CanaryCheckResult(name="scheduler_status", ok=False, details="scheduler_worker.running missing")
    return CanaryCheckResult(name="scheduler_status", ok=True, details="ok")


def _check_retention_status(transport: HttpTransport, config: CanaryConfig) -> CanaryCheckResult:
    status, payload = transport.get_json(
        f"{config.base_url}/api/v1/admin/retention/status",
        headers=build_headers(config.admin_token),
        timeout_sec=config.timeout_sec,
    )
    if status != 200:
        return CanaryCheckResult(name="retention_status", ok=False, details=f"status={status}")
    worker = payload.get("retention_worker")
    if not isinstance(worker, dict):
        return CanaryCheckResult(name="retention_status", ok=False, details="missing retention_worker object")
    if "running" not in worker:
        return CanaryCheckResult(name="retention_status", ok=False, details="retention_worker.running missing")
    return CanaryCheckResult(name="retention_status", ok=True, details="ok")


def _check_agent_readiness(transport: HttpTransport, config: CanaryConfig) -> CanaryCheckResult:
    status, payload = transport.get_json(
        f"{config.base_url}/api/v1/admin/agents?stale_after_sec={config.stale_after_sec}",
        headers=build_headers(config.admin_token),
        timeout_sec=config.timeout_sec,
    )
    if status != 200:
        return CanaryCheckResult(name="agent_readiness", ok=False, details=f"status={status}")
    items = payload.get("items")
    if not isinstance(items, list):
        return CanaryCheckResult(name="agent_readiness", ok=False, details="agents payload has no items list")
    ready_agents = 0
    stale_agents = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        if bool(item.get("stale")):
            stale_agents += 1
        else:
            ready_agents += 1
    if ready_agents < config.min_ready_agents:
        return CanaryCheckResult(
            name="agent_readiness",
            ok=False,
            details=f"ready_agents={ready_agents} < min_required={config.min_ready_agents}; stale_agents={stale_agents}",
        )
    return CanaryCheckResult(
        name="agent_readiness",
        ok=True,
        details=f"ready_agents={ready_agents}, stale_agents={stale_agents}",
    )


def _check_metrics(transport: HttpTransport, config: CanaryConfig) -> CanaryCheckResult:
    status, payload = transport.get_json(
        f"{config.base_url}/api/v1/admin/metrics?stale_after_sec={config.stale_after_sec}",
        headers=build_headers(config.admin_token),
        timeout_sec=config.timeout_sec,
    )
    if status != 200:
        return CanaryCheckResult(name="metrics", ok=False, details=f"status={status}")
    if "scheduler_worker" not in payload:
        return CanaryCheckResult(name="metrics", ok=False, details="scheduler_worker missing in metrics")
    if "retention_worker" not in payload:
        return CanaryCheckResult(name="metrics", ok=False, details="retention_worker missing in metrics")
    return CanaryCheckResult(name="metrics", ok=True, details="ok")


def _default_postgres_probe(database_url: str) -> CanaryCheckResult:
    try:
        import psycopg  # type: ignore
    except ImportError as exc:
        return CanaryCheckResult(name="postgres", ok=False, details=f"psycopg not installed: {exc}")

    try:
        with psycopg.connect(database_url) as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1")
                row = cursor.fetchone()
                if row is None:
                    return CanaryCheckResult(name="postgres", ok=False, details="SELECT 1 returned no rows")

                cursor.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name = 'schema_migrations'
                    LIMIT 1
                    """
                )
                if cursor.fetchone() is None:
                    return CanaryCheckResult(name="postgres", ok=False, details="schema_migrations table missing")

                required_tables = tuple(PostgresJobRepository.REQUIRED_TABLES)
                placeholders = ", ".join(["%s"] * len(required_tables))
                cursor.execute(
                    f"""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_name IN ({placeholders})
                    """,
                    required_tables,
                )
                rows = cursor.fetchall()
                existing = {str(item[0]) for item in rows}
                missing = [table for table in required_tables if table not in existing]
                if missing:
                    return CanaryCheckResult(
                        name="postgres",
                        ok=False,
                        details="missing runtime tables: " + ", ".join(missing),
                    )

                cursor.execute("SELECT COUNT(1) FROM schema_migrations")
                migration_row = cursor.fetchone()
                migration_count = int(migration_row[0]) if migration_row else 0
                if migration_count <= 0:
                    return CanaryCheckResult(name="postgres", ok=False, details="schema_migrations is empty")
    except Exception as exc:  # noqa: BLE001
        return CanaryCheckResult(name="postgres", ok=False, details=f"connection/query failed: {exc}")
    return CanaryCheckResult(name="postgres", ok=True, details="ok")


def _check_postgres(
    config: CanaryConfig,
    postgres_probe: Callable[[str], CanaryCheckResult],
) -> CanaryCheckResult:
    database_url = (config.database_url or "").strip()
    if not database_url:
        if config.require_postgres:
            return CanaryCheckResult(name="postgres", ok=False, details="database URL is required")
        return CanaryCheckResult(name="postgres", ok=True, details="skipped (no database url)")

    scheme = urlsplit(database_url).scheme.lower()
    if scheme not in {"postgresql", "postgres"}:
        if config.require_postgres:
            return CanaryCheckResult(name="postgres", ok=False, details=f"non-postgres URL: scheme={scheme}")
        return CanaryCheckResult(name="postgres", ok=True, details=f"skipped (non-postgres scheme={scheme})")
    return postgres_probe(database_url)


def run_canary_checks(
    config: CanaryConfig,
    *,
    transport: HttpTransport | None = None,
    postgres_probe: Callable[[str], CanaryCheckResult] | None = None,
) -> list[CanaryCheckResult]:
    active_transport = transport or UrlLibHttpTransport()
    active_probe = postgres_probe or _default_postgres_probe

    checks: list[tuple[str, Callable[[], CanaryCheckResult]]] = [
        ("health", lambda: _check_health(active_transport, config)),
        ("scheduler_status", lambda: _check_scheduler_status(active_transport, config)),
        ("retention_status", lambda: _check_retention_status(active_transport, config)),
        ("agent_readiness", lambda: _check_agent_readiness(active_transport, config)),
        ("metrics", lambda: _check_metrics(active_transport, config)),
        ("postgres", lambda: _check_postgres(config, active_probe)),
    ]

    results: list[CanaryCheckResult] = []
    for name, run_check in checks:
        try:
            results.append(run_check())
        except Exception as exc:  # noqa: BLE001
            results.append(CanaryCheckResult(name=name, ok=False, details=f"exception: {exc}"))
    return results


def print_report(results: list[CanaryCheckResult]) -> None:
    for result in results:
        state = "PASS" if result.ok else "FAIL"
        print(f"[{state}] {result.name}: {result.details}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BuildHarbor canary readiness checks")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--admin-token", default=os.getenv("BUILDHARBOR_ADMIN_TOKEN"))
    parser.add_argument("--timeout-sec", type=int, default=10)
    parser.add_argument("--stale-after-sec", type=int, default=120)
    parser.add_argument("--min-ready-agents", type=int, default=1)
    parser.add_argument("--database-url", default=os.getenv("BUILDHARBOR_DATABASE_URL"))
    parser.add_argument("--require-postgres", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    config = CanaryConfig(
        base_url=normalize_base_url(args.base_url),
        admin_token=args.admin_token,
        timeout_sec=args.timeout_sec,
        stale_after_sec=args.stale_after_sec,
        min_ready_agents=args.min_ready_agents,
        database_url=args.database_url,
        require_postgres=bool(args.require_postgres),
    )
    results = run_canary_checks(config)
    print_report(results)
    all_ok = all(result.ok for result in results)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
