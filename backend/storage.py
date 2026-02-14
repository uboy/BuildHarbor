from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4


def _first_row_value(row: Any, *, preferred_key: str | None = None) -> int:
    if row is None:
        return 0
    if isinstance(row, dict):
        if preferred_key and preferred_key in row:
            return int(row[preferred_key])
        return int(next(iter(row.values())))
    return int(row[0])


@dataclass(frozen=True, slots=True)
class JobCreateInput:
    pr_url: str
    requested_server: str
    provider: str
    project_path: str
    mr_iid: str
    target_branch: str
    parent_job_id: str | None = None


@dataclass(frozen=True, slots=True)
class JobRecord:
    id: str
    parent_job_id: str | None
    pr_url: str
    requested_server: str
    provider: str
    project_path: str
    mr_iid: str
    target_branch: str
    status: str
    assigned_server: str | None
    assigned_slot_id: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class SlotRecord:
    id: str
    server_name: str
    branch: str
    slot_no: int
    state: str
    current_job_id: str | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class DispatchRecord:
    job_id: str
    branch: str
    server_name: str
    slot_id: str
    slot_no: int


@dataclass(frozen=True, slots=True)
class StepRecord:
    job_id: str
    seq: int
    name: str
    status: str
    started_at: str | None
    finished_at: str | None
    exit_code: int | None
    duration_ms: int | None


@dataclass(frozen=True, slots=True)
class AgentAssignment:
    job: JobRecord
    branch: str
    server_name: str
    slot_id: str
    slot_no: int
    steps: list[StepRecord]


@dataclass(frozen=True, slots=True)
class LogChunkRecord:
    job_id: str
    chunk_seq: int
    step_seq: int | None
    stream: str
    text: str
    created_at: str


@dataclass(frozen=True, slots=True)
class EventRecord:
    id: int
    job_id: str
    step_seq: int | None
    event_type: str
    payload_json: str
    created_at: str


@dataclass(frozen=True, slots=True)
class AgentHeartbeatRecord:
    server_name: str
    agent_version: str
    payload_json: str
    last_heartbeat: str


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    id: str
    job_id: str
    artifact_type: str
    file_name: str
    content_type: str | None
    storage_path: str | None
    size_bytes: int | None
    sha256: str | None
    exists_flag: bool
    created_at: str


