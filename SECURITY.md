# Security Policy

## Local-First Data & Credential Storage

ContactsCraft is designed as a strictly local-first application. It does not operate a hosted backend, proxy, or telemetry service.

- **Local Persistence (`0600`):** OAuth tokens, refresh tokens, provider account configurations, local SQLite contact databases, avatars, and automatic pre-sync `.vcf` backup snapshots are stored strictly on your local machine under `bridge/.state/`. Sensitive credential and token files are written with owner-only (`0600`) file permissions.
- **Direct Provider Communication:** When you connect macOS Contacts, iCloud (CardDAV), Google Contacts (People API), or Microsoft 365 (Microsoft Graph), the local FastAPI bridge communicates directly between `127.0.0.1` and those provider APIs using your own desktop OAuth credentials or local OS permissions.
- **Localhost Binding:** By default, the local bridge (`127.0.0.1:8765`) and frontend dev server bind to loopback addresses so they are not exposed to external network interfaces.

## Contributor & Issue Hygiene

Before opening a pull request, issue, or discussion, please verify that you are **not** sharing or committing any personal or sensitive files:

- Never commit `.env`, `.env.*`, `bridge/.env`, `bridge/credentials.json`, or `bridge/token.json`.
- Never commit anything inside `bridge/.state/` (SQLite databases, OAuth token caches, avatars, or `.vcf` backup snapshots).
- Never attach or commit `.vcf` exports, LinkedIn or provider `.csv` exports, or unredacted diagnostic logs (`*diagnostics*.txt`).
- Redact all OAuth client secrets (such as `GOCSPX-...`), access/refresh tokens, email addresses, phone numbers, and real contact names before pasting logs or error traces into GitHub issues.

## Reporting a Vulnerability

If you discover a security vulnerability in ContactsCraft (such as credential leakage, unsafe file permissions, localhost exposure, OAuth redirect/state flaws, or XSS/injection issues), **please do not report it in a public GitHub issue**.

Instead, report it privately using **GitHub Security Advisories** (**Security -> Advisories -> Report a vulnerability** on this repository).

Please include:

1. A clear description of the vulnerability and its potential impact.
2. Minimal steps to reproduce the issue (using synthetic or redacted data only).
3. Affected files, endpoints, or commit SHA (if known).
4. Any suggested remediation or mitigation, if you have one.

Reports will be acknowledged and triaged as promptly as possible. Once a fix is verified, details will be disclosed responsibly alongside the patched release.
