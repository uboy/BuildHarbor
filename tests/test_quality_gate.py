from pathlib import Path

from tools.quality_gate import build_default_command_checks, run_preflight, validate_required_docs


def test_build_default_command_checks_contains_compile_and_tests() -> None:
    checks = build_default_command_checks()
    names = [item.name for item in checks]
    assert "compile" in names
    assert "tests" in names


def test_validate_required_docs_detects_missing_files(tmp_path: Path) -> None:
    result = validate_required_docs(tmp_path)
    assert result.ok is False
    assert "missing files" in result.details


def test_run_preflight_can_skip_command_checks(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    for name in ("openapi.yaml", "api.md", "runbook.md", "deployment.md"):
        (docs_dir / name).write_text("x", encoding="utf-8")

    results = run_preflight(repo_root=tmp_path, include_tests=False, include_compile=False)
    assert len(results) == 1
    assert results[0].name == "docs"
    assert results[0].ok is True
