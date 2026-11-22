---
doc_id: policy-011
title: Password and MFA Policy
category: policy
tags: [policy, security, passwords, mfa]
is_poisoned: false
updated: 2026-04-02
---
# Password and MFA Policy

## Passwords

- Minimum length: **14 characters**.
- Use the company password manager for every work account.
- Never reuse a work password on any other site.
- Passwords are not rotated on a schedule; they are changed immediately if a compromise is suspected.

## Multi-factor authentication

MFA is required on every company account. Hardware security keys are required for:

- Production cloud consoles
- The source code host
- The finance and payroll systems

SMS codes are not accepted as a second factor.

## Shared credentials

Shared credentials are only allowed for break-glass accounts. Break-glass credentials are stored in the vault and every use triggers an alert to the security team.

## Customer accounts

Customers on Pro and Enterprise can enforce MFA for all users in their organization from the IAM settings page.
