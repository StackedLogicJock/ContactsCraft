<p align="center">
  <img src="assets/app-icon/hicolor/64x64/apps/contactscraft.png" alt="ContactsCraft Icon" width="64" height="64" />
</p>

<h1 align="center">ContactsCraft</h1>

<p align="center">
  <strong>Stop juggling scattered address books. Unify your contacts in one clean, private hub.</strong><br/>
  Free, open-source contact management &amp; sync for Google, Microsoft 365, Apple iCloud, and macOS — no subscriptions, no cloud relays, and no vendor lock-in.
</p>

<p align="center">
  <a href="https://github.com/StackedLogicJock/ContactsCraft/actions/workflows/ci.yml"><img src="https://github.com/StackedLogicJock/ContactsCraft/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="https://github.com/StackedLogicJock/ContactsCraft/releases/latest"><img src="https://img.shields.io/github/v/release/StackedLogicJock/ContactsCraft?display_name=tag&sort=semver" alt="Latest Release" /></a>
  <a href="LICENSE-MIT"><img src="https://img.shields.io/badge/license-MIT%20%2F%20Apache--2.0-blue" alt="License: MIT / Apache-2.0" /></a>
  <img src="https://img.shields.io/badge/platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux-slate" alt="Platforms: macOS, Windows, Linux" />
</p>

<p align="center">
  <a href="#getting-started"><strong>Download Desktop App</strong></a> &nbsp;&middot;&nbsp;
  <a href="#screenshots"><strong>Screenshots</strong></a> &nbsp;&middot;&nbsp;
  <a href="#why-free-open-source--local-first"><strong>Compare</strong></a> &nbsp;&middot;&nbsp;
  <a href="docs/USER_GUIDE.md"><strong>User Guide</strong></a>
</p>

<p align="center">
  <img src="docs/images/contactscraft-demo.gif" alt="ContactsCraft Walkthrough" width="880" />
</p>

---

## Your Whole Network, Unified &amp; Always in Sync

Most people have contacts fragmented across work email, personal Gmail, iCloud, and an old phone backup—with half-updated phone numbers, duplicate cards, and mismatched lists. **ContactsCraft** brings every account together into **one unified source of truth** right on your computer:

- **Unify Every Account into One Master List** — Bring together up to 5 accounts each from **Google Contacts**, **Microsoft 365 / Outlook.com**, and **Apple iCloud** (plus **Local macOS Contacts**) without switching tabs or losing track of where someone lives.
- **Keep Work &amp; Personal Strictly Separate** — Tag any mix of accounts and contacts as **Work**, **Personal**, or **Shared**, and scope syncs to specific **Groups &amp; Lists** so corporate directories never leak into personal address books (or vice versa).
- **Edit Once, Stay Updated Everywhere** — Update a phone number, job title, photo, or group once and let ContactsCraft keep your connected accounts in sync—with **Two-Way**, **Download Only**, or **Upload Only** control per account.
- **Preview Before You Sync &amp; 90-Day Trash** — Inspect exact creates, updates, and deletions per provider in the **Sync Dry-Run Preview** before committing changes, and recover deleted contacts for up to **90 days** in **Trash**.
- **Eliminate Duplicates &amp; Messy Formatting** — Automatically find exact and look-alike duplicates, preview merged results side-by-side, batch-merge exact matches in one click, and standardize phone numbers across your entire address book.
- **Never Lose a Contact Again** — Every sync, merge, and bulk edit is protected by automatic local `.vcf` snapshots, a mass-deletion safety guard, a field-level Activity diff timeline, and one-click restore.
- **100% Private by Design** — Unlike cloud contact services, ContactsCraft runs directly on your machine. Your contacts, photos, and backups never pass through third-party servers.

---

## Power-User Tools Included

- **Bulk Field Editing** — Select multiple contacts and batch-update Company, Title, Workspace Separation, Pin status, Groups, or Notes in one action—with an automatic `.vcf` backup saved before changes apply.
- **Menu Bar / System Tray &amp; Quiet Background Sync** — Keep ContactsCraft running quietly in your macOS Menu Bar or Windows/Linux System Tray with per-account scheduled background sync and one-click **Sync Now**.
- **Unified Groups &amp; Lists** — Organize your contacts once and keep groups synced across Apple Lists, Google Labels, and Microsoft Categories.
- **Smart Fill &amp; Guided Imports** — Paste raw email signatures or text into **Smart Fill** to extract fields, or import `.vcf`, `.csv`, and LinkedIn `Connections.csv` files.
- **Customizable Table &amp; Density** — Sortable/filterable/resizable columns, **Comfy** and **Compact** row spacing, A–Z jump bar, and saved **Smart Filters**.
- **Keyboard-First &amp; Themeable** — Instant search (`⌘K` / `/`), quick-create (`n`), and **Light / Dark / Auto** themes.

---

## Screenshots

| All Contacts & Inspector | Merge & Fix (Duplicates & Cleanup) |
| :---: | :---: |
| <img src="docs/images/contacts-workspace.png" alt="ContactsCraft Workspace & Inspector" width="430" /> | <img src="docs/images/merge-and-fix.png" alt="ContactsCraft Merge & Fix Modal" width="430" /> |

