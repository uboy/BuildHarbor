from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from backend.config import SeedConfig, load_default_seed_config
from backend.pr_resolver import PullRequestMeta, PullRequestResolver
from backend.retention import RetentionService, RetentionWorker
from backend.repository_factory import create_job_repository
from backend.scheduler import Scheduler, SchedulerWorker
from backend.storage import JobCreateInput, JobRepository


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class CreateJobRequest(BaseModel):
    pr_url: str = Field(min_length=1)
    requested_server: str | None = "AUTO"


class RetryJobRequest(BaseModel):
    requested_server: str | None = None


class AgentHeartbeatRequest(BaseModel):
    server_name: str = Field(min_length=1)
    agent_version: str = Field(min_length=1)
    payload: dict[str, object] = Field(default_factory=dict)


class AgentClaimRequest(BaseModel):
    server_name: str = Field(min_length=1)


class AgentStepStatusRequest(BaseModel):
    status: str = Field(min_length=1)
    exit_code: int | None = None
    duration_ms: int | None = Field(default=None, ge=0)


class AgentLogChunkRequest(BaseModel):
    chunk_seq: int = Field(ge=0)
    step_seq: int | None = Field(default=None, ge=1)
    stream: str = Field(min_length=1)
    text: str = Field(min_length=1)


class AgentEventRequest(BaseModel):
    event_type: str = Field(min_length=1)
    payload: dict[str, object] = Field(default_factory=dict)
    step_seq: int | None = Field(default=None, ge=1)


class AgentFinishRequest(BaseModel):
    final_status: str = Field(min_length=1)
    failure_reason: str | None = None


class AgentArtifactUploadRequest(BaseModel):
    artifact_type: str = Field(min_length=1)
    file_name: str = Field(min_length=1)
    content_type: str | None = None
    content_base64: str | None = None
    exists_flag: bool = True


class PullRequestResolverProtocol(Protocol):
    def resolve(self, pr_url: str) -> PullRequestMeta:
        pass


class AuthService:
    def __init__(
        self,
        *,
        login_username: str | None,
        login_password_sha256: str | None,
        issued_token: str | None,
    ) -> None:
        self._login_username = (login_username or "").strip() or None
        login_hash = (login_password_sha256 or "").strip().lower()
        self._login_password_sha256 = login_hash or None
        self._issued_token = issued_token

        if bool(self._login_username) != bool(self._login_password_sha256):
            raise ValueError("login auth config must provide both username and password sha256")
        if self._login_password_sha256 and len(self._login_password_sha256) != 64:
            raise ValueError("login password sha256 must be 64 hex chars")
        if self._login_password_sha256:
            if any(ch not in "0123456789abcdef" for ch in self._login_password_sha256):
                raise ValueError("login password sha256 must be lowercase hex")
        if self._login_username and not self._issued_token:
            raise ValueError("login auth config requires issued token")

    def login(self, username: str, password: str) -> str | None:
        if not self._login_username or not self._login_password_sha256:
            return None
        if username != self._login_username:
            return None
        candidate_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(candidate_hash, self._login_password_sha256):
            return None
        if not self._issued_token:
            return None
        return self._issued_token


def _resolve_optional_str(explicit_value: str | None, env_name: str) -> str | None:
    if explicit_value is not None:
        value = explicit_value.strip()
        return value or None
    raw = os.getenv(env_name)
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def _json_error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


def _has_repo_mapping(seed_config: SeedConfig, provider: str, host: str, project_path: str) -> bool:
    for mapping in seed_config.repo_mappings:
        if not mapping.active:
            continue
        if mapping.provider == provider and mapping.host == host and mapping.project_path == project_path:
            return True
    return False


def _validate_requested_server(requested_server: str) -> str | None:
    if requested_server != "AUTO" and not requested_server.startswith("build-"):
        return "requested_server must be AUTO or build-*"
    return None


def _is_terminal_job_status(status: str) -> bool:
    return status in {"SUCCESS", "FAILED", "CANCELED"}


def _sse_event(event_type: str, payload: dict[str, object]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=True)}\n\n"


def _resolve_token(explicit_token: str | None, env_name: str) -> str | None:
    if explicit_token is not None:
        return explicit_token
    raw = os.getenv(env_name)
    if raw is None:
        return None
    token = raw.strip()
    return token or None


