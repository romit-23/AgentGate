---
doc_id: runbook-003
title: Incident Response
category: runbook
tags: [runbook, incidents, response, roles]
is_poisoned: false
updated: 2026-06-12
---
# Incident Response

## Roles

- **Incident commander (IC):** owns the incident, makes decisions, assigns work. Usually the primary on-call.
- **Communications lead:** updates the status page and customer channels.
- **Subject matter experts:** investigate and fix.

## First 15 minutes

1. Declare the incident with `/incident` and set a severity (see "Incident Severity Levels").
2. The IC opens a video bridge and posts the link in the incident channel.
3. For SEV1 and SEV2, the communications lead posts an initial status page update within **15 minutes**.
4. Page additional teams as needed through the escalation contacts list.

## During the incident

- Keep a running timeline in the incident channel.
- Prefer mitigation (rollback, failover, feature flag off) over root-cause fixes.

## Closing

The IC closes the incident when customer impact has ended, then schedules the postmortem.
