<p align="center">
  <img src="assets/app-icon/hicolor/64x64/apps/contactscraft.png" alt="ContactsCraft Icon" width="64" height="64" />
</p>

<h1 align="center">ContactsCraft</h1>

<p align="center">
  <strong>One clean, free, open-source address book for macOS, iCloud, Google, and Microsoft 365.</strong><br/>
  No subscriptions, no cloud relays, and no vendor lock-in — sync multiple accounts, merge duplicates, manage shared lists, and keep automatic backups directly on your own computer.
</p>

<p align="center">
  <img src="docs/images/contactscraft-demo.gif" alt="ContactsCraft Walkthrough" width="880" />
</p>

---

## Key Features

- **Your Data Stays on Your Device** — Contacts, photos, and backups live locally on your computer. Nothing is ever sent to a third-party server.
- **Multi-Account Cloud Sync** — Connect up to 5 accounts per cloud provider (**Google Contacts**, **Microsoft 365 / Outlook.com**, and **Apple iCloud**), plus **Local macOS Contacts** on Mac.
- **Flexible Sync Controls** — Choose **Two-Way Sync (Both ways)**, **Download Only (One-way pull)**, or **Upload Only (One-way push)** per account, or toggle any source On/Off anytime.
- **Smart Merge & Fix Workspace** — Detects exact and fuzzy duplicates, lets you pick the Primary contact and winning Name/Company/Title with a live preview, batch-merges exact matches in one click, and cleans up repeated fields or unformatted phone numbers.
- **Unified Groups & Lists** — Organize your contacts once and keep groups synced across Apple Lists, Google Labels, and Microsoft Categories.
- **Smart Fill & Guided Imports** — Paste raw email signatures or text into **Smart Fill** to extract fields, or import `.vcf`, `.csv`, and LinkedIn `Connections.csv` files.
- **Automatic Safety Backups** — Creates `.vcf` snapshots before syncs and merges, with a mass-deletion safety guard and one-click restore.
- **Keyboard-First Workspace** — Fast search (`⌘K` / `/`), A–Z jump bar, customizable columns, smart filters, and Light / Dark / Auto themes.

---

## Screenshots

| All Contacts & Inspector | Dashboard & Data Hygiene | Sync Sources |
| :---: | :---: | :---: |
| <img src="docs/images/contacts-workspace.png" alt="ContactsCraft Workspace & Inspector" width="290" /> | <img src="docs/images/dashboard.png" alt="ContactsCraft Dashboard" width="290" /> | <img src="docs/images/sync-sources.png" alt="ContactsCraft Sync Sources" width="290" /> |

---

## Supported Accounts

| Provider | Sync Modes | Highlights |
| :--- | :--- | :--- |
| **Google Contacts** | Two-Way, Download Only, Upload Only | Direct browser sign-in, photos, labels, multi-account (up to 5) |
| **Microsoft 365 / Outlook.com** | Two-Way, Download Only, Upload Only | Direct browser sign-in, photos, categories, multi-account (up to 5) |
| **Apple iCloud** | Two-Way, Download Only, Upload Only | Direct iCloud sync with app-specific password, photos, groups |
| **Local macOS Contacts** | Two-Way (iCloud / On My Mac), Pull-Only (mirrored accounts) | Native macOS integration; automatically skips mirrored Google/Exchange folders when direct cloud connectors are active |

> **Tip for First-Time Sync:** Start new accounts in **Download Only** mode if you want to inspect your imported contacts and backups before enabling **Two-Way Sync**.

> **Google Contacts Note:** Public Google OAuth app verification is currently in progress. Until Google completes verification, you may see an *"App isn't verified"* warning during browser sign-in unless you configure your own Google Cloud OAuth Client ID/Secret in **Advanced Config** or are added as a test user.

---

## Why Free, Open-Source & Local-First?

Most multi-account contact sync tools and personal CRM apps lock basic features behind recurring SaaS subscriptions, upload your entire address book to third-party servers, or limit you to a single desktop OS. **ContactsCraft** gives you full control for free under `MIT` / `Apache-2.0`:

| Capability | ContactsCraft (Free & Open Source) | Typical Paid Contact SaaS / Desktop Tools |
| :--- | :--- | :--- |
| **Pricing & Licensing** | **100% Free** (`MIT OR Apache-2.0`), no subscriptions or feature paywalls | Recurring monthly/annual subscription or paid per-version license |
| **Data Privacy** | **Local-only** — contacts, photos, and `.vcf` backups stay on your machine | Often routed through or stored on vendor cloud servers |
| **Multi-Account Sync** | Up to **5 accounts each** for Google, Microsoft 365, and iCloud + Local macOS | Often capped on free tiers or locked to one platform |
| **Merge & Fix** | **Included** — exact & fuzzy matching, field-level preview, batch Merge All, hygiene cleanup | Often gated behind paid tiers or manual-only |
| **Groups, Filters & Views** | Unified Groups/Labels/Categories, Smart Filters, customizable columns, Comfy/Compact density | Varies; full customization usually requires paid plan |
| **Backups & Audit Trail** | Automatic pre-sync/pre-merge `.vcf` snapshots, 1-click restore, field-level Activity diff timeline | Limited export or paid-tier undo history |
| **Platforms** | **macOS, Windows & Linux** desktop builds | Often macOS-only or web-only |
| **Cloud Enrichment / Mobile App** | **Not included by design** (no third-party scraping; phones update via iCloud/Google/M365 sync) | Often bundled on paid SaaS plans |

---

## Getting Started

### Download Desktop Installers (macOS, Windows & Linux)
No Python or Node.js setup required—grab the latest build directly:

- **GitHub Releases (Recommended):** [**Download Latest Release**](https://github.com/StackedLogicJock/ContactsCraft/releases/latest)
  - **macOS:** `ContactsCraft-0.1.0-macos.dmg` — open, drag `ContactsCraft.app` to Applications, and grant **Contacts** permission when prompted.
  - **Windows:** `ContactsCraft-0.1.0-windows.zip` — extract and double-click `ContactsCraft.exe`.
  - **Linux:** `ContactsCraft-0.1.0-linux.tar.gz` — extract and run `./contactscraft`.
- **Latest Development Builds:** Download artifacts from the latest passing run on [**GitHub Actions CI**](https://github.com/StackedLogicJock/ContactsCraft/actions/workflows/ci.yml).

*(Developer? See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for running from source, running tests, and building installers.)*

---

## Project & Community

- **User Guide:** [docs/USER_GUIDE.md](docs/USER_GUIDE.md)
- **Architecture, Dev Setup & Tests:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Roadmap:** [ROADMAP.md](ROADMAP.md)
- **Licenses & Attributions:** Dual-licensed under [LICENSE-MIT](LICENSE-MIT) or [LICENSE-APACHE](LICENSE-APACHE); see [NOTICE](NOTICE).