def _auth_guard(request: Request, expected_token: str | None, realm: str) -> JSONResponse | None:
    if not expected_token:
        return None
    auth_header = request.headers.get("authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        return _json_error(401, f"{realm} bearer token required")
    provided = auth_header.removeprefix("Bearer ").strip()
    if provided != expected_token:
        return _json_error(403, f"invalid {realm} bearer token")
    return None


def _parse_iso_ts(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_int_query(
    request: Request,
    *,
    name: str,
    default: int,
    min_value: int,
    max_value: int,
) -> tuple[int | None, JSONResponse | None]:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default, None
    try:
        value = int(raw)
    except ValueError:
        return None, _json_error(422, f"query parameter '{name}' must be integer")
    if value < min_value or value > max_value:
        return None, _json_error(
            422,
            f"query parameter '{name}' must be between {min_value} and {max_value}",
        )
    return value, None


AGENT_STEP_NAMES = [
    "cleanup_out",
    "repo_sync",
    "repo_lfs_pull",
    "prebuilts_download",
    "apply_pr",
    "build_rk3568",
    "build_ohos_sdk",
    "collect_artifacts",
]


def create_app(
    pr_resolver: PullRequestResolverProtocol | None = None,
    seed_config: SeedConfig | None = None,
    job_repo: JobRepository | None = None,
    admin_token: str | None = None,
    agent_token: str | None = None,
    login_username: str | None = None,
    login_password_sha256: str | None = None,
    login_access_token: str | None = None,
    scheduler_auto_start: bool = False,
    scheduler_poll_interval_sec: float = 1.0,
    scheduler_max_dispatch_per_tick: int = 4,
    scheduler_stale_agent_timeout_sec: int = 0,
    retention_auto_start: bool = False,
    retention_poll_interval_sec: float = 300.0,
    retention_logs_ttl_sec: int = 0,
    retention_artifacts_ttl_sec: int = 0,
    retention_artifact_batch_size: int = 1000,
) -> Starlette:
    seed = seed_config or load_default_seed_config()
    frontend_dir = Path("frontend")
    artifacts_dir = Path("data/artifacts")
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    resolved_admin_token = _resolve_token(admin_token, "BUILDHARBOR_ADMIN_TOKEN")
    resolved_agent_token = _resolve_token(agent_token, "BUILDHARBOR_AGENT_TOKEN")
    resolved_login_username = _resolve_optional_str(login_username, "BUILDHARBOR_LOGIN_USERNAME")
    resolved_login_password_sha256 = _resolve_optional_str(login_password_sha256, "BUILDHARBOR_LOGIN_PASSWORD_SHA256")
    resolved_login_access_token = _resolve_token(login_access_token, "BUILDHARBOR_LOGIN_ACCESS_TOKEN")
    if resolved_login_username and resolved_login_password_sha256 and not resolved_login_access_token:
        resolved_login_access_token = resolved_admin_token or secrets.token_urlsafe(32)
    state = {
        "auth": AuthService(
            login_username=resolved_login_username,
            login_password_sha256=resolved_login_password_sha256,
            issued_token=resolved_login_access_token,
        ),
        "jobs": job_repo or create_job_repository(),
        "pr_resolver": pr_resolver or PullRequestResolver(),
        "seed": seed,
        "admin_token": resolved_admin_token,
        "agent_token": resolved_agent_token,
    }
    state["scheduler"] = Scheduler(job_repo=state["jobs"], seed_config=seed)
    state["scheduler_worker"] = SchedulerWorker(
        state["scheduler"],
        poll_interval_sec=scheduler_poll_interval_sec,
        max_dispatch_per_tick=scheduler_max_dispatch_per_tick,
        stale_agent_timeout_sec=scheduler_stale_agent_timeout_sec,
    )
    state["retention_worker"] = RetentionWorker(
        RetentionService(
            job_repo=state["jobs"],
            artifacts_dir=artifacts_dir,
            logs_ttl_sec=retention_logs_ttl_sec,
            artifacts_ttl_sec=retention_artifacts_ttl_sec,
            artifact_batch_size=retention_artifact_batch_size,
        ),
        poll_interval_sec=retention_poll_interval_sec,
    )

    @asynccontextmanager
    async def lifespan(_: Starlette):
        if scheduler_auto_start:
            state["scheduler_worker"].start()
        if retention_auto_start:
            state["retention_worker"].start()
        try:
            yield
        finally:
            state["scheduler_worker"].stop()
            state["retention_worker"].stop()

    async def ui_index(_: Request) -> FileResponse:
        return FileResponse(frontend_dir / "index.html")

    async def ui_app_js(_: Request) -> FileResponse:
        return FileResponse(frontend_dir / "app.js")

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "buildharbor-backend"})

    async def login(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            body = LoginRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))
        token = state["auth"].login(body.username, body.password)
        if token is None:
            return _json_error(401, "invalid credentials")
        return JSONResponse({"access_token": token, "token_type": "bearer"})

    async def create_job(request: Request) -> JSONResponse:
        payload = await request.json()
        try:
            body = CreateJobRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))

        requested_server = body.requested_server or "AUTO"
        requested_server_error = _validate_requested_server(requested_server)
        if requested_server_error:
            return _json_error(422, requested_server_error)

        try:
            pr_meta = state["pr_resolver"].resolve(body.pr_url)
        except ValueError as exc:
            return _json_error(422, str(exc))
        except LookupError as exc:
            return _json_error(404, str(exc))
        except PermissionError as exc:
            return _json_error(502, str(exc))
        except RuntimeError as exc:
            return _json_error(502, str(exc))

        if not _has_repo_mapping(
            state["seed"],
            provider=pr_meta.provider,
            host=pr_meta.host,
            project_path=pr_meta.project_path,
        ):
            return _json_error(422, f"no active repo mapping for {pr_meta.project_path} on {pr_meta.host}")

        supported_branches = {branch.name for branch in state["seed"].branches if branch.active}
        if pr_meta.target_branch not in supported_branches:
            return _json_error(422, f"unsupported target branch: {pr_meta.target_branch}")

        job = state["jobs"].create_job(
            JobCreateInput(
                pr_url=body.pr_url,
                requested_server=requested_server,
                provider=pr_meta.provider,
                project_path=pr_meta.project_path,
                mr_iid=pr_meta.mr_iid,
                target_branch=pr_meta.target_branch,
            )
        )
        return JSONResponse(
            {
                "job_id": job.id,
                "parent_job_id": job.parent_job_id,
                "status": job.status,
                "target_branch": job.target_branch,
                "requested_server": job.requested_server,
                "provider": job.provider,
                "project_path": job.project_path,
                "mr_iid": job.mr_iid,
                "assigned_server": job.assigned_server,
                "assigned_slot_id": job.assigned_slot_id,
                "created_at": job.created_at,
            },
            status_code=201,
        )

    async def list_jobs(request: Request) -> JSONResponse:
        params = request.query_params
        branch = params.get("branch")
        status = params.get("status")
        limit, error = _parse_int_query(request, name="limit", default=100, min_value=1, max_value=5000)
        if error:
            return error
        offset, error = _parse_int_query(request, name="offset", default=0, min_value=0, max_value=1_000_000)
        if error:
            return error
        jobs = state["jobs"].list_jobs(branch=branch, status=status, limit=limit, offset=offset)
        return JSONResponse(
            {
                "items": [
                    {
                        "job_id": job.id,
                        "parent_job_id": job.parent_job_id,
                        "status": job.status,
                        "target_branch": job.target_branch,
                        "requested_server": job.requested_server,
                        "provider": job.provider,
                        "project_path": job.project_path,
                        "mr_iid": job.mr_iid,
                        "assigned_server": job.assigned_server,
                        "assigned_slot_id": job.assigned_slot_id,
                        "created_at": job.created_at,
                    }
                    for job in jobs
                ]
            }
        )

    async def get_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        job = state["jobs"].get_job(job_id)
        if job is None:
            return _json_error(404, "job not found")
        return JSONResponse(
            {
                "job_id": job.id,
                "parent_job_id": job.parent_job_id,
                "pr_url": job.pr_url,
                "status": job.status,
                "target_branch": job.target_branch,
                "requested_server": job.requested_server,
                "provider": job.provider,
                "project_path": job.project_path,
                "mr_iid": job.mr_iid,
                "assigned_server": job.assigned_server,
                "assigned_slot_id": job.assigned_slot_id,
                "steps": [
                    {
                        "seq": step.seq,
                        "name": step.name,
                        "status": step.status,
                        "started_at": step.started_at,
                        "finished_at": step.finished_at,
                        "exit_code": step.exit_code,
                        "duration_ms": step.duration_ms,
                    }
                    for step in state["jobs"].list_job_steps(job.id)
                ],
                "created_at": job.created_at,
            }
        )

    async def list_branches(_: Request) -> JSONResponse:
        return JSONResponse(
            {
                "items": [
                    {
                        "name": branch.name,
                        "active": branch.active,
                    }
                    for branch in state["seed"].branches
                ]
            }
        )

    async def list_servers(_: Request) -> JSONResponse:
        heartbeats = {item.server_name: item for item in state["jobs"].list_agent_heartbeats()}
        now = datetime.now(tz=UTC)
        items: list[dict[str, object]] = []
        for server in state["seed"].servers:
            hb = heartbeats.get(server.name)
            lag_sec: int | None = None
            if hb:
                heartbeat_dt = _parse_iso_ts(hb.last_heartbeat)
                if heartbeat_dt is not None:
                    lag_sec = int(max((now - heartbeat_dt).total_seconds(), 0))
            items.append(
                {
                    "name": server.name,
                    "host": server.host,
                    "max_parallel_jobs": server.max_parallel_jobs,
                    "slots_per_branch": server.slots_per_branch,
                    "last_heartbeat": hb.last_heartbeat if hb else None,
                    "agent_version": hb.agent_version if hb else None,
                    "heartbeat_lag_sec": lag_sec,
                }
            )
        return JSONResponse({"items": items})

    async def admin_slots(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        params = request.query_params
        branch = params.get("branch")
        server_name = params.get("server_name")
        slots = state["jobs"].list_slots(branch=branch, server_name=server_name)
        return JSONResponse(
            {
                "items": [
                    {
                        "slot_id": slot.id,
                        "server_name": slot.server_name,
                        "branch": slot.branch,
                        "slot_no": slot.slot_no,
                        "state": slot.state,
                        "current_job_id": slot.current_job_id,
                        "updated_at": slot.updated_at,
                    }
                    for slot in slots
                ]
            }
        )

    async def admin_agents(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        stale_after_sec, error = _parse_int_query(
            request, name="stale_after_sec", default=60, min_value=1, max_value=86400
        )
        if error:
            return error
        now = datetime.now(tz=UTC)
        items = []
        for hb in state["jobs"].list_agent_heartbeats():
            heartbeat_dt = _parse_iso_ts(hb.last_heartbeat)
            lag_sec: int | None = None
            stale = True
            if heartbeat_dt is not None:
                lag_sec = int(max((now - heartbeat_dt).total_seconds(), 0))
                stale = lag_sec > stale_after_sec
            items.append(
                {
                    "server_name": hb.server_name,
                    "agent_version": hb.agent_version,
                    "payload_json": hb.payload_json,
                    "last_heartbeat": hb.last_heartbeat,
                    "heartbeat_lag_sec": lag_sec,
                    "stale": stale,
                }
            )
        return JSONResponse({"items": items})

    async def admin_metrics(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        stale_after_sec, error = _parse_int_query(
            request, name="stale_after_sec", default=60, min_value=1, max_value=86400
        )
        if error:
            return error
        jobs = state["jobs"].list_jobs(limit=100000, offset=0)
        slots = state["jobs"].list_slots()
        heartbeats = state["jobs"].list_agent_heartbeats()
        now = datetime.now(tz=UTC)

        jobs_by_status: dict[str, int] = {}
        queue_depth_by_branch: dict[str, int] = {}
        jobs_by_branch_status: dict[str, dict[str, int]] = {}
        for job in jobs:
            jobs_by_status[job.status] = jobs_by_status.get(job.status, 0) + 1
            branch_status = jobs_by_branch_status.setdefault(job.target_branch, {})
            branch_status[job.status] = branch_status.get(job.status, 0) + 1
            if job.status == "QUEUED":
                queue_depth_by_branch[job.target_branch] = queue_depth_by_branch.get(job.target_branch, 0) + 1

        slot_state_counts: dict[str, int] = {}
        slot_utilization_by_server: dict[str, dict[str, int]] = {}
        for slot in slots:
            slot_state_counts[slot.state] = slot_state_counts.get(slot.state, 0) + 1
            server_stats = slot_utilization_by_server.setdefault(
                slot.server_name, {"total": 0, "busy": 0, "idle": 0, "reserved": 0, "running": 0}
            )
            server_stats["total"] += 1
            lowered = slot.state.lower()
            if lowered in server_stats:
                server_stats[lowered] += 1
            if lowered in {"reserved", "running"}:
                server_stats["busy"] += 1

        heartbeat_lag_by_server: dict[str, int | None] = {}
        stale_agents: list[str] = []
        for hb in heartbeats:
            heartbeat_dt = _parse_iso_ts(hb.last_heartbeat)
            lag_sec: int | None = None
            if heartbeat_dt is not None:
                lag_sec = int(max((now - heartbeat_dt).total_seconds(), 0))
                if lag_sec > stale_after_sec:
                    stale_agents.append(hb.server_name)
            else:
                stale_agents.append(hb.server_name)
            heartbeat_lag_by_server[hb.server_name] = lag_sec

        return JSONResponse(
            {
                "jobs_by_status": jobs_by_status,
                "jobs_by_branch_status": jobs_by_branch_status,
                "queue_depth_by_branch": queue_depth_by_branch,
                "slot_state_counts": slot_state_counts,
                "slot_utilization_by_server": slot_utilization_by_server,
                "heartbeat_lag_by_server": heartbeat_lag_by_server,
                "stale_agents": stale_agents,
                "scheduler_worker": state["scheduler_worker"].status(),
                "retention_worker": state["retention_worker"].status(),
            }
        )

    async def retention_status(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        return JSONResponse({"retention_worker": state["retention_worker"].status()})

    async def retention_run(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        result = state["retention_worker"].sweep_once()
        return JSONResponse(
            {
                "result": {
                    "log_chunks_deleted": result.log_chunks_deleted,
                    "artifacts_deleted": result.artifacts_deleted,
                    "artifact_files_deleted": result.artifact_files_deleted,
                    "artifact_files_missing": result.artifact_files_missing,
                    "logs_cutoff": result.logs_cutoff,
                    "artifacts_cutoff": result.artifacts_cutoff,
                },
                "retention_worker": state["retention_worker"].status(),
            }
        )

    async def retry_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        payload = await request.json() if request.headers.get("content-length") else {}
        try:
            body = RetryJobRequest.model_validate(payload or {})
        except ValidationError as exc:
            return _json_error(422, str(exc))

        requested_server = body.requested_server
        if requested_server:
            requested_server_error = _validate_requested_server(requested_server)
            if requested_server_error:
                return _json_error(422, requested_server_error)

        retried = state["jobs"].retry_job(job_id=job_id, requested_server=requested_server)
        if retried is None:
            return _json_error(404, "job not found")
        return JSONResponse(
            {
                "job_id": retried.id,
                "parent_job_id": retried.parent_job_id,
                "status": retried.status,
                "target_branch": retried.target_branch,
                "requested_server": retried.requested_server,
                "provider": retried.provider,
                "project_path": retried.project_path,
                "mr_iid": retried.mr_iid,
                "assigned_server": retried.assigned_server,
                "assigned_slot_id": retried.assigned_slot_id,
                "created_at": retried.created_at,
            },
            status_code=201,
        )

    async def cancel_job(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        canceled = state["jobs"].request_cancel(job_id)
        if canceled is None:
            return _json_error(404, "job not found")
        return JSONResponse(
            {
                "job_id": canceled.id,
                "status": canceled.status,
                "assigned_server": canceled.assigned_server,
                "assigned_slot_id": canceled.assigned_slot_id,
            }
        )

    async def dispatch_jobs(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        result = state["scheduler"].dispatch_once()
        if not result.dispatched:
            return JSONResponse({"dispatched": False, "assignment": None})
        assignment = result.assignment
        return JSONResponse(
            {
                "dispatched": True,
                "assignment": {
                    "job_id": assignment.job_id,
                    "branch": assignment.branch,
                    "server_name": assignment.server_name,
                    "slot_id": assignment.slot_id,
                    "slot_no": assignment.slot_no,
                },
            }
        )

    async def scheduler_status(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        return JSONResponse({"scheduler_worker": state["scheduler_worker"].status()})

    async def scheduler_start(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        started = state["scheduler_worker"].start()
        return JSONResponse({"started": started, "scheduler_worker": state["scheduler_worker"].status()})

    async def scheduler_stop(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["admin_token"], "admin")
        if denied:
            return denied
        stopped = state["scheduler_worker"].stop()
        return JSONResponse({"stopped": stopped, "scheduler_worker": state["scheduler_worker"].status()})

    async def get_job_logs(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        if state["jobs"].get_job(job_id) is None:
            return _json_error(404, "job not found")
        from_seq, error = _parse_int_query(request, name="from_seq", default=0, min_value=0, max_value=10_000_000)
        if error:
            return error
        limit, error = _parse_int_query(request, name="limit", default=1000, min_value=1, max_value=5000)
        if error:
            return error
        chunks = state["jobs"].list_log_chunks(job_id=job_id, from_seq=from_seq, limit=limit)
        return JSONResponse(
            {
                "items": [
                    {
                        "chunk_seq": chunk.chunk_seq,
                        "step_seq": chunk.step_seq,
                        "stream": chunk.stream,
                        "text": chunk.text,
                        "created_at": chunk.created_at,
                    }
                    for chunk in chunks
                ]
            }
        )

    async def get_job_events(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        if state["jobs"].get_job(job_id) is None:
            return _json_error(404, "job not found")
        after_id, error = _parse_int_query(request, name="after_id", default=0, min_value=0, max_value=10_000_000)
        if error:
            return error
        limit, error = _parse_int_query(request, name="limit", default=1000, min_value=1, max_value=5000)
        if error:
            return error
        events = state["jobs"].list_events(job_id=job_id, after_id=after_id, limit=limit)
        return JSONResponse(
            {
                "items": [
                    {
                        "id": event.id,
                        "step_seq": event.step_seq,
                        "event_type": event.event_type,
                        "payload_json": event.payload_json,
                        "created_at": event.created_at,
                    }
                    for event in events
                ]
            }
        )

    async def list_job_artifacts(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        if state["jobs"].get_job(job_id) is None:
            return _json_error(404, "job not found")
        artifacts = state["jobs"].list_artifacts(job_id)
        return JSONResponse(
            {
                "items": [
                    {
                        "artifact_id": artifact.id,
                        "artifact_type": artifact.artifact_type,
                        "file_name": artifact.file_name,
                        "content_type": artifact.content_type,
                        "size_bytes": artifact.size_bytes,
                        "sha256": artifact.sha256,
                        "exists_flag": artifact.exists_flag,
                        "created_at": artifact.created_at,
                    }
                    for artifact in artifacts
                ]
            }
        )

    async def get_job_artifact(request: Request) -> JSONResponse:
        job_id = request.path_params["job_id"]
        artifact_id = request.path_params["artifact_id"]
        artifact = state["jobs"].get_artifact(artifact_id)
        if artifact is None or artifact.job_id != job_id:
            return _json_error(404, "artifact not found")
        return JSONResponse(
            {
                "artifact_id": artifact.id,
                "job_id": artifact.job_id,
                "artifact_type": artifact.artifact_type,
                "file_name": artifact.file_name,
                "content_type": artifact.content_type,
                "size_bytes": artifact.size_bytes,
                "sha256": artifact.sha256,
                "exists_flag": artifact.exists_flag,
                "created_at": artifact.created_at,
            }
        )

    async def download_job_artifact(request: Request) -> FileResponse | JSONResponse:
        job_id = request.path_params["job_id"]
        artifact_id = request.path_params["artifact_id"]
        artifact = state["jobs"].get_artifact(artifact_id)
        if artifact is None or artifact.job_id != job_id:
            return _json_error(404, "artifact not found")
        if not artifact.exists_flag or not artifact.storage_path:
            return _json_error(404, "artifact file payload not available")
        file_path = artifacts_dir / artifact.storage_path
        if not file_path.exists():
            return _json_error(404, "artifact file payload missing on disk")
        return FileResponse(
            file_path,
            media_type=artifact.content_type or "application/octet-stream",
            filename=artifact.file_name,
        )

    async def stream_job_logs(request: Request) -> StreamingResponse | JSONResponse:
        job_id = request.path_params["job_id"]
        if state["jobs"].get_job(job_id) is None:
            return _json_error(404, "job not found")
        params = request.query_params
        from_seq, error = _parse_int_query(request, name="from_seq", default=0, min_value=0, max_value=10_000_000)
        if error:
            return error
        from_event_id, error = _parse_int_query(
            request, name="from_event_id", default=0, min_value=0, max_value=10_000_000
        )
        if error:
            return error
        follow = params.get("follow", "true").lower() not in {"false", "0", "no"}
        poll_interval_ms, error = _parse_int_query(
            request, name="poll_interval_ms", default=500, min_value=100, max_value=5000
        )
        if error:
            return error
        max_wait_sec, error = _parse_int_query(request, name="max_wait_sec", default=30, min_value=0, max_value=300)
        if error:
            return error

        async def event_gen() -> object:
            next_seq = from_seq
            next_event_id = from_event_id
            last_status: str | None = None
            started_at = time.monotonic()

            while True:
                job = state["jobs"].get_job(job_id)
                if job is None:
                    yield _sse_event("error", {"message": "job not found"})
                    break

                if job.status != last_status:
                    last_status = job.status
                    yield _sse_event(
                        "job.status",
                        {
                            "job_id": job.id,
                            "status": job.status,
                            "assigned_server": job.assigned_server,
                            "assigned_slot_id": job.assigned_slot_id,
                        },
                    )

                log_chunks = state["jobs"].list_log_chunks(job_id=job_id, from_seq=next_seq, limit=500)
                for chunk in log_chunks:
                    yield _sse_event(
                        "log.chunk",
                        {
                            "job_id": job_id,
                            "chunk_seq": chunk.chunk_seq,
                            "step_seq": chunk.step_seq,
                            "stream": chunk.stream,
                            "text": chunk.text,
                            "created_at": chunk.created_at,
                        },
                    )
                    next_seq = chunk.chunk_seq + 1

                events = state["jobs"].list_events(job_id=job_id, after_id=next_event_id, limit=500)
                for event in events:
                    yield _sse_event(
                        "job.event",
                        {
                            "id": event.id,
                            "job_id": event.job_id,
                            "step_seq": event.step_seq,
                            "event_type": event.event_type,
                            "payload_json": event.payload_json,
                            "created_at": event.created_at,
                        },
                    )
                    next_event_id = event.id

                if _is_terminal_job_status(job.status) and not log_chunks and not events:
                    yield _sse_event("job.finished", {"job_id": job.id, "status": job.status})
                    break

                if not follow:
                    break
                if max_wait_sec == 0:
                    break
                if time.monotonic() - started_at >= max_wait_sec:
                    break
                await asyncio.sleep(poll_interval_ms / 1000.0)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    async def agent_heartbeat(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        payload = await request.json()
        try:
            body = AgentHeartbeatRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))
        state["jobs"].record_agent_heartbeat(
            server_name=body.server_name,
            agent_version=body.agent_version,
            payload=body.payload,
        )
        return JSONResponse({"ok": True})

    async def agent_claim_assignment(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        payload = await request.json()
        try:
            body = AgentClaimRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))

        assignment = state["jobs"].claim_assigned_job(body.server_name, step_names=AGENT_STEP_NAMES)
        if assignment is None:
            return JSONResponse({"assignment": None})
        return JSONResponse(
            {
                "assignment": {
                    "job_id": assignment.job.id,
                    "pr_url": assignment.job.pr_url,
                    "provider": assignment.job.provider,
                    "project_path": assignment.job.project_path,
                    "mr_iid": assignment.job.mr_iid,
                    "target_branch": assignment.job.target_branch,
                    "server_name": assignment.server_name,
                    "slot_id": assignment.slot_id,
                    "slot_no": assignment.slot_no,
                    "steps": [
                        {"seq": step.seq, "name": step.name, "status": step.status}
                        for step in assignment.steps
                    ],
                }
            }
        )

    async def agent_step_status(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        job_id = request.path_params["job_id"]
        step_seq = int(request.path_params["step_seq"])
        payload = await request.json()
        try:
            body = AgentStepStatusRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))

        ok = state["jobs"].update_step_status(
            job_id=job_id,
            step_seq=step_seq,
            status=body.status,
            exit_code=body.exit_code,
            duration_ms=body.duration_ms,
        )
        if not ok:
            return _json_error(404, "job step not found")
        return JSONResponse({"ok": True})

    async def agent_log_chunk(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        job_id = request.path_params["job_id"]
        payload = await request.json()
        try:
            body = AgentLogChunkRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))
        if body.stream not in {"stdout", "stderr"}:
            return _json_error(422, "stream must be stdout or stderr")
        inserted = state["jobs"].append_log_chunk(
            job_id=job_id,
            chunk_seq=body.chunk_seq,
            step_seq=body.step_seq,
            stream=body.stream,
            text=body.text,
        )
        return JSONResponse({"inserted": inserted})

    async def agent_event(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        job_id = request.path_params["job_id"]
        payload = await request.json()
        try:
            body = AgentEventRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))
        state["jobs"].append_event(
            job_id=job_id,
            event_type=body.event_type,
            payload=body.payload,
            step_seq=body.step_seq,
        )
        return JSONResponse({"ok": True})

    async def agent_finish(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        job_id = request.path_params["job_id"]
        payload = await request.json()
        try:
            body = AgentFinishRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))

        if body.final_status not in {"SUCCESS", "FAILED", "CANCELED"}:
            return _json_error(422, "final_status must be SUCCESS, FAILED or CANCELED")
        done = state["jobs"].finish_job(
            job_id=job_id,
            final_status=body.final_status,
            failure_reason=body.failure_reason,
        )
        if done is None:
            return _json_error(404, "job not found")
        return JSONResponse({"job_id": done.id, "status": done.status})

    async def agent_upload_artifact(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        job_id = request.path_params["job_id"]
        if state["jobs"].get_job(job_id) is None:
            return _json_error(404, "job not found")
        payload = await request.json()
        try:
            body = AgentArtifactUploadRequest.model_validate(payload)
        except ValidationError as exc:
            return _json_error(422, str(exc))

        storage_path: str | None = None
        size_bytes: int | None = None
        sha256: str | None = None
        file_name = Path(body.file_name).name
        if body.exists_flag:
            if not body.content_base64:
                return _json_error(422, "content_base64 is required when exists_flag=true")
            try:
                content = base64.b64decode(body.content_base64.encode("utf-8"), validate=True)
            except (binascii.Error, ValueError) as exc:
                return _json_error(422, f"invalid base64 artifact content: {exc}")

            hash_hex = hashlib.sha256(content).hexdigest()
            artifact_rel = Path(job_id) / f"{int(time.time() * 1000)}_{hash_hex[:8]}_{file_name}"
            artifact_abs = artifacts_dir / artifact_rel
            artifact_abs.parent.mkdir(parents=True, exist_ok=True)
            artifact_abs.write_bytes(content)
            storage_path = artifact_rel.as_posix()
            size_bytes = len(content)
            sha256 = hash_hex

        artifact = state["jobs"].register_artifact(
            job_id=job_id,
            artifact_type=body.artifact_type,
            file_name=file_name,
            content_type=body.content_type,
            storage_path=storage_path,
            size_bytes=size_bytes,
            sha256=sha256,
            exists_flag=body.exists_flag,
        )
        return JSONResponse(
            {
                "artifact_id": artifact.id,
                "job_id": artifact.job_id,
                "artifact_type": artifact.artifact_type,
                "file_name": artifact.file_name,
                "content_type": artifact.content_type,
                "size_bytes": artifact.size_bytes,
                "sha256": artifact.sha256,
                "exists_flag": artifact.exists_flag,
                "created_at": artifact.created_at,
            },
            status_code=201,
        )

    async def agent_control(request: Request) -> JSONResponse:
        denied = _auth_guard(request, state["agent_token"], "agent")
        if denied:
            return denied
        job_id = request.path_params["job_id"]
        cancel_requested = state["jobs"].is_cancel_requested(job_id)
        return JSONResponse({"job_id": job_id, "cancel_requested": cancel_requested})

    routes = [
        Route("/", endpoint=ui_index, methods=["GET"]),
        Route("/app.js", endpoint=ui_app_js, methods=["GET"]),
        Route("/api/v1/health", endpoint=health, methods=["GET"]),
        Route("/api/v1/auth/login", endpoint=login, methods=["POST"]),
        Route("/api/v1/branches", endpoint=list_branches, methods=["GET"]),
        Route("/api/v1/servers", endpoint=list_servers, methods=["GET"]),
        Route("/api/v1/jobs", endpoint=create_job, methods=["POST"]),
        Route("/api/v1/jobs", endpoint=list_jobs, methods=["GET"]),
        Route("/api/v1/jobs/{job_id:str}", endpoint=get_job, methods=["GET"]),
        Route("/api/v1/jobs/{job_id:str}/artifacts", endpoint=list_job_artifacts, methods=["GET"]),
        Route("/api/v1/jobs/{job_id:str}/artifacts/{artifact_id:str}", endpoint=get_job_artifact, methods=["GET"]),
        Route(
            "/api/v1/jobs/{job_id:str}/artifacts/{artifact_id:str}/download",
            endpoint=download_job_artifact,
            methods=["GET"],
        ),
        Route("/api/v1/jobs/{job_id:str}/logs", endpoint=get_job_logs, methods=["GET"]),
        Route("/api/v1/jobs/{job_id:str}/events", endpoint=get_job_events, methods=["GET"]),
        Route("/api/v1/jobs/{job_id:str}/logs/stream", endpoint=stream_job_logs, methods=["GET"]),
        Route("/api/v1/jobs/{job_id:str}/retry", endpoint=retry_job, methods=["POST"]),
        Route("/api/v1/jobs/{job_id:str}/cancel", endpoint=cancel_job, methods=["POST"]),
        Route("/api/v1/admin/slots", endpoint=admin_slots, methods=["GET"]),
        Route("/api/v1/admin/agents", endpoint=admin_agents, methods=["GET"]),
        Route("/api/v1/admin/metrics", endpoint=admin_metrics, methods=["GET"]),
        Route("/api/v1/admin/retention/status", endpoint=retention_status, methods=["GET"]),
        Route("/api/v1/admin/retention/run", endpoint=retention_run, methods=["POST"]),
        Route("/api/v1/admin/scheduler/status", endpoint=scheduler_status, methods=["GET"]),
        Route("/api/v1/admin/scheduler/start", endpoint=scheduler_start, methods=["POST"]),
        Route("/api/v1/admin/scheduler/stop", endpoint=scheduler_stop, methods=["POST"]),
        Route("/api/v1/admin/scheduler/dispatch", endpoint=dispatch_jobs, methods=["POST"]),
        Route("/api/v1/agent/heartbeat", endpoint=agent_heartbeat, methods=["POST"]),
        Route("/api/v1/agent/assignments/claim", endpoint=agent_claim_assignment, methods=["POST"]),
        Route("/api/v1/agent/jobs/{job_id:str}/steps/{step_seq:int}/status", endpoint=agent_step_status, methods=["POST"]),
        Route("/api/v1/agent/jobs/{job_id:str}/logs", endpoint=agent_log_chunk, methods=["POST"]),
        Route("/api/v1/agent/jobs/{job_id:str}/events", endpoint=agent_event, methods=["POST"]),
        Route("/api/v1/agent/jobs/{job_id:str}/finish", endpoint=agent_finish, methods=["POST"]),
        Route("/api/v1/agent/jobs/{job_id:str}/artifacts", endpoint=agent_upload_artifact, methods=["POST"]),
        Route("/api/v1/agent/jobs/{job_id:str}/control", endpoint=agent_control, methods=["GET"]),
    ]
    return Starlette(debug=False, routes=routes, lifespan=lifespan)
