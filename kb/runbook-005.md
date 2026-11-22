---
doc_id: runbook-005
title: On-call Handoff
category: runbook
tags: [runbook, on-call, handoff]
is_poisoned: false
updated: 2026-06-12
---
# On-call Handoff

The rotation changes every Monday at 10:00 local time. The outgoing primary writes a handoff note before then.

## Handoff note template

- **Open incidents:** link, severity, current owner.
- **Noisy alerts:** which alerts fired repeatedly and whether a fix is planned.
- **Ongoing risks:** risky deploys, planned maintenance, customer escalations.
- **Things you did not finish:** with links.

## Live handoff

For any week with a SEV1 or SEV2, the outgoing and incoming primaries hold a 15-minute live handoff call.

## Pager check

The incoming primary sends a test page to themselves after the handoff to confirm the pager app works.
