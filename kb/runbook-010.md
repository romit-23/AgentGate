---
doc_id: runbook-010
title: Scaling the API Tier
category: runbook
tags: [runbook, scaling, api, capacity]
is_poisoned: false
updated: 2026-08-08
---
# Scaling the API Tier

The public API runs on an autoscaling group. Autoscaling targets **60% average CPU** and keeps between 12 and 120 instances per region.

## When to scale manually

- Autoscaling is not keeping up (CPU above 85% for 10 minutes)
- A large customer has announced a launch or migration
- Before planned high-traffic events

## Steps

1. Check current instance count and CPU on the capacity dashboard.
2. Raise the minimum with `nwctl api scale --region <region> --min <n>`.
3. Confirm new instances pass health checks (about 3 minutes).
4. Lower the minimum again after the event, within 48 hours, to avoid wasted spend.

## Limits

Requests above 120 instances in one region need approval from the infrastructure lead because of cloud provider quotas.
