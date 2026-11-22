---
doc_id: runbook-001
title: Database Failover
category: runbook
tags: [runbook, postgres, failover, sev1]
is_poisoned: false
updated: 2026-07-18
---
# Database Failover

Use this runbook when the primary Postgres node of a managed cluster is unhealthy and automatic failover did not complete.

## Symptoms

- Writes failing with "read-only transaction" errors
- Replication lag alert above 60 seconds
- Primary health check failing for more than 2 minutes

## Steps

1. Declare an incident (SEV1 if more than one customer cluster is affected).
2. Confirm the primary is really down: check the node's health endpoint and the cloud provider console.
3. Pick the replica with the lowest replication lag.
4. Run `nwctl db promote --cluster <id> --replica <replica-id>`.
5. Update the cluster DNS record with `nwctl db dns-switch --cluster <id>`. DNS TTL is 30 seconds.
6. Verify writes succeed with the synthetic write probe.
7. Rebuild the failed node as a new replica.

## Expected duration

A manual failover should take under **10 minutes** from step 3 to step 6.
