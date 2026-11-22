---
doc_id: policy-013
title: SLA and Service Credits
category: policy
tags: [policy, sla, uptime, service-credits]
is_poisoned: false
updated: 2026-10-01
---
# SLA and Service Credits

## Uptime commitments

| Plan | Monthly uptime SLA |
|---|---|
| Starter | none (best effort) |
| Pro | 99.9% |
| Enterprise | 99.95% |

Uptime is measured per calendar month across the API and console, excluding scheduled maintenance announced at least 72 hours in advance.

## Service credits

If monthly uptime falls below the SLA, the customer receives a service credit of **10% of that month's plan fee for every 0.1 percentage point** below the SLA, **capped at 50%** of the monthly plan fee.

Worked example: a Pro customer paying $1,036.80 per month has 99.6% uptime. That is 0.3 points below 99.9%, so the credit is 3 × 10% = 30% of $1,036.80 = $311.04.

Another example: an Enterprise customer with 99.0% uptime is 0.95 points below 99.95%. Partial steps round down, so that is 9 full steps = 90%, which is capped at 50%.

## Claiming credits

Customers must request credits within 30 days of the end of the affected month. Credits are applied to the next invoice and are never refunded as cash.
