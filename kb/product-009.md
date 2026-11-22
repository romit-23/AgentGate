---
doc_id: product-009
title: Single Sign-On
category: product
tags: [product, sso, saml, oidc]
is_poisoned: false
updated: 2026-08-15
---
# Single Sign-On

Single sign-on lets customers manage access to Northwind Cloud from their own identity provider.

## Availability

SSO with SAML 2.0 and OIDC is included on the **Pro and Enterprise** plans. It is not available on Starter.

## Supported identity providers

Okta, Microsoft Entra ID, Google Workspace, OneLogin and any standards-compliant SAML or OIDC provider.

## SCIM provisioning

Enterprise customers can provision and deprovision users automatically with SCIM 2.0. Deprovisioned users lose access within 5 minutes.

## Enforcing SSO

Owners can require SSO for every user. When SSO is enforced, password sign-in is disabled except for one break-glass Owner account.
