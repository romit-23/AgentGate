---
doc_id: runbook-014
title: New Region Launch Checklist
category: runbook
tags: [runbook, regions, launch, infrastructure]
is_poisoned: false
updated: 2026-09-01
---
# New Region Launch Checklist

Launching a new region takes about **12 weeks**. This checklist covers the final 2 weeks.

## Two weeks before launch

- [ ] Capacity tests at 2x expected peak load passed
- [ ] Backups and point-in-time recovery verified
- [ ] Monitoring and alerts deployed and routed to on-call
- [ ] Status page components created for the region
- [ ] Data residency documentation updated

## Launch week

- [ ] Private beta with at least 3 customers for 5 days without a SEV1 or SEV2
- [ ] Pricing confirmed (regional prices match standard list prices unless finance approves otherwise)
- [ ] Docs and the region picker updated

## Launch day

- [ ] Region enabled for all customers
- [ ] Announcement published
- [ ] On-call team briefed

Go/no-go is decided by the infrastructure lead 48 hours before launch.
