<p align="center">
  <img src="assets/app-icon/hicolor/64x64/apps/contactscraft.png" alt="ContactsCraft Icon" width="64" height="64" />
</p>

<h1 align="center">ContactsCraft</h1>

<p align="center">
  <strong>One clean, private address book for macOS, iCloud, Google, and Microsoft 365.</strong><br/>
  Sync multiple accounts, merge duplicates, manage shared lists, and keep automatic backups — all directly from your computer with zero cloud relays.
</p>

<p align="center">
  <img src="docs/images/contactscraft-demo.gif" alt="ContactsCraft Walkthrough" width="880" />
</p>

---

## Key Features

- **Your Data Stays on Your Device** — Contacts, photos, and backups live locally on your computer. Nothing is ever sent to a third-party server.
- **Multi-Account Cloud Sync** — Connect up to 5 accounts per cloud provider (**Google Contacts**, **Microsoft 365 / Outlook.com**, and **Apple iCloud**), plus **Local macOS Contacts** on Mac.
- **Flexible Sync Controls** — Choose **Two-Way Sync (Both ways)**, **Download Only (One-way pull)**, or **Upload Only (One-way push)** per account, or toggle any source On/Off anytime.
- **Smart Duplicate Detection & Side-by-Side Merge** — Automatically spots duplicate people by name, email, and phone number so you can review and merge them without losing details.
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

## Getting Started

### Desktop Builds (macOS, Windows & Linux)
Standalone packages are built automatically via GitHub Actions (no Python or Node.js setup required for end users):

- **macOS:** Download `ContactsCraft-macos-dmg`, drag `ContactsCraft.app` to Applications, and grant **Contacts** permission when prompted.
- **Windows:** Download `ContactsCraft-windows-zip`, extract, and double-click `ContactsCraft.exe`.
- **Linux:** Build or extract the Linux bundle and run `./contactscraft`.

*(Developer? See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for running from source, running tests, and building installers.)*

---

## Project & Community

- **User Guide:** [docs/USER_GUIDE.md](docs/USER_GUIDE.md)
- **Architecture, Dev Setup & Tests:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Roadmap:** [ROADMAP.md](ROADMAP.md)
- **Licenses & Attributions:** Dual-licensed under [LICENSE-MIT](LICENSE-MIT) or [LICENSE-APACHE](LICENSE-APACHE); see [NOTICE](NOTICE).
