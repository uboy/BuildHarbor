from pathlib import Path


def test_openapi_file_contains_core_routes() -> None:
    text = Path("docs/openapi.yaml").read_text(encoding="utf-8")
    assert text.startswith("openapi: 3.1.0")
    required_paths = [
        "/api/v1/jobs",
        "/api/v1/jobs/{job_id}/logs/stream",
        "/api/v1/jobs/{job_id}/artifacts/{artifact_id}/download",
        "/api/v1/admin/scheduler/status",
        "/api/v1/admin/retention/status",
        "/api/v1/admin/retention/run",
        "/api/v1/agent/assignments/claim",
        "/api/v1/agent/jobs/{job_id}/artifacts",
    ]
    for path in required_paths:
        assert path in text


def test_api_markdown_contains_usage_sections() -> None:
    text = Path("docs/api.md").read_text(encoding="utf-8")
    assert "# BuildHarbor API Guide" in text
    assert "## Main User Flow" in text
    assert "## Agent Flow" in text
