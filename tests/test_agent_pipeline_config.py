from pathlib import Path

import pytest

from agent.runner import AgentConfig, build_runtime_context, load_pipeline_config


def test_load_pipeline_config_from_yaml(tmp_path: Path) -> None:
    path = tmp_path / "pipeline.yaml"
    path.write_text(
        """
workspace:
  root_template: /tmp/work/{branch}/slot_{slot_no}
  repo_workspace_paths:
    openharmony/arkui_ace_engine: arkui/ace_engine
steps:
  one:
    kind: command
    timeout_sec: 10
    command: echo one
  collect:
    kind: artifacts
    timeout_sec: 5
    artifacts:
      - artifact_type: log
        path: out/build.log
        content_type: text/plain
""",
        encoding="utf-8",
    )
    cfg = load_pipeline_config(path)
    assert cfg.workspace_root_template == "/tmp/work/{branch}/slot_{slot_no}"
    assert cfg.repo_workspace_paths["openharmony/arkui_ace_engine"] == "arkui/ace_engine"
    assert cfg.steps["one"].command == "echo one"
    assert cfg.steps["collect"].kind == "artifacts"
    assert cfg.steps["collect"].artifacts[0].artifact_type == "log"


def test_load_pipeline_config_rejects_missing_steps(tmp_path: Path) -> None:
    path = tmp_path / "pipeline.yaml"
    path.write_text("workspace: {}\nsteps: {}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_pipeline_config(path)


def test_build_runtime_context_uses_workspace_templates(tmp_path: Path) -> None:
    path = tmp_path / "pipeline.yaml"
    path.write_text(
        """
workspace:
  root_template: /tmp/default/{branch}/slot_{slot_no}
  repo_workspace_paths:
    openharmony/arkui_ace_engine: arkui/ace_engine
steps:
  one:
    kind: command
    timeout_sec: 10
    command: echo one
""",
        encoding="utf-8",
    )
    pipeline = load_pipeline_config(path)
    config = AgentConfig(
        backend_url="http://backend",
        server_name="build-01",
        agent_version="1.0",
        poll_interval_sec=1.0,
        token=None,
        pipeline_config_path=path,
        workspace_root_template=str(tmp_path / "{branch}" / "slot_{slot_no}"),
        control_poll_interval_sec=0.1,
        terminate_grace_sec=1.0,
    )
    context = build_runtime_context(
        assignment={
            "job_id": "job-x",
            "target_branch": "master",
            "slot_no": 2,
            "slot_id": "slot-2",
            "project_path": "openharmony/arkui_ace_engine",
            "mr_iid": "55",
            "pr_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/55",
        },
        pipeline=pipeline,
        config=config,
    )
    assert context["workspace"].endswith("master\\slot_2") or context["workspace"].endswith("master/slot_2")
    assert "arkui" in context["project_dir"]
    assert context["pr_host"] == "gitcode.com"
