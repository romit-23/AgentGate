---
doc_id: runbook-009
title: Backup Restore
category: runbook
tags: [runbook, backup, restore, postgres]
is_poisoned: false
updated: 2026-07-18
---
# Backup Restore

## Backup schedule

Managed Postgres clusters take a full snapshot every **24 hours** and stream write-ahead logs continuously, which allows point-in-time recovery to any second in the last **35 days**.

## Restoring for a customer

1. Confirm the request with an organization owner, including the target timestamp and time zone.
2. Restore into a **new** cluster with `nwctl db restore --cluster <id> --to "<timestamp>" --new-name <name>`. Never restore over the live cluster.
3. Share the new cluster's connection details with the customer.
4. The customer validates the data and switches their application over.

## Expected duration

Restore time is roughly 1 hour per 500 GB of data.

## Quarterly restore test

Every quarter the database team restores a random sample of 5 production backups to prove they are usable. Results are recorded in the reliability log.
