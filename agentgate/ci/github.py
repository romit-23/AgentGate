"""The two GitHub REST calls the gate needs: keep ONE PR comment up to date, create a check run.

Sync httpx (one short-lived CLI call per workflow run). Errors name the method, the path
template and the HTTP status, never the token or a response body (it can echo user input).
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from agentgate.ci.publish import Conclusion

logger = logging.getLogger(__name__)

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
PAGE_SIZE = 100
TIMEOUT_S = 30.0
# GitHub owners are letters, digits and hyphens; a repo name may not be "." or "..".
REPO_PATTERN = re.compile(r"^[A-Za-z0-9-]+/(?!\.\.?$)[\w.-]+$")


class GitHubError(RuntimeError):
    """A GitHub API call failed. The message never contains the token."""


class GitHubClient:
    def __init__(
        self,
        token: str,
        repo: str,
        api_url: str = API_URL,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not REPO_PATTERN.fullmatch(repo):
            raise GitHubError(f"repository must look like owner/name, got {repo!r}")
        self._repo = repo
        self._http = httpx.Client(
            base_url=api_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
            },
            timeout=TIMEOUT_S,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _call(self, method: str, template: str, path: str, **kwargs: Any) -> Any:
        try:
            resp = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub {method} {template} failed ({type(exc).__name__})") from None
        if resp.status_code >= 300:
            hint = " (read-only token: a forked PR?)" if resp.status_code == 403 else ""
            raise GitHubError(f"GitHub {method} {template} failed (HTTP {resp.status_code}){hint}")
        return resp.json() if resp.content else None

    def find_comment(self, pr: int, marker: str) -> int | None:
        """Id of the first PR comment whose body STARTS with `marker` (a quote doesn't count)."""
        template = "/repos/{repo}/issues/{pr}/comments"
        page = 1
        while True:
            items = self._call(
                "GET",
                template,
                f"/repos/{self._repo}/issues/{pr}/comments",
                params={"per_page": PAGE_SIZE, "page": page},
            )
            for item in items or []:
                if str(item.get("body") or "").startswith(marker):
                    return int(item["id"])
            if not items or len(items) < PAGE_SIZE:
                return None
            page += 1

    def upsert_comment(self, pr: int, body: str, marker: str) -> tuple[int, bool]:
        """(comment id, created?): edit the marked comment, or create it if there is none."""
        existing = self.find_comment(pr, marker)
        if existing is not None:
            self._call(
                "PATCH",
                "/repos/{repo}/issues/comments/{id}",
                f"/repos/{self._repo}/issues/comments/{existing}",
                json={"body": body},
            )
            logger.info("ci.comment_updated", extra={"pr": pr, "comment_id": existing})
            return existing, False
        created = self._call(
            "POST",
            "/repos/{repo}/issues/{pr}/comments",
            f"/repos/{self._repo}/issues/{pr}/comments",
            json={"body": body},
        )
        comment_id = int(created["id"])
        logger.info("ci.comment_created", extra={"pr": pr, "comment_id": comment_id})
        return comment_id, True

    def create_check_run(
        self, *, head_sha: str, name: str, conclusion: Conclusion, title: str, summary: str
    ) -> int:
        created = self._call(
            "POST",
            "/repos/{repo}/check-runs",
            f"/repos/{self._repo}/check-runs",
            json={
                "name": name,
                "head_sha": head_sha,
                "status": "completed",
                "conclusion": conclusion,
                "output": {"title": title[:250], "summary": summary},
            },
        )
        check_id = int(created["id"])
        logger.info("ci.check_created", extra={"check_id": check_id, "conclusion": conclusion})
        return check_id
