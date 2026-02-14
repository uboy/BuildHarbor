from __future__ import annotations

import argparse
from collections.abc import Sequence

import uvicorn

from backend.app import create_app


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BuildHarbor backend service runner")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host")
    parser.add_argument("--port", type=int, default=8080, help="Bind port")
    parser.add_argument("--log-level", default="info", choices=["critical", "error", "warning", "info", "debug"])
    parser.add_argument("--scheduler-poll-interval-sec", type=float, default=1.0)
    parser.add_argument("--scheduler-max-dispatch-per-tick", type=int, default=4)
    parser.add_argument("--scheduler-stale-agent-timeout-sec", type=int, default=0)
    parser.add_argument("--retention-poll-interval-sec", type=float, default=300.0)
    parser.add_argument("--retention-logs-ttl-sec", type=int, default=0)
    parser.add_argument("--retention-artifacts-ttl-sec", type=int, default=0)
    parser.add_argument("--retention-artifact-batch-size", type=int, default=1000)
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    return build_arg_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    uvicorn.run(
        create_app(
            scheduler_auto_start=True,
            scheduler_poll_interval_sec=args.scheduler_poll_interval_sec,
            scheduler_max_dispatch_per_tick=args.scheduler_max_dispatch_per_tick,
            scheduler_stale_agent_timeout_sec=args.scheduler_stale_agent_timeout_sec,
            retention_auto_start=(args.retention_logs_ttl_sec > 0 or args.retention_artifacts_ttl_sec > 0),
            retention_poll_interval_sec=args.retention_poll_interval_sec,
            retention_logs_ttl_sec=args.retention_logs_ttl_sec,
            retention_artifacts_ttl_sec=args.retention_artifacts_ttl_sec,
            retention_artifact_batch_size=args.retention_artifact_batch_size,
        ),
        host=args.host,
        port=args.port,
        log_level=args.log_level,
    )


if __name__ == "__main__":
    main()
