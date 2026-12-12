# Security Policy

## Reporting a vulnerability

Please do not open a public issue for security problems.

Preferred: use GitHub's private vulnerability reporting on this repository
(Security tab, "Report a vulnerability"). If that is unavailable, email
santoshpkatageri@gmail.com with a description, reproduction steps and the affected version or commit.

Please include no live credentials in the report. If you find a leaked token, report it so it can be rotated.

## Scope

HavCon can apply changes to Kubernetes clusters and open pull requests on GitOps repositories, so
reports about the approval policy (`HAVCON_PROD`), Slack signature verification, auto-heal blast-radius
limits and credential handling are especially welcome.

This is an early-stage project; there are no supported release lines yet and fixes land on `main`.
