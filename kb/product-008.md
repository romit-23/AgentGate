---
doc_id: product-008
title: Audit Logs
category: product
tags: [product, audit-logs, compliance, security]
is_poisoned: false
updated: 2026-08-15
---
# Audit Logs

Audit logs record every administrative action in an organization: who did what, when, from which IP address, and the result.

## Retention by plan

- Starter: 7 days
- Pro: 90 days (extendable to 400 days with the extra audit log retention add-on)
- Enterprise: 400 days

## Access

Audit logs are visible to Owners and Admins in the console under Settings → Audit Logs, and can be queried through the API.

## Streaming

Pro and Enterprise customers can stream audit logs in real time to their own object storage bucket or to a SIEM over HTTPS.

## Immutability

Audit log entries cannot be edited or deleted by customers or by Northwind Cloud staff before their retention period ends.
