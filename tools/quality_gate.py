from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class CommandCheck:
    name: str
    command: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    ok: bool
    details: str


def build_default_command_checks() -> list[CommandCheck]:
    return [
        CommandCheck(name="compile", command=(sys.executable, "-m", "compileall", "-q", "backend", "agent")),
        CommandCheck(name="tests", command=(sys.executable, "-m", "pytest", "-q")),
    ]


def run_command_check(check: CommandCheck, *, repo_root: Path) -> CheckResult:
    completed = subprocess.run(check.command, cwd=repo_root, check=False)
    if completed.returncode == 0:
        return CheckResult(name=check.name, ok=True, details="ok")
    return CheckResult(name=check.name, ok=False, details=f"exit_code={completed.returncode}")


def validate_required_docs(repo_root: Path) -> CheckResult:
    required = [
        repo_root / "docs" / "openapi.yaml",
        repo_root / "docs" / "api.md",
        repo_root / "docs" / "runbook.md",
        repo_root / "docs" / "deployment.md",
    ]
    missing = [str(path.relative_to(repo_root)) for path in required if not path.exists()]
    if missing:
        return CheckResult(name="docs", ok=False, details=f"missing files: {', '.join(missing)}")
    return CheckResult(name="docs", ok=True, details="ok")


def run_preflight(*, repo_root: Path, include_tests: bool = True, include_compile: bool = True) -> list[CheckResult]:
    command_checks = build_default_command_checks()
    selected: list[CommandCheck] = []
    for check in command_checks:
        if check.name == "tests" and not include_tests:
            continue
        if check.name == "compile" and not include_compile:
            continue
        selected.append(check)

    results: list[CheckResult] = []
    for check in selected:
        results.append(run_command_check(check, repo_root=repo_root))
    results.append(validate_required_docs(repo_root))
    return results


def print_report(results: list[CheckResult]) -> None:
    for result in results:
        state = "PASS" if result.ok else "FAIL"
        print(f"[{state}] {result.name}: {result.details}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BuildHarbor preflight quality gate")
    parser.add_argument("--repo-root", default=".", help="Repository root path")
    parser.add_argument("--skip-tests", action="store_true", help="Skip pytest execution")
    parser.add_argument("--skip-compile", action="store_true", help="Skip compileall execution")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    results = run_preflight(
        repo_root=repo_root,
        include_tests=not args.skip_tests,
        include_compile=not args.skip_compile,
    )
    print_report(results)
    all_ok = all(item.ok for item in results)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

