<p align="center">
  <img src="assets/app-icon/hicolor/64x64/apps/contactscraft.png" alt="ContactsCraft Icon" width="64" height="64" />
</p>

<h1 align="center">ContactsCraft</h1>

<p align="center">
  <strong>Local-first personal contact manager, multi-provider sync bridge, deduplication workspace, and backup hub.</strong><br/>
  Built for Apple iCloud (CardDAV), Google People API, Microsoft Graph, and macOS Contacts — with zero cloud relays and zero telemetry.
</p>

---

## Feature Overview

- **List & Card Grid Views** — Browse contacts in a dense, sortable multi-column table or visual card layout with a resizable split detail inspector, A–Z jump scrubber, bulk tagging/merging, `Cmd+K` / `Ctrl+K` command palette, and Light / Dark / Auto themes.
- **Photo Sync** — Fetches, caches, and synchronizes contact profile photos locally (`bridge/.state/avatars/`) across connected address books, falling back cleanly to monogram avatars when no photo is present.
- **Apple iCloud (CardDAV)** — Direct HTTPS CardDAV integration (`contacts.icloud.com`) using an Apple App-Specific Password with automatic principal/address-book discovery and ETag optimistic concurrency checks (`HTTP 409`).
- **Google People API** — Connects via one-click loopback browser OAuth (PKCE) or manual refresh/access tokens (`people.googleapis.com`), supporting contacts, contact photos, and label/group synchronization.
- **Microsoft Graph** — Syncs Microsoft 365 and Outlook address books (`graph.microsoft.com`) with delegated `Contacts.ReadWrite` browser OAuth (PKCE) or manual token credentials.
- **Local `.vcf` Backups & Recovery** — Writes standard RFC vCard `.vcf` snapshots organized per provider (`icloud`, `google`, `m365`, `macos`, and `unified`) automatically before sync, merge, or bulk operations, with snapshot previews, **Restore Locally Only** or **Restore & Push to Cloud** modes, one-click Undo toasts, and `.csv` / `.vcf` export.
- **Smart Filters & Deduplication** — Built-in hygiene filters (*Pinned*, *Duplicates*, *Missing Phone*, *Missing Email*, *No Company*), custom rule-based Smart Filters, cloud & local Groups/Lists, E.164 phone normalization, Jaro-Winkler fuzzy duplicate detection with side-by-side merging, and a Quick Parse drawer for pasting raw signatures.

---

## Architecture

ContactsCraft runs entirely on your local machine as two lightweight components:

- **`bridge/` (Python 3.9+ / FastAPI)** — Local sync engine on `http://127.0.0.1:8765`, canonical contact store, avatar cache, E.164 normalization, Jaro-Winkler duplicate scoring, OAuth PKCE loopback helper, and per-provider `.vcf` snapshot management under `bridge/.state/`.
- **`app/` (React / Vite / TypeScript / Tailwind CSS)** — Fast desktop-focused workspace built as a static SPA (`base: './'`) for seamless execution via Vite or Craft Anything.

---

## Quick Start

### Option 1: Run Locally with `./start.sh`

#### Prerequisites
- **Python 3.9+**
- **Node.js 18+** and **npm**

#### 1. First-Time Setup

```bash
# Create Python virtual environment and install bridge dependencies
python3 -m venv bridge/.venv
bridge/.venv/bin/pip install -r bridge/requirements.txt

# Install frontend dependencies
cd app && npm install
cd ..

# Optional: configure OAuth client IDs for Google / Microsoft 365 browser sign-in
cp .env.example .env
```

#### 2. Launch ContactsCraft

```bash
chmod +x start.sh
./start.sh
```

`start.sh` starts the local Python sync bridge on `http://127.0.0.1:8765` and the Vite web UI on `http://localhost:5173`. Press `Ctrl+C` to stop both processes cleanly.

