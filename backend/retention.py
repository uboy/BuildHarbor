from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.storage import JobRepository


@dataclass(frozen=True, slots=True)
class RetentionSweepResult:
    log_chunks_deleted: int
    artifacts_deleted: int
    artifact_files_deleted: int
    artifact_files_missing: int
    logs_cutoff: str | None
    artifacts_cutoff: str | None


class RetentionService:
    def __init__(
        self,
        *,
        job_repo: JobRepository,
        artifacts_dir: Path,
        logs_ttl_sec: int = 0,
        artifacts_ttl_sec: int = 0,
        artifact_batch_size: int = 1000,
    ) -> None:
        if logs_ttl_sec < 0:
            raise ValueError("logs_ttl_sec must be >= 0")
        if artifacts_ttl_sec < 0:
            raise ValueError("artifacts_ttl_sec must be >= 0")
        if artifact_batch_size <= 0:
            raise ValueError("artifact_batch_size must be > 0")
        self._job_repo = job_repo
        self._artifacts_dir = artifacts_dir
        self._logs_ttl_sec = logs_ttl_sec
        self._artifacts_ttl_sec = artifacts_ttl_sec
        self._artifact_batch_size = artifact_batch_size

    def sweep_once(self, *, now: datetime | None = None) -> RetentionSweepResult:
        now_dt = now or datetime.now(tz=UTC)

        logs_deleted = 0
        logs_cutoff_iso: str | None = None
        if self._logs_ttl_sec > 0:
            logs_cutoff_iso = (now_dt - timedelta(seconds=self._logs_ttl_sec)).isoformat()
            logs_deleted = self._job_repo.prune_job_logs_older_than(created_before=logs_cutoff_iso)

        artifacts_deleted = 0
        artifact_files_deleted = 0
        artifact_files_missing = 0
        artifacts_cutoff_iso: str | None = None
        if self._artifacts_ttl_sec > 0:
            artifacts_cutoff_iso = (now_dt - timedelta(seconds=self._artifacts_ttl_sec)).isoformat()
            while True:
                batch = self._job_repo.list_artifacts_for_retention(
                    created_before=artifacts_cutoff_iso,
                    limit=self._artifact_batch_size,
                )
                if not batch:
                    break

                artifact_ids: list[str] = []
                for artifact in batch:
                    artifact_ids.append(artifact.id)
                    if not artifact.exists_flag or not artifact.storage_path:
                        continue
                    file_path = self._artifacts_dir / artifact.storage_path
                    if file_path.exists():
                        file_path.unlink()
                        artifact_files_deleted += 1
                    else:
                        artifact_files_missing += 1

                deleted = self._job_repo.delete_artifacts_by_ids(artifact_ids)
                artifacts_deleted += deleted
                if deleted <= 0:
                    break

        return RetentionSweepResult(
            log_chunks_deleted=logs_deleted,
            artifacts_deleted=artifacts_deleted,
            artifact_files_deleted=artifact_files_deleted,
            artifact_files_missing=artifact_files_missing,
            logs_cutoff=logs_cutoff_iso,
            artifacts_cutoff=artifacts_cutoff_iso,
        )


class RetentionWorker:
    def __init__(
        self,
        retention: RetentionService,
        *,
        poll_interval_sec: float = 300.0,
    ) -> None:
        if poll_interval_sec <= 0:
            raise ValueError("poll_interval_sec must be > 0")
        self._retention = retention
        self._poll_interval_sec = poll_interval_sec
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._stats: dict[str, object] = {
            "running": False,
            "ticks": 0,
            "log_chunks_deleted_total": 0,
            "artifacts_deleted_total": 0,
            "artifact_files_deleted_total": 0,
            "artifact_files_missing_total": 0,
            "last_tick": None,
            "last_started_at": None,
            "last_stopped_at": None,
            "last_error": None,
            "last_result": None,
        }

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="retention-worker", daemon=True)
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
            self._thread = None
            self._stats["running"] = False
            self._stats["last_stopped_at"] = datetime.now(tz=UTC).isoformat()
        return True

    def status(self) -> dict[str, object]:
        with self._lock:
            snapshot = dict(self._stats)
            thread_alive = self._thread.is_alive() if self._thread is not None else False
            snapshot["running"] = bool(snapshot["running"]) and thread_alive
            snapshot["poll_interval_sec"] = self._poll_interval_sec
            return snapshot

    def sweep_once(self) -> RetentionSweepResult:
        result = self._retention.sweep_once()
        with self._lock:
            self._apply_result(result)
        return result

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                result = self._retention.sweep_once()
                with self._lock:
                    self._apply_result(result)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._stats["last_error"] = str(exc)
            self._stop_event.wait(self._poll_interval_sec)

    def _apply_result(self, result: RetentionSweepResult) -> None:
        self._stats["ticks"] = int(self._stats["ticks"]) + 1
        self._stats["log_chunks_deleted_total"] = int(self._stats["log_chunks_deleted_total"]) + result.log_chunks_deleted
        self._stats["artifacts_deleted_total"] = int(self._stats["artifacts_deleted_total"]) + result.artifacts_deleted
        self._stats["artifact_files_deleted_total"] = int(self._stats["artifact_files_deleted_total"]) + result.artifact_files_deleted
        self._stats["artifact_files_missing_total"] = int(self._stats["artifact_files_missing_total"]) + result.artifact_files_missing
        self._stats["last_tick"] = datetime.now(tz=UTC).isoformat()
        self._stats["last_result"] = {
            "log_chunks_deleted": result.log_chunks_deleted,
            "artifacts_deleted": result.artifacts_deleted,
            "artifact_files_deleted": result.artifact_files_deleted,
            "artifact_files_missing": result.artifact_files_missing,
            "logs_cutoff": result.logs_cutoff,
            "artifacts_cutoff": result.artifacts_cutoff,
        }
