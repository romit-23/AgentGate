---
doc_id: product-007
title: API Rate Limits
category: product
tags: [product, api, rate-limits]
is_poisoned: false
updated: 2026-08-15
---
# API Rate Limits

The Northwind Cloud management API applies rate limits per organization.

| Plan | Requests per minute | Burst |
|---|---|---|
| Starter | 600 | 100 |
| Pro | 6,000 | 1,000 |
| Enterprise | 30,000 | 5,000 |

## Exceeding the limit

Requests over the limit receive HTTP **429 Too Many Requests** with a `Retry-After` header in seconds. Clients should retry with exponential backoff.

## Headers

Every response includes `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`.

## Raising limits

Enterprise customers can request a higher limit through their customer success manager. Increases are reviewed within 3 business days.
