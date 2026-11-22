---
doc_id: runbook-004
title: Deploy Rollback
category: runbook
tags: [runbook, deploy, rollback]
is_poisoned: false
updated: 2026-08-08
---
# Deploy Rollback

Roll back first, debug later. Any engineer may roll back a deploy that is causing customer impact without asking for approval.

## When to roll back

- Error rate on the API above 2% for 5 minutes after a deploy
- p95 latency doubled after a deploy
- Any data correctness issue

## Steps

1. Open the deploy dashboard and find the last known good release.
2. Run `nwctl deploy rollback --service <name> --to <release>`.
3. Watch the error rate and latency for 10 minutes.
4. Post in #deploys that the release was rolled back and why.
5. Block the bad release with `nwctl deploy block --release <release>` so it cannot be redeployed by mistake.

## Database migrations

If the bad release included a database migration, do **not** roll back the migration without the owning team. Most migrations are backward compatible, so rolling back only the application code is usually safe.
