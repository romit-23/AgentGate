"""Upload a gate decision to an AgentGate website (ADR 0014, D2/D3), from GitHub Actions.

`agentgate ci-publish --upload-url URL` calls `upload_decision` after the gate has run. It asks
GitHub for an OIDC token whose audience is the URL's origin (the workflow needs
`permissions: id-token: write`), then POSTs the report and the compared runs to
`<origin>/api/v1/ingest` in the website's `agentgate.upload/v1` format (web/upload.py; the
contract test keeps the two in step). No secret for the user to create.

What leaves the runner: the gate's report, and per case-run its scores, latency, cost and trace
id. Not the prompts, the answers, the retrieved text, or the gate's error messages.

An upload never changes the verdict: every failure comes back as `Uploaded(ok=False, ...)` for
one line in the PR comment, and nothing here raises.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from agentgate.gate.data import RunData
from agentgate.reporters.json_report import GateReport

FORMAT = "agentgate.upload/v1"
INGEST_PATH = "/api/v1/ingest"
TIMEOUT_S = 15.0


class UploadError(Exception):
    """Why an upload failed, in words fit for a PR comment (no token, no response body)."""


@dataclass(frozen=True)
class Uploaded:
    ok: bool
    message: str


LOCAL_HOSTS = ("localhost", "127.0.0.1")
# What a dashboard's error may show in a PR comment: plain words, no markdown or links.
_SAFE_ERROR = re.compile(r"[A-Za-z0-9 ,.;:'()/-]{1,160}")


def origin(url: str) -> str:
    """`https://host[:port]` (http only on localhost): the tokens' audience and the base of the
    ingest URL. The URL is never echoed back: the message goes into a public PR comment."""
    parts = urlsplit(url.strip())
    try:
        parts.port  # noqa: B018 (raises ValueError for a malformed port)
    except ValueError:
        raise UploadError("dashboard-url has an invalid port") from None
    local = parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
    if not (parts.scheme == "https" or local) or not parts.hostname:
        raise UploadError("dashboard-url must be an https:// address")
    if parts.username or parts.password:
        raise UploadError("dashboard-url must not contain a user name or password")
    return f"{parts.scheme}://{parts.netloc}"


def build_payload(
    report: GateReport,
    runs: Sequence[RunData],
    *,
    pr_number: int,
    head_sha: str,
    base_sha: str | None = None,
    run_url: str | None = None,
) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "pull_request": {
            "number": pr_number,
            "head_sha": head_sha,
            "base_sha": base_sha,
            "run_url": run_url,
        },
        "report": report.model_dump(mode="json"),
        "runs": [
            {
                "run": data.run.model_dump(mode="json"),
                # `error` can quote a provider's message; it stays on the runner.
                "rows": [row.model_dump(mode="json", exclude={"error"}) for row in data.rows],
            }
            for data in runs
        ],
    }


def actions_token(audience: str, client: httpx.Client, env: Mapping[str, str]) -> str:
    """A GitHub Actions OIDC token for `audience` (the runner's documented token request)."""
    url = env.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    bearer = env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    if not url or not bearer:
        raise UploadError("no GitHub OIDC token: the workflow needs `permissions: id-token: write`")
    sep = "&" if "?" in url else "?"
    try:
        r = client.get(
            f"{url}{sep}audience={quote(audience, safe='')}",
            headers={"Authorization": f"Bearer {bearer}"},
        )
    except httpx.HTTPError as e:
        raise UploadError(f"GitHub's OIDC token request failed ({type(e).__name__})") from None
    value = _json(r).get("value") if r.status_code == 200 else None
    if not isinstance(value, str) or not value:
        raise UploadError(f"GitHub's OIDC token request failed ({r.status_code})")
    return value


def send(url: str, payload: dict[str, Any], token: str, client: httpx.Client) -> str:
    """POST the upload; the website's status ("stored" or "duplicate") on success."""
    try:
        r = client.post(
            origin(url) + INGEST_PATH,
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as e:
        raise UploadError(f"the dashboard didn't answer ({type(e).__name__})") from None
    body = _json(r)
    if r.status_code in (200, 201):
        return str(body.get("status", "stored"))
    error = body.get("error")
    safe = isinstance(error, str) and _SAFE_ERROR.fullmatch(error) is not None
    detail = f": {error}" if safe else ""
    raise UploadError(f"the dashboard refused the upload ({r.status_code}{detail})")


def upload_decision(
    url: str,
    report: GateReport,
    runs: Sequence[RunData],
    *,
    pr_number: int,
    head_sha: str,
    base_sha: str | None,
    run_url: str | None,
    client: httpx.Client,
    env: Mapping[str, str] | None = None,
) -> Uploaded:
    """Never raises: the verdict doesn't depend on the dashboard."""
    try:
        audience = origin(url)
        token = actions_token(audience, client, os.environ if env is None else env)
        payload = build_payload(
            report,
            runs,
            pr_number=pr_number,
            head_sha=head_sha,
            base_sha=base_sha,
            run_url=run_url,
        )
        status = send(url, payload, token, client)
    except UploadError as e:
        return Uploaded(False, str(e))
    except Exception as e:  # noqa: BLE001 (the verdict must not depend on the upload)
        return Uploaded(False, f"the upload failed ({type(e).__name__})")
    return Uploaded(True, f"uploaded to {audience} ({status})")


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