| Dashboard & Data Hygiene | Sync Sources |
| :---: | :---: |
| <img src="docs/images/dashboard.png" alt="ContactsCraft Dashboard" width="430" /> | <img src="docs/images/sync-sources.png" alt="ContactsCraft Sync Sources" width="430" /> |

---

## Supported Accounts

| Provider | Sync Modes | Highlights |
| :--- | :--- | :--- |
| **Google Contacts** | Two-Way, Download Only, Upload Only | Direct browser sign-in, photos, labels, multi-account (up to 5) |
| **Microsoft 365 / Outlook.com** | Two-Way, Download Only, Upload Only | Direct browser sign-in, photos, categories, multi-account (up to 5) |
| **Apple iCloud** | Two-Way, Download Only, Upload Only | Direct iCloud sync with app-specific password, photos, groups |
| **Local macOS Contacts** | Two-Way (iCloud / On My Mac), Pull-Only (mirrored accounts) | Native macOS integration; automatically skips mirrored Google/Exchange folders when direct cloud connectors are active |

> **Tip for First-Time Sync:** Start new accounts in **Download Only** mode if you want to inspect your imported contacts and backups before enabling **Two-Way Sync**.

> **Google & Microsoft 365 OAuth Note:** Shared public OAuth app verification is still in progress. In standalone builds, expand **Advanced: Custom OAuth App Config** when connecting Google or Microsoft 365 to enter your own Client ID (and Client Secret for Google), or place a `.env` file in your app data folder (`~/Library/Application Support/ContactsCraft/.env` on macOS).

---

## Why Free, Open-Source & Local-First?

Most multi-account contact sync tools and personal CRM apps lock basic features behind recurring SaaS subscriptions, upload your entire address book to third-party servers, or limit you to a single desktop OS. **ContactsCraft** gives you full control for free under `MIT` / `Apache-2.0`:

| Capability | ContactsCraft (Free & Open Source) | Typical Paid Contact SaaS / Desktop Tools |
| :--- | :--- | :--- |
| **Pricing & Licensing** | **100% Free** (`MIT OR Apache-2.0`), no subscriptions or feature paywalls | Recurring monthly/annual subscription or paid per-version license |
| **Data Privacy** | **Local-only** — contacts, photos, and `.vcf` backups stay on your machine | Often routed through or stored on vendor cloud servers |
| **Multi-Account Sync** | Up to **5 accounts each** for Google, Microsoft 365, and iCloud + Local macOS | Often capped on free tiers or locked to one platform |
| **Work / Personal Isolation &amp; Scoping** | **Included** — Work/Personal/Shared profiles &amp; per-account group scoping | Rarely supported; accounts often mix together |
| **Bulk Editing** | **Included** — Batch-edit Company, Title, Profile, Pin, Groups &amp; Notes with auto-backup | Often limited or missing on web/desktop clients |
| **Merge &amp; Fix** | **Included** — exact &amp; fuzzy matching, field-level preview, batch Merge All, hygiene cleanup | Often gated behind paid tiers or manual-only |
| **Dry-Run Preview &amp; Trash** | **Included** — Preview exact creates/updates/deletes before sync + **90-day Trash** | Rare; changes usually apply blindly |
| **Menu Bar / Tray Background Sync** | **Included** — Cross-platform Menu Bar / System Tray with scheduled background sync | Often paid or single-OS only |
| **Groups, Filters &amp; Views** | Unified Groups/Labels/Categories, Smart Filters, customizable columns, Comfy/Compact density | Varies; full customization usually requires paid plan |
| **Backups &amp; Audit Trail** | Automatic pre-sync/pre-merge/pre-bulk-edit `.vcf` snapshots, 1-click restore, field-level Activity diff timeline | Limited export or paid-tier undo history |
| **Platforms** | **macOS, Windows & Linux** desktop builds | Often macOS-only or web-only |
| **Cloud Enrichment / Mobile App** | **Not included by design** (no third-party scraping; phones update via iCloud/Google/M365 sync) | Often bundled on paid SaaS plans |

---

## Getting Started

### Download Desktop Installers (macOS, Windows & Linux)
No Python or Node.js setup required—download the latest release directly:

- [**Download Latest Release**](https://github.com/StackedLogicJock/ContactsCraft/releases/latest)
  - **macOS (`*-macos.dmg`):** Open the disk image, drag `ContactsCraft.app` to **Applications**, and grant **Contacts** permission when prompted.
  - **Windows (`*-windows.zip`):** Extract the zip and double-click `ContactsCraft.exe`.
  - **Linux (`*-linux.tar.gz`):** Extract the archive and run `./contactscraft`.

> **First-Time Launch Note:** **macOS** releases are signed and Apple-notarized with a Developer ID certificate. **Windows** builds are not yet signed with a paid Authenticode certificate—click **More info → Run anyway** if Windows SmartScreen prompts on first launch.

*(Developer? See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for running from source, running tests, and building installers.)*

---

## Project & Community

- **User Guide:** [docs/USER_GUIDE.md](docs/USER_GUIDE.md)
- **Architecture, Dev Setup & Tests:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Roadmap:** [ROADMAP.md](ROADMAP.md)
- **Licenses & Attributions:** Dual-licensed under [LICENSE-MIT](LICENSE-MIT) or [LICENSE-APACHE](LICENSE-APACHE); see [NOTICE](NOTICE).
