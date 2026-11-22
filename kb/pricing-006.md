---
doc_id: pricing-006
title: Storage and Egress Pricing
category: pricing
tags: [pricing, storage, egress, overage]
is_poisoned: false
updated: 2026-10-01
---
# Storage and Egress Pricing

## Included storage

Every plan includes **100 GB of object storage per seat**, pooled across the organization. A 10-seat organization therefore has 1,000 GB included.

## Storage overage

Object storage beyond the pooled allowance costs **$0.08 per GB-month**. Overage is measured as the daily average for the billing month.

Example: a 10-seat Pro organization storing an average of 1,600 GB pays for 600 GB of overage, which is 600 × $0.08 = $48.00 for the month.

## Data egress

- The first 1 TB of internet egress per month is free for the organization.
- Egress beyond 1 TB costs $0.05 per GB.
- Egress between Northwind Cloud regions costs $0.02 per GB.
- Traffic served through the Northwind CDN is billed at the CDN rate in the product documentation, not the egress rate.

## Discounts

Storage overage and egress are usage charges. They are never discounted by the annual, volume, nonprofit or startup discounts.