class JobRepository(Protocol):
    def create_job(self, payload: JobCreateInput) -> JobRecord:
        pass

    def get_job(self, job_id: str) -> JobRecord | None:
        pass

    def list_jobs(
        self,
        *,
        branch: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[JobRecord]:
        pass

    def retry_job(self, job_id: str, requested_server: str | None = None) -> JobRecord | None:
        pass

    def ensure_slots(self, branches: list[str], servers: dict[str, int]) -> None:
        pass

    def list_slots(self, *, branch: str | None = None, server_name: str | None = None) -> list[SlotRecord]:
        pass

    def dispatch_next(self, server_limits: dict[str, int]) -> DispatchRecord | None:
        pass

    def requeue_assigned_jobs_for_servers(self, server_names: list[str], reason: str) -> int:
        pass

    def list_job_steps(self, job_id: str) -> list[StepRecord]:
        pass

    def claim_assigned_job(self, server_name: str, step_names: list[str]) -> AgentAssignment | None:
        pass

    def update_step_status(
        self,
        *,
        job_id: str,
        step_seq: int,
        status: str,
        exit_code: int | None = None,
        duration_ms: int | None = None,
    ) -> bool:
        pass

    def append_log_chunk(
        self,
        *,
        job_id: str,
        chunk_seq: int,
        step_seq: int | None,
        stream: str,
        text: str,
    ) -> bool:
        pass

    def append_event(
        self,
        *,
        job_id: str,
        event_type: str,
        payload: dict[str, object],
        step_seq: int | None = None,
    ) -> None:
        pass

    def finish_job(self, *, job_id: str, final_status: str, failure_reason: str | None = None) -> JobRecord | None:
        pass

    def request_cancel(self, job_id: str) -> JobRecord | None:
        pass

    def is_cancel_requested(self, job_id: str) -> bool:
        pass

    def record_agent_heartbeat(
        self,
        *,
        server_name: str,
        agent_version: str,
        payload: dict[str, object] | None = None,
    ) -> None:
        pass

    def list_log_chunks(self, *, job_id: str, from_seq: int = 0, limit: int = 1000) -> list[LogChunkRecord]:
        pass

    def list_events(self, *, job_id: str, after_id: int = 0, limit: int = 1000) -> list[EventRecord]:
        pass

    def list_agent_heartbeats(self) -> list[AgentHeartbeatRecord]:
        pass

    def prune_job_logs_older_than(self, *, created_before: str) -> int:
        pass

    def register_artifact(
        self,
        *,
        job_id: str,
        artifact_type: str,
        file_name: str,
        content_type: str | None,
        storage_path: str | None,
        size_bytes: int | None,
        sha256: str | None,
        exists_flag: bool,
    ) -> ArtifactRecord:
        pass

    def list_artifacts(self, job_id: str) -> list[ArtifactRecord]:
        pass

    def get_artifact(self, artifact_id: str) -> ArtifactRecord | None:
        pass

    def list_artifacts_for_retention(self, *, created_before: str, limit: int) -> list[ArtifactRecord]:
        pass

    def delete_artifacts_by_ids(self, artifact_ids: list[str]) -> int:
        pass


class SQLiteJobRepository:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    parent_job_id TEXT NULL,
                    pr_url TEXT NOT NULL,
                    requested_server TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    project_path TEXT NOT NULL,
                    mr_iid TEXT NOT NULL,
                    target_branch TEXT NOT NULL,
                    status TEXT NOT NULL,
                    assigned_server TEXT NULL,
                    assigned_slot_id TEXT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_target_branch ON jobs (target_branch);
                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);
                CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC);

                CREATE TABLE IF NOT EXISTS slots (
                    id TEXT PRIMARY KEY,
                    server_name TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    slot_no INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    current_job_id TEXT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (server_name, branch, slot_no)
                );

                CREATE INDEX IF NOT EXISTS idx_slots_branch_state ON slots (branch, state);
                CREATE INDEX IF NOT EXISTS idx_slots_server_state ON slots (server_name, state);

                CREATE TABLE IF NOT EXISTS job_steps (
                    job_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NULL,
                    finished_at TEXT NULL,
                    exit_code INTEGER NULL,
                    duration_ms INTEGER NULL,
                    PRIMARY KEY (job_id, seq)
                );

                CREATE TABLE IF NOT EXISTS job_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    step_seq INTEGER NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS job_logs (
                    job_id TEXT NOT NULL,
                    chunk_seq INTEGER NOT NULL,
                    step_seq INTEGER NULL,
                    stream TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, chunk_seq)
                );

                CREATE TABLE IF NOT EXISTS agent_heartbeats (
                    server_name TEXT PRIMARY KEY,
                    agent_version TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    last_heartbeat TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS job_artifacts (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    content_type TEXT NULL,
                    storage_path TEXT NULL,
                    size_bytes INTEGER NULL,
                    sha256 TEXT NULL,
                    exists_flag INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_job_artifacts_job_id ON job_artifacts (job_id, created_at DESC);
                """
            )
            self._ensure_column(conn, "jobs", "assigned_server", "TEXT")
            self._ensure_column(conn, "jobs", "assigned_slot_id", "TEXT")

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, column_ddl: str) -> None:
        row = conn.execute(f"PRAGMA table_info({table})").fetchall()
        existing = {str(item[1]) for item in row}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_ddl}")

    def create_job(self, payload: JobCreateInput) -> JobRecord:
        record = JobRecord(
            id=str(uuid4()),
            parent_job_id=payload.parent_job_id,
            pr_url=payload.pr_url,
            requested_server=payload.requested_server,
            provider=payload.provider,
            project_path=payload.project_path,
            mr_iid=payload.mr_iid,
            target_branch=payload.target_branch,
            status="QUEUED",
            assigned_server=None,
            assigned_slot_id=None,
            created_at=datetime.now(tz=UTC).isoformat(),
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, parent_job_id, pr_url, requested_server, provider, project_path, mr_iid, target_branch, status, created_at
                    , assigned_server, assigned_slot_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.parent_job_id,
                    record.pr_url,
                    record.requested_server,
                    record.provider,
                    record.project_path,
                    record.mr_iid,
                    record.target_branch,
                    record.status,
                    record.created_at,
                    None,
                    None,
                ),
            )
        return record

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return self._row_to_job(row)

    def list_jobs(
        self,
        *,
        branch: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[JobRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if branch:
            clauses.append("target_branch = ?")
            params.append(branch)
        if status:
            clauses.append("status = ?")
            params.append(status)

        where = ""
        if clauses:
            where = "WHERE " + " AND ".join(clauses)

        params.extend([limit, offset])
        query = f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ? OFFSET ?"
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_job(row) for row in rows]

    def retry_job(self, job_id: str, requested_server: str | None = None) -> JobRecord | None:
        parent = self.get_job(job_id)
        if parent is None:
            return None
        return self.create_job(
            JobCreateInput(
                pr_url=parent.pr_url,
                requested_server=requested_server or parent.requested_server,
                provider=parent.provider,
                project_path=parent.project_path,
                mr_iid=parent.mr_iid,
                target_branch=parent.target_branch,
                parent_job_id=parent.id,
            )
        )

    def ensure_slots(self, branches: list[str], servers: dict[str, int]) -> None:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            for branch in branches:
                for server_name, slots_per_branch in servers.items():
                    for slot_no in range(1, slots_per_branch + 1):
                        conn.execute(
                            """
                            INSERT INTO slots (id, server_name, branch, slot_no, state, current_job_id, updated_at)
                            VALUES (?, ?, ?, ?, 'IDLE', NULL, ?)
                            ON CONFLICT(server_name, branch, slot_no) DO NOTHING
                            """,
                            (str(uuid4()), server_name, branch, slot_no, now),
                        )

    def list_slots(self, *, branch: str | None = None, server_name: str | None = None) -> list[SlotRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if branch:
            clauses.append("branch = ?")
            params.append(branch)
        if server_name:
            clauses.append("server_name = ?")
            params.append(server_name)
        where = ""
        if clauses:
            where = "WHERE " + " AND ".join(clauses)
        query = f"SELECT * FROM slots {where} ORDER BY branch, server_name, slot_no"
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_slot(row) for row in rows]

    def dispatch_next(self, server_limits: dict[str, int]) -> DispatchRecord | None:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            queued = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'QUEUED'
                ORDER BY created_at ASC
                """
            ).fetchall()
            for row in queued:
                job = self._row_to_job(row)
                slot = self._find_candidate_slot(conn, job=job, server_limits=server_limits)
                if slot is None:
                    continue
                updated_job = conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'ASSIGNED', assigned_server = ?, assigned_slot_id = ?
                    WHERE id = ? AND status = 'QUEUED'
                    """,
                    (slot.server_name, slot.id, job.id),
                )
                if updated_job.rowcount != 1:
                    continue

                updated_slot = conn.execute(
                    """
                    UPDATE slots
                    SET state = 'RESERVED', current_job_id = ?, updated_at = ?
                    WHERE id = ? AND state = 'IDLE'
                    """,
                    (job.id, now, slot.id),
                )
                if updated_slot.rowcount != 1:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'QUEUED', assigned_server = NULL, assigned_slot_id = NULL
                        WHERE id = ?
                        """,
                        (job.id,),
                    )
                    continue
                return DispatchRecord(
                    job_id=job.id,
                    branch=job.target_branch,
                    server_name=slot.server_name,
                    slot_id=slot.id,
                    slot_no=slot.slot_no,
                )
        return None

    def requeue_assigned_jobs_for_servers(self, server_names: list[str], reason: str) -> int:
        if not server_names:
            return 0
        now = datetime.now(tz=UTC).isoformat()
        placeholders = ", ".join("?" for _ in server_names)
        query = f"""
            SELECT * FROM jobs
            WHERE status = 'ASSIGNED'
              AND assigned_server IN ({placeholders})
            ORDER BY created_at ASC
        """
        recovered = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(query, tuple(server_names)).fetchall()
            for row in rows:
                job = self._row_to_job(row)
                updated_job = conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'QUEUED', assigned_server = NULL, assigned_slot_id = NULL
                    WHERE id = ? AND status = 'ASSIGNED'
                    """,
                    (job.id,),
                )
                if updated_job.rowcount != 1:
                    continue
                if job.assigned_slot_id:
                    conn.execute(
                        """
                        UPDATE slots
                        SET state = 'IDLE', current_job_id = NULL, updated_at = ?
                        WHERE id = ?
                        """,
                        (now, job.assigned_slot_id),
                    )
                self._append_event_conn(
                    conn,
                    job_id=job.id,
                    event_type="job.requeued.stale_agent",
                    payload={"server_name": job.assigned_server, "reason": reason},
                    step_seq=None,
                )
                recovered += 1
        return recovered

    def list_job_steps(self, job_id: str) -> list[StepRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM job_steps WHERE job_id = ? ORDER BY seq ASC",
                (job_id,),
            ).fetchall()
        return [self._row_to_step(row) for row in rows]

    def claim_assigned_job(self, server_name: str, step_names: list[str]) -> AgentAssignment | None:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'ASSIGNED' AND assigned_server = ?
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (server_name,),
            ).fetchone()
            if row is None:
                return None

            job = self._row_to_job(row)
            if not job.assigned_slot_id:
                return None

            updated_job = conn.execute(
                """
                UPDATE jobs
                SET status = 'RUNNING'
                WHERE id = ? AND status = 'ASSIGNED'
                """,
                (job.id,),
            )
            if updated_job.rowcount != 1:
                return None

            conn.execute(
                """
                UPDATE slots
                SET state = 'RUNNING', updated_at = ?
                WHERE id = ? AND state IN ('RESERVED', 'RUNNING')
                """,
                (now, job.assigned_slot_id),
            )

            self._ensure_job_steps(conn, job_id=job.id, step_names=step_names)
            slot_row = conn.execute("SELECT * FROM slots WHERE id = ?", (job.assigned_slot_id,)).fetchone()
            if slot_row is None:
                return None
            slot = self._row_to_slot(slot_row)
            self._append_event_conn(
                conn,
                job_id=job.id,
                event_type="job.claimed",
                payload={"server_name": slot.server_name, "slot_id": slot.id, "slot_no": slot.slot_no},
                step_seq=None,
            )
            fresh_job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job.id,)).fetchone()
            steps = conn.execute(
                "SELECT * FROM job_steps WHERE job_id = ? ORDER BY seq ASC",
                (job.id,),
            ).fetchall()
        return AgentAssignment(
            job=self._row_to_job(fresh_job),
            branch=slot.branch,
            server_name=slot.server_name,
            slot_id=slot.id,
            slot_no=slot.slot_no,
            steps=[self._row_to_step(item) for item in steps],
        )

    def update_step_status(
        self,
        *,
        job_id: str,
        step_seq: int,
        status: str,
        exit_code: int | None = None,
        duration_ms: int | None = None,
    ) -> bool:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM job_steps WHERE job_id = ? AND seq = ?",
                (job_id, step_seq),
            ).fetchone()
            if row is None:
                return False

            started_at = row["started_at"]
            finished_at = row["finished_at"]
            if status == "RUNNING" and started_at is None:
                started_at = now
            if status in {"SUCCESS", "FAILED", "CANCELED", "TIMED_OUT"}:
                if started_at is None:
                    started_at = now
                finished_at = now

            updated = conn.execute(
                """
                UPDATE job_steps
                SET status = ?, started_at = ?, finished_at = ?, exit_code = ?, duration_ms = ?
                WHERE job_id = ? AND seq = ?
                """,
                (status, started_at, finished_at, exit_code, duration_ms, job_id, step_seq),
            )
            if updated.rowcount != 1:
                return False

            self._append_event_conn(
                conn,
                job_id=job_id,
                event_type="step.status",
                payload={
                    "step_seq": step_seq,
                    "status": status,
                    "exit_code": exit_code,
                    "duration_ms": duration_ms,
                },
                step_seq=step_seq,
            )
            return True

    def append_log_chunk(
        self,
        *,
        job_id: str,
        chunk_seq: int,
        step_seq: int | None,
        stream: str,
        text: str,
    ) -> bool:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            inserted = conn.execute(
                """
                INSERT OR IGNORE INTO job_logs (job_id, chunk_seq, step_seq, stream, text, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (job_id, chunk_seq, step_seq, stream, text, now),
            )
            return inserted.rowcount == 1

    def append_event(
        self,
        *,
        job_id: str,
        event_type: str,
        payload: dict[str, object],
        step_seq: int | None = None,
    ) -> None:
        with self._connect() as conn:
            self._append_event_conn(
                conn,
                job_id=job_id,
                event_type=event_type,
                payload=payload,
                step_seq=step_seq,
            )

    def finish_job(self, *, job_id: str, final_status: str, failure_reason: str | None = None) -> JobRecord | None:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            job = self._row_to_job(row)

            conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (final_status, job.id))
            if job.assigned_slot_id:
                conn.execute(
                    """
                    UPDATE slots
                    SET state = 'IDLE', current_job_id = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, job.assigned_slot_id),
                )
            self._append_event_conn(
                conn,
                job_id=job.id,
                event_type="job.finished",
                payload={"status": final_status, "failure_reason": failure_reason},
                step_seq=None,
            )
            done = conn.execute("SELECT * FROM jobs WHERE id = ?", (job.id,)).fetchone()
        return self._row_to_job(done)

    def request_cancel(self, job_id: str) -> JobRecord | None:
        now = datetime.now(tz=UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            job = self._row_to_job(row)
            if job.status in {"SUCCESS", "FAILED", "CANCELED"}:
                return job

            if job.status == "QUEUED":
                new_status = "CANCELED"
            else:
                new_status = "CANCELING"
            conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (new_status, job.id))

            if job.status == "ASSIGNED" and job.assigned_slot_id:
                conn.execute(
                    """
                    UPDATE slots
                    SET state = 'IDLE', current_job_id = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, job.assigned_slot_id),
                )
            self._append_event_conn(
                conn,
                job_id=job.id,
                event_type="job.cancel_requested",
                payload={"previous_status": job.status, "new_status": new_status},
                step_seq=None,
            )
            updated = conn.execute("SELECT * FROM jobs WHERE id = ?", (job.id,)).fetchone()
        return self._row_to_job(updated)

    def is_cancel_requested(self, job_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return False
        return str(row["status"]) == "CANCELING"

    def record_agent_heartbeat(
        self,
        *,
        server_name: str,
        agent_version: str,
        payload: dict[str, object] | None = None,
    ) -> None:
        now = datetime.now(tz=UTC).isoformat()
        payload_json = json.dumps(payload or {}, sort_keys=True)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_heartbeats (server_name, agent_version, payload_json, last_heartbeat)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(server_name) DO UPDATE SET
                    agent_version = excluded.agent_version,
                    payload_json = excluded.payload_json,
                    last_heartbeat = excluded.last_heartbeat
                """,
                (server_name, agent_version, payload_json, now),
            )

    def list_log_chunks(self, *, job_id: str, from_seq: int = 0, limit: int = 1000) -> list[LogChunkRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM job_logs
                WHERE job_id = ? AND chunk_seq >= ?
                ORDER BY chunk_seq ASC
                LIMIT ?
                """,
                (job_id, from_seq, limit),
            ).fetchall()
        return [self._row_to_log_chunk(row) for row in rows]

    def list_events(self, *, job_id: str, after_id: int = 0, limit: int = 1000) -> list[EventRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM job_events
                WHERE job_id = ? AND id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (job_id, after_id, limit),
            ).fetchall()
        return [self._row_to_event(row) for row in rows]

    def list_agent_heartbeats(self) -> list[AgentHeartbeatRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM agent_heartbeats
                ORDER BY server_name ASC
                """
            ).fetchall()
        return [self._row_to_agent_heartbeat(row) for row in rows]

    def prune_job_logs_older_than(self, *, created_before: str) -> int:
        with self._connect() as conn:
            deleted = conn.execute(
                """
                DELETE FROM job_logs
                WHERE created_at < ?
                """,
                (created_before,),
            )
            return int(deleted.rowcount)

    def register_artifact(
        self,
        *,
        job_id: str,
        artifact_type: str,
        file_name: str,
        content_type: str | None,
        storage_path: str | None,
        size_bytes: int | None,
        sha256: str | None,
        exists_flag: bool,
    ) -> ArtifactRecord:
        record = ArtifactRecord(
            id=str(uuid4()),
            job_id=job_id,
            artifact_type=artifact_type,
            file_name=file_name,
            content_type=content_type,
            storage_path=storage_path,
            size_bytes=size_bytes,
            sha256=sha256,
            exists_flag=exists_flag,
            created_at=datetime.now(tz=UTC).isoformat(),
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO job_artifacts (
                    id, job_id, artifact_type, file_name, content_type, storage_path,
                    size_bytes, sha256, exists_flag, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.job_id,
                    record.artifact_type,
                    record.file_name,
                    record.content_type,
                    record.storage_path,
                    record.size_bytes,
                    record.sha256,
                    1 if record.exists_flag else 0,
                    record.created_at,
                ),
            )
        return record

    def list_artifacts(self, job_id: str) -> list[ArtifactRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM job_artifacts
                WHERE job_id = ?
                ORDER BY created_at DESC
                """,
                (job_id,),
            ).fetchall()
        return [self._row_to_artifact(row) for row in rows]

    def get_artifact(self, artifact_id: str) -> ArtifactRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM job_artifacts WHERE id = ?",
                (artifact_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_artifact(row)

    def list_artifacts_for_retention(self, *, created_before: str, limit: int) -> list[ArtifactRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM job_artifacts
                WHERE created_at < ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (created_before, limit),
            ).fetchall()
        return [self._row_to_artifact(row) for row in rows]

    def delete_artifacts_by_ids(self, artifact_ids: list[str]) -> int:
        if not artifact_ids:
            return 0
        placeholders = ", ".join("?" for _ in artifact_ids)
        query = f"DELETE FROM job_artifacts WHERE id IN ({placeholders})"
        with self._connect() as conn:
            deleted = conn.execute(query, tuple(artifact_ids))
            return int(deleted.rowcount)

    def _find_candidate_slot(
        self,
        conn: sqlite3.Connection,
        *,
        job: JobRecord,
        server_limits: dict[str, int],
    ) -> SlotRecord | None:
        query = """
            SELECT * FROM slots
            WHERE branch = ? AND state = 'IDLE'
        """
        params: list[object] = [job.target_branch]
        if job.requested_server != "AUTO":
            query += " AND server_name = ?"
            params.append(job.requested_server)
        query += " ORDER BY server_name ASC, slot_no ASC"
        candidates = conn.execute(query, tuple(params)).fetchall()

        for row in candidates:
            slot = self._row_to_slot(row)
            active_count_row = conn.execute(
                """
                SELECT COUNT(1) AS active_count
                FROM slots
                WHERE server_name = ? AND state IN ('RESERVED', 'RUNNING')
                """,
                (slot.server_name,),
            ).fetchone()
            active_count = _first_row_value(active_count_row, preferred_key="active_count")
            server_limit = server_limits.get(slot.server_name, 1)
            if active_count >= server_limit:
                continue
            return slot
        return None

    @staticmethod
    def _ensure_job_steps(conn: sqlite3.Connection, *, job_id: str, step_names: list[str]) -> None:
        for seq, step_name in enumerate(step_names, start=1):
            conn.execute(
                """
                INSERT OR IGNORE INTO job_steps (
                    job_id, seq, name, status, started_at, finished_at, exit_code, duration_ms
                ) VALUES (?, ?, ?, 'PENDING', NULL, NULL, NULL, NULL)
                """,
                (job_id, seq, step_name),
            )

    @staticmethod
    def _append_event_conn(
        conn: sqlite3.Connection,
        *,
        job_id: str,
        event_type: str,
        payload: dict[str, object],
        step_seq: int | None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO job_events (job_id, step_seq, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                job_id,
                step_seq,
                event_type,
                json.dumps(payload, sort_keys=True),
                datetime.now(tz=UTC).isoformat(),
            ),
        )

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> JobRecord:
        return JobRecord(
            id=str(row["id"]),
            parent_job_id=str(row["parent_job_id"]) if row["parent_job_id"] else None,
            pr_url=str(row["pr_url"]),
            requested_server=str(row["requested_server"]),
            provider=str(row["provider"]),
            project_path=str(row["project_path"]),
            mr_iid=str(row["mr_iid"]),
            target_branch=str(row["target_branch"]),
            status=str(row["status"]),
            assigned_server=str(row["assigned_server"]) if row["assigned_server"] else None,
            assigned_slot_id=str(row["assigned_slot_id"]) if row["assigned_slot_id"] else None,
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_slot(row: sqlite3.Row) -> SlotRecord:
        return SlotRecord(
            id=str(row["id"]),
            server_name=str(row["server_name"]),
            branch=str(row["branch"]),
            slot_no=int(row["slot_no"]),
            state=str(row["state"]),
            current_job_id=str(row["current_job_id"]) if row["current_job_id"] else None,
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_step(row: sqlite3.Row) -> StepRecord:
        return StepRecord(
            job_id=str(row["job_id"]),
            seq=int(row["seq"]),
            name=str(row["name"]),
            status=str(row["status"]),
            started_at=str(row["started_at"]) if row["started_at"] else None,
            finished_at=str(row["finished_at"]) if row["finished_at"] else None,
            exit_code=int(row["exit_code"]) if row["exit_code"] is not None else None,
            duration_ms=int(row["duration_ms"]) if row["duration_ms"] is not None else None,
        )

    @staticmethod
    def _row_to_log_chunk(row: sqlite3.Row) -> LogChunkRecord:
        return LogChunkRecord(
            job_id=str(row["job_id"]),
            chunk_seq=int(row["chunk_seq"]),
            step_seq=int(row["step_seq"]) if row["step_seq"] is not None else None,
            stream=str(row["stream"]),
            text=str(row["text"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> EventRecord:
        return EventRecord(
            id=int(row["id"]),
            job_id=str(row["job_id"]),
            step_seq=int(row["step_seq"]) if row["step_seq"] is not None else None,
            event_type=str(row["event_type"]),
            payload_json=str(row["payload_json"]),
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_agent_heartbeat(row: sqlite3.Row) -> AgentHeartbeatRecord:
        return AgentHeartbeatRecord(
            server_name=str(row["server_name"]),
            agent_version=str(row["agent_version"]),
            payload_json=str(row["payload_json"]),
            last_heartbeat=str(row["last_heartbeat"]),
        )

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> ArtifactRecord:
        return ArtifactRecord(
            id=str(row["id"]),
            job_id=str(row["job_id"]),
            artifact_type=str(row["artifact_type"]),
            file_name=str(row["file_name"]),
            content_type=str(row["content_type"]) if row["content_type"] else None,
            storage_path=str(row["storage_path"]) if row["storage_path"] else None,
            size_bytes=int(row["size_bytes"]) if row["size_bytes"] is not None else None,
            sha256=str(row["sha256"]) if row["sha256"] else None,
            exists_flag=bool(row["exists_flag"]),
            created_at=str(row["created_at"]),
        )


def _qmark_to_format(sql: str) -> str:
    return re.sub(r"\?", "%s", sql)


class _PostgresCursorCompat:
    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    def fetchone(self) -> Any:
        return self._cursor.fetchone()

    def fetchall(self) -> list[Any]:
        return list(self._cursor.fetchall())


class _PostgresConnectionCompat:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def __enter__(self) -> _PostgresConnectionCompat:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> _PostgresCursorCompat:
        rewritten_sql = sql
        stripped = rewritten_sql.strip().upper()
        if stripped == "BEGIN IMMEDIATE":
            rewritten_sql = "BEGIN"
        elif rewritten_sql.lstrip().upper().startswith("INSERT OR IGNORE INTO JOB_LOGS"):
            rewritten_sql = """
                INSERT INTO job_logs (job_id, chunk_seq, step_seq, stream, text, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (job_id, chunk_seq) DO NOTHING
            """
        elif rewritten_sql.lstrip().upper().startswith("INSERT OR IGNORE INTO JOB_STEPS"):
            rewritten_sql = """
                INSERT INTO job_steps (
                    job_id, seq, name, status, started_at, finished_at, exit_code, duration_ms
                ) VALUES (?, ?, ?, 'PENDING', NULL, NULL, NULL, NULL)
                ON CONFLICT (job_id, seq) DO NOTHING
            """

        rewritten_sql = _qmark_to_format(rewritten_sql)
        cursor = self._conn.cursor()
        cursor.execute(rewritten_sql, tuple(params))
        return _PostgresCursorCompat(cursor)

    def executescript(self, script: str) -> None:
        statements = [stmt.strip() for stmt in script.split(";") if stmt.strip()]
        for statement in statements:
            self.execute(statement)


class PostgresJobRepository(SQLiteJobRepository):
    REQUIRED_TABLES = (
        "jobs",
        "slots",
        "job_steps",
        "job_events",
        "job_logs",
        "agent_heartbeats",
        "job_artifacts",
    )

    def __init__(self, dsn: str) -> None:
        try:
            import psycopg  # type: ignore
            from psycopg.rows import dict_row  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Postgres repository requires psycopg package. Install with `pip install psycopg[binary]`."
            ) from exc
        self._psycopg = psycopg
        self._dict_row = dict_row
        self._dsn = dsn
        self._assert_schema_ready()

    def _connect(self) -> _PostgresConnectionCompat:
        conn = self._psycopg.connect(self._dsn, row_factory=self._dict_row)
        conn.autocommit = False
        return _PostgresConnectionCompat(conn)

    def _assert_schema_ready(self) -> None:
        placeholders = ", ".join("?" for _ in self.REQUIRED_TABLES)
        query = f"""
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name IN ({placeholders})
        """
        with self._connect() as conn:
            rows = conn.execute(
                query,
                tuple(self.REQUIRED_TABLES),
            ).fetchall()
        existing = {str(row["table_name"]) if isinstance(row, dict) else str(row[0]) for row in rows}
        missing = [table for table in self.REQUIRED_TABLES if table not in existing]
        if missing:
            raise RuntimeError(
                "Postgres schema is not initialized. Missing tables: "
                + ", ".join(missing)
                + ". Run `python -m backend.migrate --database-url <postgres-url>`."
            )
