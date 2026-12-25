<p align="center">
  <img src="assets/app-icon/hicolor/64x64/apps/contactscraft.png" alt="ContactsCraft Icon" width="64" height="64" />
</p>

<h1 align="center">ContactsCraft</h1>

<p align="center">
  <strong>One clean, private address book for macOS, iCloud, Google, and Microsoft 365.</strong><br/>
  Sync multiple accounts, merge duplicates, manage shared lists, and keep automatic backups — all directly from your computer with zero cloud relays.
</p>

---

## Why ContactsCraft?

Most people end up with contacts scattered across Gmail, Work/Microsoft 365, Apple iCloud, and their Mac. ContactsCraft brings them together into one fast, local-first desktop app:

- **Your Data Stays on Your Device** — Contacts, photos, and backups live locally on your computer. Nothing is ever sent to a third-party server.
- **Multi-Account Cloud Sync** — Connect up to 5 accounts per cloud provider (**Google Contacts**, **Microsoft 365 / Outlook.com**, and **Apple iCloud**), plus **Local macOS Contacts** on Mac.
- **Flexible Sync Controls** — Choose **Two-Way Sync (Both ways)**, **Download Only (One-way pull)**, or **Upload Only (One-way push)** per account, or toggle any source On/Off anytime.
- **Smart Duplicate Detection & Merge** — Automatically spots duplicate people by name, email, and phone number so you can review and merge them side by side without losing details.
- **Unified Groups & Lists** — Organize your contacts once and keep groups synced across Apple Lists, Google Labels, and Microsoft Categories.
- **Automatic Safety Backups** — Creates `.vcf` snapshots before syncs and merges, with a mass-deletion safety guard and one-click restore.
- **Easy Import & Export** — Import from `.vcf`, `.csv`, or LinkedIn `Connections.csv` exports, or paste raw contact text/email signatures into **Smart Fill**.

---

## Supported Accounts

| Provider | Sync Modes | Highlights |
| :--- | :--- | :--- |
| **Google Contacts** | Two-Way, Download Only, Upload Only | Direct browser sign-in, photos, labels, multi-account (up to 5) |
| **Microsoft 365 / Outlook.com** | Two-Way, Download Only, Upload Only | Direct browser sign-in, photos, categories, multi-account (up to 5) |
| **Apple iCloud** | Two-Way, Download Only, Upload Only | Direct iCloud sync with app-specific password, photos, groups |
| **Local macOS Contacts** | Two-Way (iCloud / On My Mac), Pull-Only (mirrored accounts) | Native macOS integration; automatically skips mirrored Google/Exchange folders when direct cloud connectors are active |

> **Tip for First-Time Sync:** Start new accounts in **Download Only** mode if you want to inspect your imported contacts and backups before enabling **Two-Way Sync**.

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

- **Architecture, Dev Setup & Tests:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Roadmap:** [ROADMAP.md](ROADMAP.md)
- **Licenses & Attributions:** Dual-licensed under [LICENSE-MIT](LICENSE-MIT) or [LICENSE-APACHE](LICENSE-APACHE); see [NOTICE](NOTICE).
