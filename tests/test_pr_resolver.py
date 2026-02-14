from dataclasses import dataclass, field
from typing import Any

import pytest

from backend.pr_resolver import PullRequestResolver


@dataclass
class FakeTransport:
    status: int
    payload: dict[str, Any]
    calls: list[str] = field(default_factory=list)

    def get_json(self, url: str, headers: dict[str, str], timeout_sec: int = 10) -> tuple[int, dict[str, Any]]:
        self.calls.append(url)
        return self.status, self.payload


def test_parse_pr_url_supports_nested_groups() -> None:
    resolver = PullRequestResolver(transport=FakeTransport(status=200, payload={}))
    ref = resolver.parse_pr_url("https://gitcode.com/group/subgroup/project/merge_requests/123")
    assert ref.host == "gitcode.com"
    assert ref.project_path == "group/subgroup/project"
    assert ref.mr_iid == "123"


def test_resolve_calls_gitlab_compatible_endpoint() -> None:
    transport = FakeTransport(
        status=200,
        payload={
            "target_branch": "master",
            "source_branch": "feature/a",
            "title": "MR title",
            "web_url": "https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42",
        },
    )
    resolver = PullRequestResolver(transport=transport)
    meta = resolver.resolve("https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42")
    assert meta.target_branch == "master"
    assert meta.project_path == "openharmony/arkui_ace_engine"
    assert transport.calls
    assert "/api/v4/projects/openharmony%2Farkui_ace_engine/merge_requests/42" in transport.calls[0]


def test_resolve_raises_not_found() -> None:
    resolver = PullRequestResolver(transport=FakeTransport(status=404, payload={}))
    with pytest.raises(LookupError):
        resolver.resolve("https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42")


def test_parse_pr_url_rejects_non_https() -> None:
    resolver = PullRequestResolver(transport=FakeTransport(status=200, payload={}))
    with pytest.raises(ValueError):
        resolver.parse_pr_url("http://gitcode.com/openharmony/arkui_ace_engine/merge_requests/42")
