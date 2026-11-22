---
doc_id: runbook-012
title: Secret Rotation
category: runbook
tags: [runbook, secrets, security, credentials]
is_poisoned: false
updated: 2026-04-02
---
# Secret Rotation

## Schedule

- Database passwords: rotated every **90 days** automatically.
- Third-party API keys: rotated every **180 days**.
- Any secret: rotated **immediately** if it may have been exposed (for example pasted in chat or committed to a repository).

## Emergency rotation

1. Declare a security incident.
2. Revoke the exposed secret at the provider first, so it stops working.
3. Generate a new secret and store it in the vault with `nwctl vault put <path>`.
4. Restart or redeploy services that read the secret.
5. Search logs for any use of the old secret after the exposure time.

## Rules

Secrets live only in the vault. They must never appear in source code, tickets, chat, email or documentation.
