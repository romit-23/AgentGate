---
doc_id: runbook-013
title: Status Page Updates
category: runbook
tags: [runbook, status-page, communication, incidents]
is_poisoned: false
updated: 2026-06-12
---
# Status Page Updates

The communications lead owns the status page during an incident.

## Cadence

- SEV1: update every **30 minutes**.
- SEV2: update every **60 minutes**.
- Post a final "resolved" update when customer impact ends, and link the public postmortem within 7 days for SEV1.

## Writing an update

- Say what customers are experiencing, not internal component names.
- Say what we are doing and when the next update will come.
- Never guess at a root cause or an ETA you are not confident in.

## Template

"We are investigating elevated error rates for API requests in the eu-west region. Some requests may fail. Our next update will be at 14:30 UTC."

## Components

The status page lists API, Console, Managed Postgres, Object Storage, Functions and CDN separately for each region.
