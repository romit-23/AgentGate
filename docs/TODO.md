# TODO

Deferred items. Each one names where it came from. Pick them up when they matter; none blocks the current milestone.

## From the Milestone 1 review (`.claude/PRPs/reviews/m1-foundation-review.md`)

- **L3: FTS OR-rewrite touches `&` inside lexemes** (`agents/research_assistant/kb/search.py`). `'a.com/x&y'` becomes `'a.com/x|y'`. The query is still a valid tsquery, just with a slightly wrong lexeme. Fix: build the OR from `tsvector_to_array`/lexemes in SQL instead of text replacement.
- **L4: Extra round-trip per search** for the empty-tsquery check. Fold it into `_FTS_SQL` (`WHERE q.query <> ''::tsquery`).
- **L7: No document/query `task_type`** for Gemini embeddings. Check LiteLLM support for `gemini-embedding-2`, then measure retrieval recall before/after in M3.
- **L8: `_hard_split` collapses newlines** inside very large paragraphs (affects code blocks/lists). Not hit by the current KB (max doc fits in 2 chunks).
- **L11: `print()` in `db.py` CLI** vs `typer.echo` in the ingest CLI. Cosmetic.

## Found during the review fixes

- **Base image CVEs:** the IDE scanner reports 8 high-severity vulnerabilities in `python:3.12-slim`. Before the Fly.io deploy (M8), pin a patched digest or evaluate a distroless/chainguard Python base, and add an image scan to CI.

## From Milestone 2 (reference agent)

- **Conversation history is never truncated.** Long sessions grow the prompt every turn (the per-run token budget still caps cost). Add a window or summary if sessions get long.
- **Rate limiter is per process and keys on `request.client.host`.** Behind the Fly.io proxy (M8) every request comes from the proxy IP: read `Fly-Client-IP` / `X-Forwarded-For` from the trusted proxy only. uvicorn already honours `X-Forwarded-For` from peers listed in `FORWARDED_ALLOW_IPS` (default `127.0.0.1`), so the M8 fix is setting that env var to Fly's proxy range, or keying on `Fly-Client-IP`. (Also raised as MEDIUM in the M2 review; deferred to the deploy milestone.) With several app instances, the limit is per instance.
- **One shared API key.** Anyone holding `AGENTGATE_API_KEY` can approve any session's pending email. Fine for a single-admin demo; per-user keys or signed approval tokens would be needed for real users.
- **Per-session locks are in-process.** Two app instances could race on one session. Use a Postgres advisory lock keyed by session if we ever run more than one instance.
- **Approval is all-or-none per turn** when the model drafts several emails at once.
- **Gemini call hangs (seen 2026-11-23 with `gemini-3.5-flash-lite`).** About 1 in 4 calls hung until the timeout, and once all 3 attempts in a row hung. Each LLM attempt is now capped at 10 s with 2 retries (`llm.py`), but a run can still end in `timeout` when the provider stalls repeatedly. **For M3/M4:** count provider failures (`llm_error`, `timeout`) as infra errors and retry or exclude those cases. Don't score them as quality regressions, or the gate will block PRs on provider noise. Track the infra-error rate per run in the report.
- **Post-approval answer can misstate what happened** (seen live 2026-11-24): after an approved send, Gemini answered "the email has been submitted for approval" although the tool result said "Email sent". Cover this with the approval-required golden cases in M3 (answer must confirm the send), then fix in `prompts/system.md` as a measured prompt change.
