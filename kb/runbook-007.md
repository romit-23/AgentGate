---
doc_id: runbook-007
title: Account Deletion
category: runbook
tags: [runbook, deletion, privacy, customers]
is_poisoned: false
updated: 2026-05-05
---
# Account Deletion

## Who can request deletion

Only an organization owner can request deletion of an organization. Requests from other users are rejected politely.

## Steps

1. Verify the requester is an organization owner and confirm the request in writing.
2. Cancel the subscription and issue any refund owed under the refund policy.
3. Schedule deletion with `nwctl org delete --org <id> --after 0d` for immediate deletion, or leave the default 30-day grace period.
4. Deletion removes databases, object storage, functions and backups.
5. Send the confirmation email from the support portal.

## Timeline

Deletion requests are completed within **14 days**. Backups expire within 35 days of the last backup, so deletion from backups is complete at most 35 days after the request.

## Exceptions

Invoices and billing records are kept for 7 years for tax reasons even after deletion.
