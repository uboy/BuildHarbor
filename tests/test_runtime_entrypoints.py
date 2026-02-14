from backend.migrate import parse_args as parse_migrate_args
from backend.main import parse_args as parse_backend_args
from agent.runner import build_headers, normalize_base_url, parse_args as parse_agent_args


def test_backend_main_parse_args() -> None:
    args = parse_backend_args(
        [
            "--host",
            "127.0.0.1",
            "--port",
            "9090",
            "--log-level",
            "debug",
            "--scheduler-poll-interval-sec",
            "0.5",
            "--scheduler-max-dispatch-per-tick",
            "8",
            "--scheduler-stale-agent-timeout-sec",
            "120",
            "--retention-poll-interval-sec",
            "60",
            "--retention-logs-ttl-sec",
            "86400",
            "--retention-artifacts-ttl-sec",
            "172800",
            "--retention-artifact-batch-size",
            "250",
        ]
    )
    assert args.host == "127.0.0.1"
    assert args.port == 9090
    assert args.log_level == "debug"
    assert args.scheduler_poll_interval_sec == 0.5
    assert args.scheduler_max_dispatch_per_tick == 8
    assert args.scheduler_stale_agent_timeout_sec == 120
    assert args.retention_poll_interval_sec == 60
    assert args.retention_logs_ttl_sec == 86400
    assert args.retention_artifacts_ttl_sec == 172800
    assert args.retention_artifact_batch_size == 250


def test_agent_main_parse_args() -> None:
    args = parse_agent_args(
        [
            "--backend-url",
            "http://backend:8080/",
            "--server-name",
            "build-01",
            "--agent-version",
            "2.0.0",
            "--poll-interval-sec",
            "1.5",
            "--pipeline-config",
            "config/agent_pipeline.yaml",
            "--workspace-root-template",
            "/tmp/work/{branch}/slot_{slot_no}",
            "--control-poll-interval-sec",
            "0.3",
            "--terminate-grace-sec",
            "1.0",
            "--token",
            "abc",
        ]
    )
    assert args.backend_url == "http://backend:8080/"
    assert args.server_name == "build-01"
    assert args.agent_version == "2.0.0"
    assert args.poll_interval_sec == 1.5
    assert args.pipeline_config == "config/agent_pipeline.yaml"
    assert args.workspace_root_template == "/tmp/work/{branch}/slot_{slot_no}"
    assert args.control_poll_interval_sec == 0.3
    assert args.terminate_grace_sec == 1.0
    assert args.token == "abc"


def test_agent_runner_helpers() -> None:
    assert normalize_base_url("http://x:1/") == "http://x:1"
    assert build_headers(None) == {"Content-Type": "application/json"}
    assert build_headers("tkn")["Authorization"] == "Bearer tkn"


def test_migrate_main_parse_args() -> None:
    args = parse_migrate_args(
        [
            "--database-url",
            "postgresql://user:pass@localhost:5432/buildharbor",
            "--migrations-dir",
            "db/runtime_migrations",
        ]
    )
    assert args.database_url.startswith("postgresql://")
    assert args.migrations_dir == "db/runtime_migrations"
