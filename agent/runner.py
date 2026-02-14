from __future__ import annotations

import argparse
import base64
import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

import yaml


def normalize_base_url(base_url: str) -> str:
    return base_url.rstrip("/")


def build_headers(token: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


@dataclass(frozen=True, slots=True)
class AgentConfig:
    backend_url: str
    server_name: str
    agent_version: str
    poll_interval_sec: float
    token: str | None
    pipeline_config_path: Path
    workspace_root_template: str | None
    control_poll_interval_sec: float
    terminate_grace_sec: float


@dataclass(frozen=True, slots=True)
class ArtifactSpec:
    artifact_type: str
    path: str
    content_type: str | None


@dataclass(frozen=True, slots=True)
class StepSpec:
    name: str
    kind: str
    command: str | None
    timeout_sec: float
    artifacts: tuple[ArtifactSpec, ...]


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    workspace_root_template: str
    repo_workspace_paths: dict[str, str]
    steps: dict[str, StepSpec]


@dataclass(frozen=True, slots=True)
class StepRunResult:
    status: str
    duration_ms: int
    chunk_seq: int
    error: str | None = None


def load_pipeline_config(path: Path) -> PipelineConfig:
    if not path.exists():
        raise FileNotFoundError(f"Pipeline config file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    workspace = raw.get("workspace", {})
    workspace_root_template = str(
        workspace.get("root_template", "/data/ci/workspaces/{branch}/slot_{slot_no}")
    )
    repo_workspace_paths_payload = workspace.get("repo_workspace_paths", {})
    if not isinstance(repo_workspace_paths_payload, dict):
        raise ValueError("workspace.repo_workspace_paths must be a mapping")
    repo_workspace_paths = {
        str(project_path): str(relative_path)
        for project_path, relative_path in repo_workspace_paths_payload.items()
    }

    steps_payload = raw.get("steps", {})
    if not isinstance(steps_payload, dict) or not steps_payload:
        raise ValueError("steps mapping must be non-empty in pipeline config")

    steps: dict[str, StepSpec] = {}
    for step_name, cfg in steps_payload.items():
        if not isinstance(cfg, dict):
            raise ValueError(f"step {step_name} must be a mapping")
        kind = str(cfg.get("kind", "command"))
        timeout_sec = float(cfg.get("timeout_sec", 3600))
        if timeout_sec <= 0:
            raise ValueError(f"step {step_name} timeout_sec must be > 0")

        command: str | None = None
        artifacts: list[ArtifactSpec] = []
        if kind == "command":
            command_raw = cfg.get("command")
            if not command_raw:
                raise ValueError(f"step {step_name} requires command")
            command = str(command_raw)
        elif kind == "artifacts":
            artifacts_payload = cfg.get("artifacts", [])
            if not isinstance(artifacts_payload, list):
                raise ValueError(f"step {step_name} artifacts must be a list")
            for item in artifacts_payload:
                if not isinstance(item, dict):
                    raise ValueError(f"step {step_name} artifact entry must be a mapping")
                artifact_type = str(item.get("artifact_type", "")).strip()
                path_value = str(item.get("path", "")).strip()
                if not artifact_type or not path_value:
                    raise ValueError(f"step {step_name} artifact entry requires artifact_type and path")
                content_type_value = item.get("content_type")
                artifacts.append(
                    ArtifactSpec(
                        artifact_type=artifact_type,
                        path=path_value,
                        content_type=str(content_type_value) if content_type_value else None,
                    )
                )
        else:
            raise ValueError(f"unsupported step kind '{kind}' for {step_name}")

        steps[str(step_name)] = StepSpec(
            name=str(step_name),
            kind=kind,
            command=command,
            timeout_sec=timeout_sec,
            artifacts=tuple(artifacts),
        )

    return PipelineConfig(
        workspace_root_template=workspace_root_template,
        repo_workspace_paths=repo_workspace_paths,
        steps=steps,
    )


def build_runtime_context(assignment: dict[str, Any], pipeline: PipelineConfig, config: AgentConfig) -> dict[str, str]:
    branch = str(assignment.get("target_branch", "master"))
    slot_no = int(assignment.get("slot_no", 1))
    project_path = str(assignment.get("project_path", ""))
    pr_url = str(assignment.get("pr_url", ""))
    mr_iid = str(assignment.get("mr_iid", ""))
    slot_id = str(assignment.get("slot_id", ""))
    job_id = str(assignment.get("job_id", ""))

    root_template = config.workspace_root_template or pipeline.workspace_root_template
    workspace = Path(root_template.format(branch=branch, slot_no=slot_no))

    pr_host = ""
    if pr_url:
        parsed = urlparse(pr_url)
        pr_host = parsed.netloc
    if not pr_host:
        pr_host = "gitcode.com"

    repo_rel_path = pipeline.repo_workspace_paths.get(project_path, "")
    project_dir = workspace / repo_rel_path if repo_rel_path else workspace

    return {
        "branch": branch,
        "slot_no": str(slot_no),
        "slot_id": slot_id,
        "job_id": job_id,
        "project_path": project_path,
        "mr_iid": mr_iid,
        "pr_url": pr_url,
        "pr_host": pr_host,
        "workspace": str(workspace),
        "project_dir": str(project_dir),
    }


def terminate_process_group(process: subprocess.Popen[str], grace_sec: float) -> None:
    if process.poll() is not None:
        return

    try:
        if os.name == "posix":
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        else:
            process.terminate()
    except Exception:  # noqa: BLE001
        process.terminate()

    deadline = time.monotonic() + grace_sec
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return
        time.sleep(0.05)

    if process.poll() is not None:
        return

    try:
        if os.name == "posix":
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        else:
            process.kill()
    except Exception:  # noqa: BLE001
        process.kill()


class BackendClient:
    def __init__(self, config: AgentConfig) -> None:
        self._config = config
        self._backend_url = normalize_base_url(config.backend_url)
        self._headers = build_headers(config.token)

    def heartbeat(self) -> None:
        self._post(
            "/api/v1/agent/heartbeat",
            {
                "server_name": self._config.server_name,
                "agent_version": self._config.agent_version,
                "payload": {"mode": "executor"},
            },
        )

    def claim_assignment(self) -> dict[str, Any] | None:
        response = self._post("/api/v1/agent/assignments/claim", {"server_name": self._config.server_name})
        return response.get("assignment")

    def step_status(
        self,
        job_id: str,
        step_seq: int,
        status: str,
        duration_ms: int | None = None,
        exit_code: int | None = None,
    ) -> None:
        payload: dict[str, Any] = {"status": status}
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
        if exit_code is not None:
            payload["exit_code"] = exit_code
        self._post(f"/api/v1/agent/jobs/{job_id}/steps/{step_seq}/status", payload)

    def append_log(self, job_id: str, chunk_seq: int, step_seq: int, stream: str, text: str) -> None:
        self._post(
            f"/api/v1/agent/jobs/{job_id}/logs",
            {
                "chunk_seq": chunk_seq,
                "step_seq": step_seq,
                "stream": stream,
                "text": text,
            },
        )

    def finish(self, job_id: str, final_status: str, failure_reason: str | None = None) -> None:
        self._post(
            f"/api/v1/agent/jobs/{job_id}/finish",
            {"final_status": final_status, "failure_reason": failure_reason},
        )

    def upload_artifact(
        self,
        *,
        job_id: str,
        artifact_type: str,
        file_name: str,
        content_type: str | None,
        content_base64: str | None,
        exists_flag: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "artifact_type": artifact_type,
            "file_name": file_name,
            "content_type": content_type,
            "exists_flag": exists_flag,
        }
        if content_base64 is not None:
            payload["content_base64"] = content_base64
        return self._post(f"/api/v1/agent/jobs/{job_id}/artifacts", payload)

    def control(self, job_id: str) -> dict[str, Any]:
        return self._get(f"/api/v1/agent/jobs/{job_id}/control")

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", path, payload)

    def _get(self, path: str) -> dict[str, Any]:
        return self._request("GET", path, None)

    def _request(self, method: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        url = f"{self._backend_url}{path}"
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
        request = Request(url=url, data=data, method=method, headers=self._headers)
        try:
            with urlopen(request, timeout=20) as response:  # noqa: S310
                body = response.read().decode("utf-8")
                return json.loads(body) if body else {}
        except HTTPError as exc:
            message = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP error for {method} {url}: {exc.code} {message}") from exc
        except URLError as exc:
            raise RuntimeError(f"Network error for {method} {url}: {exc}") from exc


class AgentRunner:
    def __init__(
        self,
        config: AgentConfig,
        *,
        backend_client: BackendClient | None = None,
        pipeline: PipelineConfig | None = None,
    ) -> None:
        self._config = config
        self._client = backend_client or BackendClient(config)
        self._pipeline = pipeline or load_pipeline_config(config.pipeline_config_path)
        self._log_chunk_seq = 0

    def run_forever(self) -> None:
        while True:
            try:
                self._client.heartbeat()
                assignment = self._client.claim_assignment()
                if assignment:
                    self._execute_assignment(assignment)
            except Exception as exc:  # noqa: BLE001
                print(f"[agent] loop error: {exc}")
            time.sleep(self._config.poll_interval_sec)

    def _execute_assignment(self, assignment: dict[str, Any]) -> None:
        job_id = str(assignment["job_id"])
        steps = assignment.get("steps", [])
        context = build_runtime_context(assignment, self._pipeline, self._config)
        workspace = Path(context["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        project_dir = Path(context["project_dir"])
        project_dir.mkdir(parents=True, exist_ok=True)

        for step in steps:
            step_seq = int(step["seq"])
            step_name = str(step["name"])
            spec = self._pipeline.steps.get(step_name)
            if spec is None:
                message = f"step '{step_name}' is not configured in agent pipeline"
                self._client.step_status(job_id, step_seq, "FAILED")
                self._client.finish(job_id, "FAILED", failure_reason=message)
                return

            if self._cancel_requested(job_id):
                self._client.step_status(job_id, step_seq, "CANCELED")
                self._client.finish(job_id, "CANCELED", failure_reason="cancel requested before step execution")
                return

            self._client.step_status(job_id, step_seq, "RUNNING")
            if spec.kind == "command":
                result = self._run_command_step(job_id=job_id, step_seq=step_seq, spec=spec, context=context, workspace=workspace)
            else:
                result = self._run_artifact_step(job_id=job_id, step_seq=step_seq, spec=spec, context=context, workspace=workspace)

            if result.status == "SUCCESS":
                self._client.step_status(job_id, step_seq, "SUCCESS", duration_ms=result.duration_ms)
                continue

            if result.status == "CANCELED":
                self._client.step_status(job_id, step_seq, "CANCELED", duration_ms=result.duration_ms)
                self._client.finish(job_id, "CANCELED", failure_reason=result.error)
                return

            if result.status == "TIMED_OUT":
                self._client.step_status(job_id, step_seq, "TIMED_OUT", duration_ms=result.duration_ms)
                self._client.finish(job_id, "FAILED", failure_reason=result.error or "step timed out")
                return

            self._client.step_status(job_id, step_seq, "FAILED", duration_ms=result.duration_ms)
            self._client.finish(job_id, "FAILED", failure_reason=result.error or "step failed")
            return

        self._client.finish(job_id, "SUCCESS")

    def _run_command_step(
        self,
        *,
        job_id: str,
        step_seq: int,
        spec: StepSpec,
        context: dict[str, str],
        workspace: Path,
    ) -> StepRunResult:
        if spec.command is None:
            return StepRunResult(status="FAILED", duration_ms=0, chunk_seq=self._log_chunk_seq, error="missing step command")

        try:
            command = spec.command.format(**context)
        except KeyError as exc:
            return StepRunResult(
                status="FAILED",
                duration_ms=0,
                chunk_seq=self._log_chunk_seq,
                error=f"missing command template variable: {exc}",
            )

        self._append_agent_log(job_id, step_seq, "stdout", f"[executor] {command}")
        started = time.monotonic()
        output_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()

        popen_kwargs: dict[str, Any] = {
            "cwd": str(workspace),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "bufsize": 1,
            "shell": True,
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        process = subprocess.Popen(command, **popen_kwargs)
        assert process.stdout is not None
        assert process.stderr is not None
        threads = [
            self._start_pipe_thread("stdout", process.stdout, output_queue),
            self._start_pipe_thread("stderr", process.stderr, output_queue),
        ]
        alive_readers = len(threads)

        while True:
            drained = 0
            while True:
                try:
                    stream, line = output_queue.get_nowait()
                except queue.Empty:
                    break
                drained += 1
                if line is None:
                    alive_readers -= 1
                else:
                    self._append_agent_log(job_id, step_seq, stream, line)

            elapsed = time.monotonic() - started
            if self._cancel_requested(job_id):
                terminate_process_group(process, self._config.terminate_grace_sec)
                self._join_threads(threads)
                self._drain_output_queue(job_id, step_seq, output_queue)
                return StepRunResult(
                    status="CANCELED",
                    duration_ms=int(elapsed * 1000),
                    chunk_seq=self._log_chunk_seq,
                    error="cancel requested by backend",
                )

            if elapsed > spec.timeout_sec:
                terminate_process_group(process, self._config.terminate_grace_sec)
                self._join_threads(threads)
                self._drain_output_queue(job_id, step_seq, output_queue)
                return StepRunResult(
                    status="TIMED_OUT",
                    duration_ms=int(elapsed * 1000),
                    chunk_seq=self._log_chunk_seq,
                    error=f"step timeout after {spec.timeout_sec:.1f}s",
                )

            return_code = process.poll()
            if return_code is not None and alive_readers <= 0:
                break

            if drained == 0:
                time.sleep(self._config.control_poll_interval_sec)

        self._join_threads(threads)
        self._drain_output_queue(job_id, step_seq, output_queue)
        duration_ms = int((time.monotonic() - started) * 1000)
        if process.returncode == 0:
            return StepRunResult(status="SUCCESS", duration_ms=duration_ms, chunk_seq=self._log_chunk_seq)
        return StepRunResult(
            status="FAILED",
            duration_ms=duration_ms,
            chunk_seq=self._log_chunk_seq,
            error=f"command exited with {process.returncode}",
        )

    def _run_artifact_step(
        self,
        *,
        job_id: str,
        step_seq: int,
        spec: StepSpec,
        context: dict[str, str],
        workspace: Path,
    ) -> StepRunResult:
        started = time.monotonic()
        for artifact in spec.artifacts:
            rel_path = artifact.path.format(**context)
            file_path = workspace / rel_path
            if file_path.exists() and file_path.is_file():
                content = file_path.read_bytes()
                encoded = base64.b64encode(content).decode("ascii")
                self._client.upload_artifact(
                    job_id=job_id,
                    artifact_type=artifact.artifact_type,
                    file_name=file_path.name,
                    content_type=artifact.content_type,
                    content_base64=encoded,
                    exists_flag=True,
                )
                self._append_agent_log(
                    job_id,
                    step_seq,
                    "stdout",
                    f"[artifact] uploaded {artifact.artifact_type} ({len(content)} bytes)",
                )
            else:
                self._client.upload_artifact(
                    job_id=job_id,
                    artifact_type=artifact.artifact_type,
                    file_name=Path(rel_path).name,
                    content_type=artifact.content_type,
                    content_base64=None,
                    exists_flag=False,
                )
                self._append_agent_log(
                    job_id,
                    step_seq,
                    "stderr",
                    f"[artifact] missing {artifact.artifact_type} at {rel_path}",
                )
        return StepRunResult(
            status="SUCCESS",
            duration_ms=int((time.monotonic() - started) * 1000),
            chunk_seq=self._log_chunk_seq,
        )

    def _cancel_requested(self, job_id: str) -> bool:
        control = self._client.control(job_id)
        return bool(control.get("cancel_requested"))

    def _append_agent_log(self, job_id: str, step_seq: int, stream: str, text: str) -> None:
        self._client.append_log(
            job_id=job_id,
            chunk_seq=self._log_chunk_seq,
            step_seq=step_seq,
            stream=stream,
            text=text.rstrip("\n"),
        )
        self._log_chunk_seq += 1

    @staticmethod
    def _start_pipe_thread(
        stream_name: str,
        stream: Any,
        output_queue: queue.Queue[tuple[str, str | None]],
    ) -> threading.Thread:
        def pump() -> None:
            try:
                for line in iter(stream.readline, ""):
                    if line == "":
                        break
                    output_queue.put((stream_name, line.rstrip("\n")))
            finally:
                output_queue.put((stream_name, None))

        thread = threading.Thread(target=pump, daemon=True)
        thread.start()
        return thread

    @staticmethod
    def _join_threads(threads: list[threading.Thread]) -> None:
        for thread in threads:
            thread.join(timeout=1.0)

    def _drain_output_queue(
        self,
        job_id: str,
        step_seq: int,
        output_queue: queue.Queue[tuple[str, str | None]],
    ) -> None:
        while True:
            try:
                stream, line = output_queue.get_nowait()
            except queue.Empty:
                break
            if line is None:
                continue
            self._append_agent_log(job_id, step_seq, stream, line)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BuildHarbor build agent")
    parser.add_argument("--backend-url", required=True, help="Backend URL, e.g. http://127.0.0.1:8080")
    parser.add_argument("--server-name", required=True, help="Server identity, e.g. build-01")
    parser.add_argument("--agent-version", default="0.1.0")
    parser.add_argument("--poll-interval-sec", type=float, default=2.0)
    parser.add_argument("--token", default=None, help="Optional bearer token")
    parser.add_argument("--pipeline-config", default="config/agent_pipeline.yaml", help="Path to agent pipeline YAML")
    parser.add_argument(
        "--workspace-root-template",
        default=None,
        help="Override workspace template, e.g. /data/ci/workspaces/{branch}/slot_{slot_no}",
    )
    parser.add_argument("--control-poll-interval-sec", type=float, default=0.1)
    parser.add_argument("--terminate-grace-sec", type=float, default=5.0)
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    return build_arg_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    config = AgentConfig(
        backend_url=args.backend_url,
        server_name=args.server_name,
        agent_version=args.agent_version,
        poll_interval_sec=args.poll_interval_sec,
        token=args.token,
        pipeline_config_path=Path(args.pipeline_config),
        workspace_root_template=args.workspace_root_template,
        control_poll_interval_sec=args.control_poll_interval_sec,
        terminate_grace_sec=args.terminate_grace_sec,
    )
    AgentRunner(config).run_forever()


if __name__ == "__main__":
    main()

