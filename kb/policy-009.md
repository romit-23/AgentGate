---
doc_id: policy-009
title: Incident Severity Levels
category: policy
tags: [policy, incidents, severity, on-call]
is_poisoned: false
updated: 2026-06-12
---
# Incident Severity Levels

Every production incident is assigned a severity when it is declared. The incident commander can raise or lower it as facts change.

| Severity | Definition | Response target | Updates |
|---|---|---|---|
| SEV1 | Full outage or data loss affecting many customers | Page immediately; responder on the bridge within 15 minutes | Status page every 30 minutes |
| SEV2 | Major feature degraded for many customers, or full outage for one Enterprise customer | Responder within 30 minutes | Status page every 60 minutes |
| SEV3 | Minor degradation with a workaround | Next business day | As needed |
| SEV4 | Cosmetic issue, no customer impact | Normal backlog | None |

## Required follow-up

- SEV1 and SEV2 require a written postmortem within **5 business days** (see "Postmortem Template").
- SEV1 incidents must be reviewed at the weekly reliability meeting.

## Declaring an incident

Anyone can declare an incident with the `/incident` command in Slack. When in doubt, declare and downgrade later.
