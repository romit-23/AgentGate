---
doc_id: product-003
title: Functions
category: product
tags: [product, functions, serverless]
is_poisoned: false
updated: 2026-08-15
---
# Functions

Northwind Functions runs event-driven code without managing servers.

## Runtimes

Node.js 22, Python 3.12, Go 1.23 and container images up to 10 GB.

## Limits

| Limit | Value |
|---|---|
| Maximum execution time | 15 minutes |
| Maximum memory | 8 GB |
| Concurrent executions (Starter) | 100 |
| Concurrent executions (Pro) | 1,000 |
| Concurrent executions (Enterprise) | 10,000 |

## Triggers

HTTP requests, object storage events, Postgres change events, schedules (cron) and queue messages.

## Cold starts

Typical cold start time is under 300 ms for Node.js and Python. Pro and Enterprise customers can keep up to 10 warm instances per function at no extra charge.
