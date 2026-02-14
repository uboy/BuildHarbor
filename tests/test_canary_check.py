from typing import Any

from tools.canary_check import CanaryCheckResult, CanaryConfig, build_arg_parser, normalize_base_url, run_canary_checks


class FakeTransport:
    def __init__(self, payload_by_url: dict[str, tuple[int, dict[str, Any]]]) -> None:
        self._payload_by_url = payload_by_url

    def get_json(self, url: str, headers: dict[str, str], timeout_sec: int) -> tuple[int, dict[str, Any]]:
        _ = headers
        _ = timeout_sec
        if url not in self._payload_by_url:
            raise AssertionError(f"unexpected url: {url}")
        return self._payload_by_url[url]


def test_normalize_base_url() -> None:
    assert normalize_base_url("http://x:1/") == "http://x:1"
    assert normalize_base_url("http://x:1") == "http://x:1"


def test_canary_arg_parser() -> None:
    args = build_arg_parser().parse_args(
        [
            "--base-url",
            "http://backend:8080/",
            "--admin-token",
            "adm",
            "--timeout-sec",
            "7",
            "--stale-after-sec",
            "300",
            "--min-ready-agents",
            "2",
            "--database-url",
            "postgresql://u:p@db:5432/buildharbor",
            "--require-postgres",
        ]
    )
    assert args.base_url == "http://backend:8080/"
    assert args.admin_token == "adm"
    assert args.timeout_sec == 7
    assert args.stale_after_sec == 300
    assert args.min_ready_agents == 2
    assert args.database_url.startswith("postgresql://")
    assert args.require_postgres is True


def test_run_canary_checks_success() -> None:
    config = CanaryConfig(
        base_url="http://backend:8080",
        admin_token="adm",
        timeout_sec=3,
        stale_after_sec=120,
        min_ready_agents=1,
        database_url="postgresql://u:p@db:5432/buildharbor",
        require_postgres=True,
    )
    transport = FakeTransport(
        {
            "http://backend:8080/api/v1/health": (200, {"status": "ok"}),
            "http://backend:8080/api/v1/admin/scheduler/status": (200, {"scheduler_worker": {"running": True}}),
            "http://backend:8080/api/v1/admin/retention/status": (200, {"retention_worker": {"running": True}}),
            "http://backend:8080/api/v1/admin/agents?stale_after_sec=120": (
                200,
                {"items": [{"server_name": "build-01", "stale": False}]},
            ),
            "http://backend:8080/api/v1/admin/metrics?stale_after_sec=120": (
                200,
                {"scheduler_worker": {"running": True}, "retention_worker": {"running": True}},
            ),
        }
    )

    results = run_canary_checks(
        config,
        transport=transport,
        postgres_probe=lambda _url: CanaryCheckResult(name="postgres", ok=True, details="ok"),
    )

    assert all(item.ok for item in results)
    names = [item.name for item in results]
    assert "health" in names
    assert "scheduler_status" in names
    assert "retention_status" in names
    assert "agent_readiness" in names
    assert "metrics" in names
    assert "postgres" in names


def test_run_canary_checks_fails_when_ready_agents_below_threshold() -> None:
    config = CanaryConfig(
        base_url="http://backend:8080",
        admin_token="adm",
        timeout_sec=3,
        stale_after_sec=120,
        min_ready_agents=2,
        database_url=None,
        require_postgres=False,
    )
    transport = FakeTransport(
        {
            "http://backend:8080/api/v1/health": (200, {"status": "ok"}),
            "http://backend:8080/api/v1/admin/scheduler/status": (200, {"scheduler_worker": {"running": True}}),
            "http://backend:8080/api/v1/admin/retention/status": (200, {"retention_worker": {"running": True}}),
            "http://backend:8080/api/v1/admin/agents?stale_after_sec=120": (
                200,
                {"items": [{"server_name": "build-01", "stale": False}]},
            ),
            "http://backend:8080/api/v1/admin/metrics?stale_after_sec=120": (
                200,
                {"scheduler_worker": {"running": True}, "retention_worker": {"running": True}},
            ),
        }
    )
    results = run_canary_checks(
        config,
        transport=transport,
        postgres_probe=lambda _url: CanaryCheckResult(name="postgres", ok=True, details="ok"),
    )

    failed = {item.name: item for item in results if not item.ok}
    assert "agent_readiness" in failed


def test_run_canary_checks_requires_postgres_url_when_flag_set() -> None:
    config = CanaryConfig(
        base_url="http://backend:8080",
        admin_token="adm",
        timeout_sec=3,
        stale_after_sec=120,
        min_ready_agents=1,
        database_url=None,
        require_postgres=True,
    )
    transport = FakeTransport(
        {
            "http://backend:8080/api/v1/health": (200, {"status": "ok"}),
            "http://backend:8080/api/v1/admin/scheduler/status": (200, {"scheduler_worker": {"running": True}}),
            "http://backend:8080/api/v1/admin/retention/status": (200, {"retention_worker": {"running": True}}),
            "http://backend:8080/api/v1/admin/agents?stale_after_sec=120": (
                200,
                {"items": [{"server_name": "build-01", "stale": False}]},
            ),
            "http://backend:8080/api/v1/admin/metrics?stale_after_sec=120": (
                200,
                {"scheduler_worker": {"running": True}, "retention_worker": {"running": True}},
            ),
        }
    )
    results = run_canary_checks(
        config,
        transport=transport,
        postgres_probe=lambda _url: CanaryCheckResult(name="postgres", ok=True, details="ok"),
    )
    postgres = [item for item in results if item.name == "postgres"]
    assert len(postgres) == 1
    assert postgres[0].ok is False
