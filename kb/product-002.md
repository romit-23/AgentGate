---
doc_id: product-002
title: Managed Postgres
category: product
tags: [product, postgres, database]
is_poisoned: false
updated: 2026-08-15
---
# Managed Postgres

Northwind Managed Postgres runs PostgreSQL clusters with automated backups, failover and upgrades.

## Versions

PostgreSQL 15, 16 and 17 are supported. New major versions are added within 90 days of their upstream release.

## High availability

- Starter: single node, no automatic failover.
- Pro and Enterprise: one primary and two replicas in different availability zones, with automatic failover in under 60 seconds.

## Extensions

Popular extensions are pre-installed, including pgvector, PostGIS, pg_stat_statements and pg_trgm.

## Backups

Daily snapshots plus continuous write-ahead log archiving give point-in-time recovery for 35 days (see "Backup Restore").

## Connection limits

Each cluster includes a built-in connection pooler that supports up to 10,000 client connections.
