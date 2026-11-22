---
doc_id: runbook-011
title: Log Retention Purge
category: runbook
tags: [runbook, logs, retention, compliance]
is_poisoned: false
updated: 2026-05-05
---
# Log Retention Purge

Logs are deleted automatically according to the data retention policy. Use this runbook when the purge job fails or when a customer asks for early log deletion.

## Automatic purge

The `log-purge` job runs daily at 02:00 UTC and deletes log partitions older than their retention period.

## When the job fails

1. Check the job's last run status in the scheduler.
2. Look for lock timeouts on the logs database; they usually mean a long-running query is blocking the purge.
3. Re-run with `nwctl logs purge --dry-run` first, then without `--dry-run`.

## Early deletion for a customer

Audit logs are deleted early only when the request comes from an organization owner and legal has confirmed there is no legal hold on the account.

## Legal holds

Accounts under a legal hold are skipped by the purge job until legal releases the hold.
