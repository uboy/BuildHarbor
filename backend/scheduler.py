from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from backend.config import SeedConfig
from backend.storage import DispatchRecord, JobRepository


@dataclass(frozen=True, slots=True)
class DispatchResult:
    dispatched: bool
    assignment: DispatchRecord | None = None


class Scheduler:
    def __init__(self, job_repo: JobRepository, seed_config: SeedConfig) -> None:
        self._job_repo = job_repo
        self._seed = seed_config
        self._job_repo.ensure_slots(
            branches=[branch.name for branch in self._seed.branches if branch.active],
            servers={server.name: server.slots_per_branch for server in self._seed.servers},
        )

    def dispatch_once(self, *, blocked_servers: set[str] | None = None) -> DispatchResult:
        blocked = blocked_servers or set()
        limits = {server.name: server.max_parallel_jobs for server in self._seed.servers}
        for server_name in blocked:
            if server_name in limits:
                limits[server_name] = 0
        assignment = self._job_repo.dispatch_next(server_limits=limits)
        if assignment is None:
            return DispatchResult(dispatched=False, assignment=None)
        return DispatchResult(dispatched=True, assignment=assignment)

    def find_stale_servers(self, *, stale_after_sec: int, now: datetime | None = None) -> set[str]:
        if stale_after_sec <= 0:
            return set()
        stale: set[str] = set()
        current = now or datetime.now(tz=UTC)
        for heartbeat in self._job_repo.list_agent_heartbeats():
            try:
                hb_at = datetime.fromisoformat(heartbeat.last_heartbeat)
            except ValueError:
                stale.add(heartbeat.server_name)
                continue
            lag_sec = (current - hb_at).total_seconds()
            if lag_sec > stale_after_sec:
                stale.add(heartbeat.server_name)
        return stale

    def recover_stale_assignments(self, *, stale_servers: set[str], reason: str) -> int:
        if not stale_servers:
            return 0
        return self._job_repo.requeue_assigned_jobs_for_servers(sorted(stale_servers), reason=reason)


class SchedulerWorker:
    def __init__(
        self,
        scheduler: Scheduler,
        *,
        poll_interval_sec: float = 1.0,
        max_dispatch_per_tick: int = 4,
        stale_agent_timeout_sec: int = 0,
    ) -> None:
        if poll_interval_sec <= 0:
            raise ValueError("poll_interval_sec must be > 0")
        if max_dispatch_per_tick <= 0:
            raise ValueError("max_dispatch_per_tick must be > 0")
        if stale_agent_timeout_sec < 0:
            raise ValueError("stale_agent_timeout_sec must be >= 0")
        self._scheduler = scheduler
        self._poll_interval_sec = poll_interval_sec
        self._max_dispatch_per_tick = max_dispatch_per_tick
        self._stale_agent_timeout_sec = stale_agent_timeout_sec
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._stats: dict[str, object] = {
            "running": False,
            "ticks": 0,
            "dispatched_total": 0,
            "last_tick_dispatched": 0,
            "recovered_total": 0,
            "last_tick_recovered": 0,
            "last_tick_stale_servers": [],
            "last_tick_at": None,
            "last_started_at": None,
            "last_stopped_at": None,
            "last_error": None,
        }

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="scheduler-worker", daemon=True)
            self._stats["running"] = True
            self._stats["last_started_at"] = datetime.now(tz=UTC).isoformat()
            self._thread.start()
            return True

    def stop(self, join_timeout_sec: float = 5.0) -> bool:
        with self._lock:
            thread = self._thread
            if thread is None:
                self._stats["running"] = False
                return False
            self._stop_event.set()
        thread.join(timeout=join_timeout_sec)
        with self._lock:
            self._stats["running"] = False
            self._stats["last_stopped_at"] = datetime.now(tz=UTC).isoformat()
            self._thread = None
        return True

    def status(self) -> dict[str, object]:
        with self._lock:
            snapshot = dict(self._stats)
            thread_alive = self._thread.is_alive() if self._thread is not None else False
            snapshot["running"] = bool(snapshot["running"]) and thread_alive
            snapshot["poll_interval_sec"] = self._poll_interval_sec
            snapshot["max_dispatch_per_tick"] = self._max_dispatch_per_tick
            snapshot["stale_agent_timeout_sec"] = self._stale_agent_timeout_sec
            return snapshot

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._stats["last_error"] = str(exc)
            self._stop_event.wait(self._poll_interval_sec)

    def _tick(self) -> None:
        stale_servers = self._scheduler.find_stale_servers(stale_after_sec=self._stale_agent_timeout_sec)
        recovered_this_tick = self._scheduler.recover_stale_assignments(
            stale_servers=stale_servers,
            reason=f"stale_agent_timeout>{self._stale_agent_timeout_sec}s",
        )

        dispatched_this_tick = 0
        for _ in range(self._max_dispatch_per_tick):
            result = self._scheduler.dispatch_once(blocked_servers=stale_servers)
            if not result.dispatched:
                break
            dispatched_this_tick += 1

        with self._lock:
            self._stats["ticks"] = int(self._stats["ticks"]) + 1
            self._stats["dispatched_total"] = int(self._stats["dispatched_total"]) + dispatched_this_tick
            self._stats["last_tick_dispatched"] = dispatched_this_tick
            self._stats["recovered_total"] = int(self._stats["recovered_total"]) + recovered_this_tick
            self._stats["last_tick_recovered"] = recovered_this_tick
            self._stats["last_tick_stale_servers"] = sorted(stale_servers)
            self._stats["last_tick_at"] = datetime.now(tz=UTC).isoformat()
