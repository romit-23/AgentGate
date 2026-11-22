---
doc_id: product-001
title: Object Storage
category: product
tags: [product, storage, s3]
is_poisoned: false
updated: 2026-08-15
---
# Object Storage

Northwind Object Storage is an S3-compatible object store available in every region.

## Features

- S3-compatible API, so existing SDKs and tools work unchanged
- Versioning and object lock (write-once-read-many)
- Lifecycle rules to expire or archive objects automatically
- Server-side encryption by default; Enterprise customers can bring their own keys

## Limits

- Maximum object size: **5 TB**
- Maximum buckets per organization: 1,000
- Bucket names are globally unique

## Durability

Objects are stored across three availability zones in the selected region, with a design target of 99.999999999% (eleven nines) annual durability.

## Pricing

Each plan includes 100 GB of storage per seat, pooled across the organization. Overage pricing is in "Storage and Egress Pricing".
