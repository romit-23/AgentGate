"""The gate's upload client (agentgate/upload.py) and `ci-publish --upload-url`, against mock
transports: no network, no database, no model."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import psycopg
import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.gate.data import RunData
from agentgate.reporters.json_report import GateReport, render_json
from agentgate.upload import UploadError, actions_token, build_payload, send, upload_decision
from tests.unit.upload_samples import demo_decision

URL = "https://agentgate-app.example.dev"
ENV = {
    "ACTIONS_ID_TOKEN_REQUEST_URL": "https://runner.example/token?api-version=2.0",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "runner-bearer",
}
SHA = "c" * 40


class Fake:
    """GitHub's token endpoint and the website's ingest endpoint, scripted."""

    def __init__(self, ingest: httpx.Response | None = None, token_status: int = 200) -> None:
        self.ingest = ingest or httpx.Response(201, json={"status": "stored"})
        self.token_status = token_status
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.url.host == "runner.example":
            if self.token_status != 200:
                return httpx.Response(self.token_status)
            return httpx.Response(200, json={"value": "oidc-jwt"})
        return self.ingest

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def _decision() -> tuple[GateReport, tuple[RunData, ...]]:
    return demo_decision("top-k-1")


def test_the_token_is_requested_for_the_dashboards_origin() -> None:
    fake = Fake()
    assert actions_token(URL, fake.client(), ENV) == "oidc-jwt"
    [req] = fake.requests
    q = parse_qs(urlsplit(str(req.url)).query)
    assert q == {"api-version": ["2.0"], "audience": [URL]}
    assert req.headers["authorization"] == "Bearer runner-bearer"


def test_upload_posts_the_payload_with_the_token() -> None:
    report, runs = _decision()
    fake = Fake()
    up = upload_decision(
        URL + "/some/page",
        report,
        runs,
        pr_number=7,
        head_sha=SHA,
        base_sha=None,
        run_url=None,
        client=fake.client(),
        env=ENV,
    )
    assert up.ok and up.message == f"uploaded to {URL} (stored)"
    post = fake.requests[-1]
    assert str(post.url) == f"{URL}/api/v1/ingest"
    assert post.headers["authorization"] == "Bearer oidc-jwt"
    body = json.loads(post.content)
    assert body == build_payload(report, runs, pr_number=7, head_sha=SHA)


@pytest.mark.parametrize(
    ("fake", "env", "expected"),
    [
        (Fake(), {}, "permissions: id-token: write"),
        (Fake(token_status=403), ENV, "OIDC token request failed (403)"),
        (Fake(httpx.Response(403, json={"error": "not installed"})), ENV, "(403: not installed)"),
        (Fake(httpx.Response(502, text="<html>")), ENV, "refused the upload (502)"),
    ],
)
def test_failures_come_back_as_a_message_never_an_exception(
    fake: Fake, env: dict[str, str], expected: str
) -> None:
    report, runs = _decision()
    up = upload_decision(
        URL,
        report,
        runs,
        pr_number=7,
        head_sha=SHA,
        base_sha=None,
        run_url=None,
        client=fake.client(),
        env=env,
    )
    assert not up.ok and expected in up.message
    assert "oidc-jwt" not in up.message and "runner-bearer" not in up.message


def test_network_errors_and_bad_urls_are_messages_too() -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    report, runs = _decision()
    client = httpx.Client(transport=httpx.MockTransport(down))
    for url in (URL, "not a url"):
        up = upload_decision(
            url,
            report,
            runs,
            pr_number=7,
            head_sha=SHA,
            base_sha=None,
            run_url=None,
            client=client,
            env=ENV,
        )
        assert not up.ok
    with pytest.raises(UploadError, match="didn.t answer"):
        send(URL, {}, "t", client)


# --- ci-publish --upload-url -------------------------------------------------------------------


class FakeGitHub:
    def __init__(self) -> None:
        self.comments: list[str] = []

    def find_comment(self, pr: int, marker: str) -> int | None:
        return None

    def upsert_comment(self, pr: int, body: str, marker: str) -> tuple[int, bool]:
        self.comments.append(body)
        return 1, True

    def create_check_run(self, **kw: Any) -> int:
        return 2

    def close(self) -> None:
        pass


@pytest.fixture
def publish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    state: dict[str, Any] = {"github": FakeGitHub(), "fake": Fake(), "loaded": 0}
    report, runs = _decision()

    async def load(r: GateReport) -> list[RunData]:
        state["loaded"] += 1
        if state.get("db_down"):
            raise psycopg.OperationalError("connection refused")
        return list(runs)

    monkeypatch.setattr(cli, "github_client_factory", lambda *a: state["github"])
    monkeypatch.setattr(cli, "upload_client_factory", lambda: state["fake"].client())
    monkeypatch.setattr(cli, "load_upload_runs", load)
    for k, v in {**ENV, "GITHUB_TOKEN": "tok", "GITHUB_REPOSITORY": "o/r"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (tmp_path / "r.json").write_text(render_json(report))
    (tmp_path / "r.md").write_text("❌ AgentGate: BLOCKED …")
    state["args"] = [
        "ci-publish",
        "--report-json",
        str(tmp_path / "r.json"),
        "--report-md",
        str(tmp_path / "r.md"),
        "--pr",
        "7",
        "--head-sha",
        SHA,
    ]
    return state


def _run(state: dict[str, Any], *extra: str) -> Any:
    return CliRunner().invoke(cli.app, [*state["args"], *extra], catch_exceptions=False)


def test_a_successful_upload_leaves_the_comment_alone(publish: dict[str, Any]) -> None:
    res = _run(publish, "--upload-url", URL, "--base-sha", "d" * 40)
    assert res.exit_code == 1  # the demo decision blocks
    body = json.loads(publish["fake"].requests[-1].content)
    assert body["pull_request"]["base_sha"] == "d" * 40 and len(body["runs"]) == 4
    assert "Dashboard upload failed" not in publish["github"].comments[0]


def test_a_failed_upload_adds_a_line_and_keeps_the_verdict(publish: dict[str, Any]) -> None:
    publish["fake"] = Fake(httpx.Response(403, json={"error": "not installed"}))
    res = _run(publish, "--upload-url", URL)
    assert res.exit_code == 1
    [comment] = publish["github"].comments
    assert "⚠️ Dashboard upload failed: the dashboard refused the upload (403" in comment
    assert "The verdict stands." in comment


def test_without_the_database_the_report_goes_up_alone(publish: dict[str, Any]) -> None:
    publish["db_down"] = True
    res = _run(publish, "--upload-url", URL)
    assert res.exit_code == 1
    body = json.loads(publish["fake"].requests[-1].content)
    assert body["runs"] == [] and body["report"]["verdict"]["verdict"] == "block"


def test_no_upload_url_means_no_upload(publish: dict[str, Any]) -> None:
    _run(publish)
    assert publish["fake"].requests == [] and publish["loaded"] == 0


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://host:99999999", "invalid port"),
        ("http://dashboard.example", "must be an https:// address"),
        ("https://user:hunter2@dashboard.example", "must not contain a user name"),
        ("javascript:alert(1)", "must be an https:// address"),
    ],
)
def test_bad_dashboard_urls_are_refused_without_echoing_them(url: str, expected: str) -> None:
    report, runs = _decision()
    up = upload_decision(
        url,
        report,
        runs,
        pr_number=7,
        head_sha=SHA,
        base_sha=None,
        run_url=None,
        client=Fake().client(),
        env=ENV,
    )
    assert not up.ok and expected in up.message
    assert "hunter2" not in up.message and "alert" not in up.message


def test_anything_unexpected_is_still_only_a_message() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("not an HTTPError subclass")

    report, runs = _decision()
    up = upload_decision(
        URL,
        report,
        runs,
        pr_number=7,
        head_sha=SHA,
        base_sha=None,
        run_url=None,
        client=httpx.Client(transport=httpx.MockTransport(boom)),
        env=ENV,
    )
    assert not up.ok and up.message == "the upload failed (InvalidURL)"


def test_a_dashboards_error_text_reaches_the_comment_only_when_plain() -> None:
    report, runs = _decision()
    for error, shown in [
        ("the AgentGate GitHub App isn't installed on this repository", True),
        ("[click me](https://evil.example) ![x](https://evil.example/p.png)", False),
    ]:
        fake = Fake(httpx.Response(403, json={"error": error}))
        up = upload_decision(
            URL,
            report,
            runs,
            pr_number=7,
            head_sha=SHA,
            base_sha=None,
            run_url=None,
            client=fake.client(),
            env=ENV,
        )
        assert (error in up.message) is shown and "(403" in up.message


def test_any_failure_loading_runs_still_uploads_the_report(
    publish: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(r: GateReport) -> list[RunData]:
        raise RuntimeError("anything at all")

    monkeypatch.setattr(cli, "load_upload_runs", broken)
    res = _run(publish, "--upload-url", URL, "--base-sha", "")
    assert res.exit_code == 1
    body = json.loads(publish["fake"].requests[-1].content)
    assert body["runs"] == [] and body["pull_request"]["base_sha"] is None
