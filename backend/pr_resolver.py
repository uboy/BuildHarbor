from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen


@dataclass(frozen=True, slots=True)
class PullRequestRef:
    host: str
    project_path: str
    mr_iid: str


@dataclass(frozen=True, slots=True)
class PullRequestMeta:
    provider: str
    host: str
    project_path: str
    mr_iid: str
    target_branch: str
    source_branch: str
    title: str
    web_url: str


class HttpTransport(Protocol):
    def get_json(self, url: str, headers: dict[str, str], timeout_sec: int = 10) -> tuple[int, dict[str, Any]]:
        pass


class UrlLibHttpTransport:
    def get_json(self, url: str, headers: dict[str, str], timeout_sec: int = 10) -> tuple[int, dict[str, Any]]:
        request = Request(url=url, headers=headers, method="GET")
        try:
            with urlopen(request, timeout=timeout_sec) as response:  # noqa: S310
                payload = json.loads(response.read().decode("utf-8"))
                return response.status, payload
        except Exception as exc:
            raise RuntimeError(f"Failed to fetch merge request metadata from {url}: {exc}") from exc


class PullRequestResolver:
    def __init__(self, transport: HttpTransport | None = None, token: str | None = None) -> None:
        self._transport = transport or UrlLibHttpTransport()
        self._token = token

    def parse_pr_url(self, pr_url: str) -> PullRequestRef:
        parsed = urlparse(pr_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("PR URL must be HTTPS")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 3 or parts[-2] != "merge_requests":
            raise ValueError("PR URL must match .../<project_path>/merge_requests/<iid>")
        mr_iid = parts[-1]
        if not mr_iid.isdigit():
            raise ValueError("Merge request IID must be numeric")
        project_path = "/".join(parts[:-2])
        if not project_path:
            raise ValueError("Project path is missing in PR URL")
        return PullRequestRef(host=parsed.netloc, project_path=project_path, mr_iid=mr_iid)

    def resolve(self, pr_url: str) -> PullRequestMeta:
        ref = self.parse_pr_url(pr_url)
        provider = "gitcode" if ref.host == "gitcode.com" else "gitlab"
        headers = {"Accept": "application/json"}
        if self._token:
            headers["PRIVATE-TOKEN"] = self._token

        payload = self._fetch_mr_payload(ref, headers=headers)
        target_branch = payload.get("target_branch")
        if not target_branch:
            raise RuntimeError("Merge request API payload does not include target_branch")

        return PullRequestMeta(
            provider=provider,
            host=ref.host,
            project_path=ref.project_path,
            mr_iid=ref.mr_iid,
            target_branch=target_branch,
            source_branch=payload.get("source_branch", ""),
            title=payload.get("title", ""),
            web_url=payload.get("web_url", pr_url),
        )

    def _fetch_mr_payload(self, ref: PullRequestRef, headers: dict[str, str]) -> dict[str, Any]:
        encoded_project = quote(ref.project_path, safe="")
        endpoints = [f"https://{ref.host}/api/v4/projects/{encoded_project}/merge_requests/{ref.mr_iid}"]
        last_not_found: tuple[int, str] | None = None
        for endpoint in endpoints:
            status, payload = self._transport.get_json(endpoint, headers=headers)
            if status == 200:
                return payload
            if status in (401, 403):
                raise PermissionError(f"Unauthorized access to merge request metadata at {endpoint}")
            if status == 404:
                last_not_found = (status, endpoint)
                continue
            raise RuntimeError(f"Merge request metadata request failed: status={status}, endpoint={endpoint}")
        if last_not_found is not None:
            raise LookupError(f"Merge request not found: {last_not_found[1]}")
        raise RuntimeError("Failed to resolve merge request metadata")

