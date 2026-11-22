---
doc_id: runbook-015
title: Postmortem Template
category: runbook
tags: [runbook, postmortem, incidents, blameless]
is_poisoned: false
updated: 2026-06-12
---
# Postmortem Template

Postmortems are blameless. They describe what the system and process allowed, not who made a mistake. SEV1 and SEV2 postmortems are due within **5 business days**.

## Sections

1. **Summary:** two or three sentences.
2. **Impact:** customers affected, duration, SLA impact and service credits owed.
3. **Timeline:** key events in UTC, from first signal to resolution.
4. **Root cause:** the technical and organizational causes.
5. **What went well / what went poorly.**
6. **Action items:** each with an owner and a due date. Every action item is tracked as a ticket.

## Review

The postmortem is reviewed at the weekly reliability meeting. SEV1 postmortems are also published publicly on the status page after legal review.