*(You can also run the bridge standalone with `bridge/.venv/bin/uvicorn bridge.server:app --host 127.0.0.1 --port 8765`.)*

### Option 2: Open in Craft Anything

ContactsCraft includes a valid `craft.json` manifest and uses Craft Anything's `app/` React + TypeScript (Vite) layout with relative static asset paths (`base: './'`):

1. Clone or download this repository into your Craft Anything projects folder (e.g., `~/Documents/Craft Anything/ContactsCraft`) or add its parent directory in Craft Anything settings.
2. Open **Craft Anything** — it automatically detects `ContactsCraft`, builds `app/dist`, and serves the desktop UI.
3. To enable live provider syncing alongside Craft Anything, start the local Python bridge in a terminal (`bridge/.venv/bin/uvicorn bridge.server:app --host 127.0.0.1 --port 8765`).

---

## Demo Mode

No setup is required to try ContactsCraft:

- When the local Python bridge (`http://127.0.0.1:8765`) is not running, the frontend automatically detects offline status, displays a **Demo Mode** indicator in the header bar, and loads a realistic in-browser sample dataset.
- In Demo Mode you can safely test searching, sorting, Smart Filters, Groups/Lists, editing contacts, Quick Parse, fuzzy duplicate merging, `.vcf` backup previews/restores, and CSV/vCard exports — nothing touches any real account or network service.
- Starting the local bridge automatically switches the workspace to **Live Bridge** mode.

---

## Connecting Sync Providers

Open **Sync Sources** in the left sidebar and click **Add Source** to configure any provider. Every provider supports **Two-Way**, **One-Way Pull**, or **One-Way Push** sync directions and a built-in connection test before saving.

### Apple iCloud (CardDAV)

1. Sign in to [appleid.apple.com](https://appleid.apple.com) and go to **Sign-In and Security → App-Specific Passwords**.
2. Generate a new 16-character password labeled `ContactsCraft`.
3. In ContactsCraft, select **Apple iCloud (CardDAV)** and enter your Apple ID email and App-Specific Password.

### Google Contacts (Google People API)

1. Open [Google Cloud Console](https://console.cloud.google.com/), create or select a project, and enable the **Google People API**.
2. Create an **OAuth 2.0 Client ID** (Desktop application) and set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env` (see `.env.example`), or paste them under **Advanced / Manual Credentials**.
3. Click **Sign in with Browser** in **Sync Sources → Google Contacts** to complete loopback OAuth (`https://www.googleapis.com/auth/contacts`).

### Microsoft 365 / Outlook (Microsoft Graph)

1. Open the [Microsoft Entra / Azure Portal](https://portal.azure.com/) and create an **App registration** with a mobile/desktop loopback redirect URI (`http://127.0.0.1`).
2. Add **Microsoft Graph → Delegated permissions → `Contacts.ReadWrite`** (plus `offline_access` and `User.Read`).
3. Set `M365_CLIENT_ID` in `.env` (see `.env.example`) or enter it in the UI, then click **Sign in with Browser**.

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Cmd+K` / `Ctrl+K` | Open Command Palette (search contacts & run workspace commands) |
| `/` | Focus the header search bar |
| `N` | Create a new contact |
| `S` | Sync all connected providers |
| `↑` / `↓` | Navigate through the visible contact list |
| `Esc` | Close active modal or command palette |

---

## Zero-Telemetry Privacy Guarantee

- **100% Local Execution:** Both the Python sync bridge and web interface bind exclusively to loopback (`127.0.0.1` / `localhost`).
- **Direct Provider Connections Only:** Network requests go strictly between your machine and the official provider endpoints you configure (`contacts.icloud.com`, `people.googleapis.com`, `graph.microsoft.com`).
- **No Analytics or Tracking:** ContactsCraft collects zero telemetry, zero crash reports, and zero usage data. See [PRIVACY.md](PRIVACY.md) for details.

---

## License

Released under the [MIT License](LICENSE).
