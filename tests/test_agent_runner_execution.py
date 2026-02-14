from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from agent.runner import AgentConfig, AgentRunner, PipelineConfig, StepSpec


def _python_command(script: str) -> str:
    escaped = script.replace('"', '\\"')
    return f'"{sys.executable}" -c "{escaped}"'


class FakeBackendClient:
    def __init__(self, control_sequence: list[bool] | None = None) -> None:
        self.step_status_calls: list[tuple[str, int, str, int | None, int | None]] = []
        self.logs: list[tuple[str, int, int, str, str]] = []
        self.finishes: list[tuple[str, str, str | None]] = []
        self.uploads: list[dict[str, Any]] = []
        self._controls = list(control_sequence or [])
        self._last_control = False

    def heartbeat(self) -> None:
        return None

    def claim_assignment(self) -> dict[str, Any] | None:
        return None

    def step_status(
        self,
        job_id: str,
        step_seq: int,
        status: str,
        duration_ms: int | None = None,
        exit_code: int | None = None,
    ) -> None:
        self.step_status_calls.append((job_id, step_seq, status, duration_ms, exit_code))

    def append_log(self, job_id: str, chunk_seq: int, step_seq: int, stream: str, text: str) -> None:
        self.logs.append((job_id, chunk_seq, step_seq, stream, text))

    def finish(self, job_id: str, final_status: str, failure_reason: str | None = None) -> None:
        self.finishes.append((job_id, final_status, failure_reason))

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
        payload = {
            "job_id": job_id,
            "artifact_type": artifact_type,
            "file_name": file_name,
            "content_type": content_type,
            "content_base64": content_base64,
            "exists_flag": exists_flag,
        }
        self.uploads.append(payload)
        return {"artifact_id": f"artifact-{len(self.uploads)}"}

    def control(self, job_id: str) -> dict[str, Any]:
        if self._controls:
            self._last_control = self._controls.pop(0)
        return {"job_id": job_id, "cancel_requested": self._last_control}


def _build_config(tmp_path: Path) -> AgentConfig:
    return AgentConfig(
        backend_url="http://backend:8080",
        server_name="build-01",
        agent_version="test",
        poll_interval_sec=0.01,
        token=None,
        pipeline_config_path=tmp_path / "unused.yaml",
        workspace_root_template=str(tmp_path / "{branch}" / "slot_{slot_no}"),
        control_poll_interval_sec=0.05,
        terminate_grace_sec=0.2,
    )


def _assignment(step_name: str) -> dict[str, Any]:
    return {
        "job_id": "job-1",
        "target_branch": "master",
        "slot_no": 1,
        "slot_id": "slot-1",
        "project_path": "openharmony/arkui_ace_engine",
        "mr_iid": "123",
        "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/123",
        "steps": [{"seq": 1, "name": step_name, "status": "PENDING"}],
    }


def test_runner_executes_command_step_success(tmp_path: Path) -> None:
    client = FakeBackendClient(control_sequence=[False, False, False])
    pipeline = PipelineConfig(
        workspace_root_template=str(tmp_path / "{branch}" / "slot_{slot_no}"),
        repo_workspace_paths={"openharmony/arkui_ace_engine": "arkui/ace_engine"},
        steps={
            "run_ok": StepSpec(
                name="run_ok",
                kind="command",
                command=_python_command("print('hello-from-agent')"),
                timeout_sec=5.0,
                artifacts=(),
            )
        },
    )
    runner = AgentRunner(_build_config(tmp_path), backend_client=client, pipeline=pipeline)
    runner._execute_assignment(_assignment("run_ok"))

    assert client.step_status_calls[0][2] == "RUNNING"
    assert client.step_status_calls[-1][2] == "SUCCESS"
    assert client.finishes[-1][1] == "SUCCESS"
    assert any("hello-from-agent" in entry[4] for entry in client.logs)


def test_runner_marks_timeout_and_fails_job(tmp_path: Path) -> None:
    client = FakeBackendClient(control_sequence=[False, False, False, False])
    pipeline = PipelineConfig(
        workspace_root_template=str(tmp_path / "{branch}" / "slot_{slot_no}"),
        repo_workspace_paths={},
        steps={
            "run_slow": StepSpec(
                name="run_slow",
                kind="command",
                command=_python_command("import time; time.sleep(1.0)"),
                timeout_sec=0.2,
                artifacts=(),
            )
        },
    )
    runner = AgentRunner(_build_config(tmp_path), backend_client=client, pipeline=pipeline)
    runner._execute_assignment(_assignment("run_slow"))

    assert client.step_status_calls[-1][2] == "TIMED_OUT"
    assert client.finishes[-1][1] == "FAILED"
    assert "timeout" in (client.finishes[-1][2] or "").lower()


def test_runner_cancels_running_step_on_control_signal(tmp_path: Path) -> None:
    client = FakeBackendClient(control_sequence=[False, False, True, True, True])
    pipeline = PipelineConfig(
        workspace_root_template=str(tmp_path / "{branch}" / "slot_{slot_no}"),
        repo_workspace_paths={},
        steps={
            "run_cancel": StepSpec(
                name="run_cancel",
                kind="command",
                command=_python_command("import time; time.sleep(1.5)"),
                timeout_sec=5.0,
                artifacts=(),
            )
        },
    )
    runner = AgentRunner(_build_config(tmp_path), backend_client=client, pipeline=pipeline)
    runner._execute_assignment(_assignment("run_cancel"))

    assert client.step_status_calls[-1][2] == "CANCELED"
    assert client.finishes[-1][1] == "CANCELED"

