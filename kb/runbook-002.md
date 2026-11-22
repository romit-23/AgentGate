---
doc_id: runbook-002
title: TLS Certificate Rotation
category: runbook
tags: [runbook, tls, certificates, security]
is_poisoned: false
updated: 2026-04-30
---
# TLS Certificate Rotation

Public TLS certificates are issued automatically and renewed **30 days before expiry**. Use this runbook when automatic renewal fails.

## Alert

The `cert-expiry-14d` alert fires when any public certificate expires in fewer than 14 days.

## Steps

1. Find the failing certificate in the certificate dashboard.
2. Check the renewal job logs for DNS validation errors.
3. If the DNS challenge failed, confirm the `_acme-challenge` TXT record exists and retry with `nwctl certs renew --domain <domain>`.
4. If renewal still fails, issue a certificate manually from the backup certificate authority and upload it with `nwctl certs upload`.
5. Confirm the new expiry date with an external TLS checker.

## Internal certificates

Internal service certificates are rotated every 24 hours by the service mesh and do not need manual action.
