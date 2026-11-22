---
doc_id: runbook-008
title: DDoS Response
category: runbook
tags: [runbook, ddos, security, network]
is_poisoned: false
updated: 2026-07-02
---
# DDoS Response

## Detection

The edge network alerts when request volume to a single customer endpoint exceeds **10x its 7-day baseline** for 5 minutes.

## Steps

1. Declare an incident. SEV2 by default, SEV1 if the platform itself is affected.
2. Enable the "under attack" challenge mode for the targeted hostname with `nwctl edge shield --host <hostname>`.
3. Add rate limits for the abusive paths (default 100 requests per minute per IP).
4. If the attack targets the API, enable geo-blocking only with the customer's agreement.
5. Contact the upstream network provider if total traffic exceeds 200 Gbps.

## Customer communication

Tell affected customers that mitigation is active. Do not share attacker IP addresses publicly.

## After the attack

Keep shield mode on for 24 hours after traffic returns to normal, then disable it gradually.
