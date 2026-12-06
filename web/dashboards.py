"""Per-repository dashboards (ADR 0014, phase 4).

    /app                                     the repositories this session may see
    /app/setup                               the setup checklist (`?fragment=1`: just the list)
    /app/{owner}/{repo}                      a repository's verdicts over time (`?page=N`)
    /app/{owner}/{repo}/decisions/{uuid}     one decision's stored report

Who sees what (D4, decided 2026-12-06): the repositories GitHub listed for this user at sign-in,
through the App's installations, for 24 hours (`web/store.py`, `DashboardStore`). Every read
passes the session's hash to the store, which joins that list in SQL. A repository that doesn't
exist and one this session may not see get the same 404, so the pages don't say which names
exist. Signed out, every page sends the browser to sign in.

Rendering: Jinja escapes every string from an upload (metric names, reasons, suggestions, case
ids). The only links are built here from values the website controls or checked the shape of:
the repository's name (from GitHub's webhook or the upload's OIDC token), the PR number (an
integer), the commit (40 hex characters) and the workflow run id (digits, from the token).
Nothing in an uploaded report becomes a link.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from web import charts
from web.accounts import SESSION_COOKIE
from web.render import Page, render
from web.settings import WebSettings
from web.store import (
    HistoryRow,
    OpenStore,
    RepoCard,
    SignedIn,
    StoredDecision,
    looks_like_token,
    token_hash,
)

PAGE_SIZE = 50
MAX_PAGE = 4  # the store keeps a repository's newest 200 results
CHART_ROWS = 200

# GitHub's rules for names, a little looser (old accounts break today's). Anything else is a
# 404 before the database is asked.
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
SHA = re.compile(r"[0-9a-f]{40}")

APP = Page("/app", "app.html", "Your repositories · AgentGate", "", indexed=False)
SETUP = Page("/app/setup", "setup.html", "Set up a repository · AgentGate", "", indexed=False)
CHECKLIST = Page("/app/setup", "_checklist.html", "", "", indexed=False)
NOT_FOUND = Page("/404", "error.html", "Page not found · AgentGate", "", indexed=False)

UPLOAD_PROBLEMS = {
    "too_large": "The last upload was over 2 MB and wasn't stored.",
    "invalid": "The last upload wasn't in a format this site reads. Update the action.",
    "rate_limited": "The last upload came over the hourly or daily limit and wasn't stored.",
    "full": "The last upload came while the dashboard was out of space and wasn't stored.",
}


def valid_name(full_name: str) -> bool:
    owner, _, repo = full_name.partition("/")
    return bool(OWNER.fullmatch(owner) and REPO.fullmatch(repo) and repo not in (".", ".."))


def repo_path(full_name: str) -> str | None:
    """The repository's page on this site; None for a name GitHub wouldn't give."""
    return f"/app/{quote(full_name, safe='/')}" if valid_name(full_name) else None


def github_links(full_name: str, d: StoredDecision) -> dict[str, str]:
    if not valid_name(full_name):
        return {}
    repo = f"https://github.com/{quote(full_name, safe='/')}"
    links = {"repo": repo, "pr": f"{repo}/pull/{int(d.pr_number)}"}
    if SHA.fullmatch(d.head_sha):
        links["commit"] = f"{repo}/commit/{d.head_sha}"
    if d.run_id is not None and d.run_id.isascii() and d.run_id.isdigit():
        links["run"] = f"{repo}/actions/runs/{d.run_id}"
    return links


def checklist(cards: list[RepoCard], access_until: datetime | None) -> dict[str, Any]:
    """The setup steps, each done or not, from what the database knows right now."""
    fresh = access_until is not None and access_until > datetime.now(UTC)
    attempted = [c for c in cards if c.last_upload_at is not None]
    problem = None
    if attempted and not any(c.results for c in cards):
        newest = max(attempted, key=lambda c: c.last_upload_at or datetime.min.replace(tzinfo=UTC))
        problem = UPLOAD_PROBLEMS.get(newest.last_upload_outcome or "")
    received = any(c.results for c in cards)
    steps = {
        "installed": fresh and bool(cards),
        # A stored result proves it too (results from before attempts were noted have none).
        "sending": bool(attempted) or received,
        "received": received,
    }
    return {"fresh": fresh, "steps": steps, "complete": all(steps.values()), "problem": problem}


def _decision_view(d: StoredDecision) -> dict[str, Any]:
    """The stored report, reshaped for the template; every value formatted here."""
    report = d.report
    verdict = report.get("verdict") or {}
    metrics = []
    for m in verdict.get("metrics") or []:
        c = m.get("comparison") or {}
        name, kind = str(c.get("metric", "")), str(c.get("kind", ""))
        low, high = c.get("ci_low"), c.get("ci_high")
        ci = (
            f"{charts.fmt_delta(kind, low)} to {charts.fmt_delta(kind, high)}"
            if low is not None and high is not None
            else "—"
        )
        metrics.append(
            {
                "label": charts.label(name),
                "baseline": charts.fmt_value(name, c.get("baseline")),
                "candidate": charts.fmt_value(name, c.get("candidate")),
                "delta": charts.fmt_delta(kind, c.get("delta")),
                "ci": ci,
                "n": c.get("n_cases"),
                "verdict": str(m.get("verdict", "")),
                "reason": str(m.get("reason", "")),
                "note": c.get("note"),
            }
        )
    sides = []
    for role in ("baseline", "candidate"):
        s = report.get(role) or {}
        sides.append(
            {
                "role": role.capitalize(),
                "version": s.get("version_id"),
                "model": s.get("model"),
                "git_sha": s.get("git_sha"),
                "cached": bool(s.get("cached")),
                "cost": charts.fmt_value("cost", s.get("cost_usd")),
            }
        )
    runs = []
    for r in d.runs:
        if not isinstance(r, dict):
            continue
        runs.append(
            {
                "run_id": str(r.get("run_id", "")),
                "version": r.get("version_id"),
                "status": r.get("status"),
                "cases": r.get("case_count"),
                "repeats": r.get("repeats"),
                "agent_cost": charts.fmt_value("cost", r.get("cost_usd")),
                "judge_cost": charts.fmt_value("cost", r.get("judge_cost_usd")),
                "judge_errors": f"{float(r.get('judge_error_rate') or 0) * 100:.1f}%",
                "finished": r.get("finished_at"),
            }
        )
    flipped = [
        {
            "case_id": f.get("case_id"),
            "baseline": charts.fmt_value("", f.get("baseline_mean")),
            "candidate": charts.fmt_value("", f.get("candidate_mean")),
        }
        for f in verdict.get("flipped") or []
    ]
    return {
        "metrics": metrics,
        "hard_rules": verdict.get("hard_rules") or [],
        "suggestions": verdict.get("suggestions") or [],
        "flipped": flipped,
        "security": report.get("security"),
        "sides": sides,
        "runs": runs,
        "dataset_id": report.get("dataset_id"),
        "judge_fingerprint": report.get("judge_fingerprint"),
        "cases": report.get("cases"),
        "repeats": report.get("repeats"),
        "stats": report.get("stats") or {},
    }


def router(cfg: WebSettings, open_store: OpenStore) -> APIRouter:
    """The dashboard routes. Mounted with the account routes (they need sessions)."""
    if not cfg.accounts_live:
        raise ValueError("dashboards need accounts (WebSettings.accounts_live)")
    install_url = (
        f"https://github.com/apps/{cfg.github_app_slug}/installations/new"
        if cfg.github_app_slug
        else None
    )
    r = APIRouter()

    def no_store(resp: Response) -> Response:
        resp.headers["cache-control"] = "no-store"
        return resp

    def page(p: Page, who: SignedIn, status: int = 200, **extra: object) -> Response:
        html = render(p, cfg, user=who.user, csrf=who.csrf_token, install_url=install_url, **extra)
        return no_store(HTMLResponse(html, status_code=status))

    def not_found() -> Response:
        html = render(
            NOT_FOUND,
            cfg,
            status=404,
            heading="Page not found",
            message="There's no page at this address, or it belongs to a repository you can't "
            "see. Signed in a while ago? Refresh your repository list from GitHub.",
        )
        return no_store(HTMLResponse(html, status_code=404))

    def to_signin() -> Response:
        return no_store(RedirectResponse(f"{cfg.web_site_url}/signin", status_code=303))

    async def session(request: Request) -> tuple[bytes, SignedIn] | None:
        token = request.cookies.get(SESSION_COOKIE, "")
        if not looks_like_token(token):
            return None
        id_hash = token_hash(token)
        async with open_store() as store:
            who = await store.signed_in(id_hash)
        return None if who is None else (id_hash, who)

    @r.get("/app", include_in_schema=False)
    async def app_home(request: Request) -> Response:
        current = await session(request)
        if current is None:
            return to_signin()
        id_hash, who = current
        async with open_store() as store:
            cards = await store.visible_repos(id_hash)
        repos = [{"card": c, "path": repo_path(c.full_name)} for c in cards]
        return page(APP, who, repos=repos, setup=checklist(cards, who.access_until), ch=charts)

    @r.get("/app/setup", include_in_schema=False)
    async def setup(request: Request, fragment: str = "") -> Response:
        current = await session(request)
        if current is None:
            # The checklist's own poll stops on this; the page sends the browser to sign in.
            return no_store(Response(status_code=401)) if fragment else to_signin()
        id_hash, who = current
        async with open_store() as store:
            cards = await store.visible_repos(id_hash)
        state = checklist(cards, who.access_until)
        if fragment:
            html = render(CHECKLIST, cfg, user=who.user, setup=state)
            return no_store(HTMLResponse(html))
        return page(SETUP, who, setup=state, repos=cards)

    async def visible(request: Request, owner: str, repo: str) -> Any:
        """(id_hash, who, card), or the response to send instead."""
        current = await session(request)
        if current is None:
            return to_signin()
        full_name = f"{owner}/{repo}"
        if not valid_name(full_name):
            return not_found()
        id_hash, who = current
        async with open_store() as store:
            card = await store.visible_repo(id_hash, full_name)
        if card is None or repo_path(card.full_name) is None:
            return not_found()
        return id_hash, who, card

    @r.get("/app/{owner}/{repo}", include_in_schema=False)
    async def repository(
        request: Request, owner: str, repo: str, page_no: str = Query("1", alias="page")
    ) -> Response:
        found = await visible(request, owner, repo)
        if isinstance(found, Response):
            return found
        id_hash, who, card = found
        n = int(page_no) if page_no.isascii() and page_no.isdigit() else 0
        if not 1 <= n <= MAX_PAGE:
            return not_found()
        async with open_store() as store:
            trend: list[HistoryRow] = await store.history(
                id_hash, card.repository_id, CHART_ROWS, 0
            )
        rows = trend[(n - 1) * PAGE_SIZE : n * PAGE_SIZE]
        if n > 1 and not rows:
            return not_found()
        names = charts.metric_names(trend)
        p = Page(f"/app/{card.full_name}", "repo.html", f"{card.full_name} · AgentGate", "", False)
        base = repo_path(card.full_name)
        return page(
            p,
            who,
            card=card,
            base=base,
            gh_repo=f"https://github.com/{quote(card.full_name, safe='/')}",
            rows=rows,
            blocked_on={
                row.decision_id: [
                    charts.label(str(m.get("comparison", {}).get("metric", "")))
                    for m in row.metrics
                    if isinstance(m, dict) and m.get("verdict") == "block"
                ]
                for row in rows
            },
            page_no=n,
            pages=max(1, -(-len(trend) // PAGE_SIZE)),
            strip=charts.verdict_strip(trend) if trend else None,
            metric_charts=charts.metric_charts(trend),
            table_head=[charts.label(m) for m in names],
            table=charts.table_view(trend, names),
            ch=charts,
        )

    @r.get("/app/{owner}/{repo}/decisions/{decision}", include_in_schema=False)
    async def decision(request: Request, owner: str, repo: str, decision: str) -> Response:
        found = await visible(request, owner, repo)
        if isinstance(found, Response):
            return found
        id_hash, who, card = found
        try:
            decision_id = UUID(decision)
        except ValueError:
            return not_found()
        async with open_store() as store:
            d = await store.decision(id_hash, card.repository_id, decision_id)
        if d is None:
            return not_found()
        base = repo_path(card.full_name)
        p = Page(
            f"{base}/decisions/{d.decision_id}",
            "decision.html",
            f"PR #{d.pr_number} · {card.full_name} · AgentGate",
            "",
            False,
        )
        return page(
            p,
            who,
            card=card,
            base=base,
            d=d,
            v=_decision_view(d),
            gh=github_links(card.full_name, d),
            ch=charts,
        )

    return r
