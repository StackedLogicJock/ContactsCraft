<p align="center">
  <img src="assets/app-icon/hicolor/64x64/apps/contactscraft.png" alt="ContactsCraft Icon" width="64" height="64" />
</p>

<h1 align="center">ContactsCraft</h1>

<p align="center">
  <strong>Local-first open-source contact manager, multi-provider sync bridge, deduplication workspace, and backup hub.</strong><br/>
  Built for Apple macOS Contacts / iCloud CardDAV, Google Contacts, and Microsoft 365 / Outlook.com — with zero cloud relays, zero CRM bloat, and zero telemetry.
</p>

> **Early Alpha / Preview**
>
> ContactsCraft is currently in early alpha and two-way cloud sync across providers is under active testing. Before enabling **Two-Way** writes on live accounts, we strongly recommend starting each provider in **One-Way Pull** mode to inspect your imported contacts and relying on ContactsCraft's automatic pre-sync `.vcf` backup snapshots (stored locally in `bridge/.state/` and manageable from the **Backups** view) so you can always roll back cleanly.

---

## Feature Overview

- **Multi-Provider Local-First Sync** — Connect **Apple macOS Contacts** (native local containers for On My Mac and iCloud, with automatic read-only/mirrored container filtering), **Apple iCloud (CardDAV)** (`contacts.icloud.com`), **Google Contacts** (`people.googleapis.com`), and **Microsoft 365 / Outlook.com** (`graph.microsoft.com`) with per-source **One-Way Pull**, **Two-Way**, or **One-Way Push** sync directions, per-provider dirty tracking, and per-contact error isolation.
- **Unified Groups & Lists** — Manage a single, clean **Groups & Lists** hierarchy synced across connected providers (Apple/macOS Lists, Google Labels, and Microsoft Categories) with zero CRM bloat.
- **Dense Workspace with Source & Column Filters** — Browse contacts in a sortable multi-column table or visual card layout with sidebar source filters, column-header source and field filters, A–Z jump scrubber, resizable detail inspector, Quick Parse drawer for raw signatures, `Cmd+K` / `Ctrl+K` command palette, and Light / Dark / Auto themes.
- **Duplicate Detection & Side-by-Side Merge** — Automatic E.164 phone normalization and Jaro-Winkler fuzzy matching surface duplicate clusters for side-by-side field inspection, non-destructive merging, and ignored-pair tracking.
- **Auth-Only Reconnect Alerts** — Surfaces expired, missing, or disconnected provider credentials directly in a top banner (ignoring transient per-contact sync errors) with one-click browser re-authentication.
- **Expandable Activity & Sync Diff Timeline** — Track pulls, pushes, merges, field edits, and backups in an expandable audit log showing field-level before/after diffs and quick links to affected contacts.
- **Guided LinkedIn `Connections.csv` Import & File Export** — Guided import modal specifically tailored for LinkedIn `Connections.csv` exports alongside standard `.csv` and `.vcf` import/export with automatic deduplication.
- **Photo Sync & Automatic Pre-Sync `.vcf` Snapshots** — Caches and syncs contact avatars locally (`bridge/.state/avatars/`) and writes automatic RFC vCard `.vcf` snapshots per provider (`macos`, `icloud`, `google`, `m365`, and `unified`) before sync, merge, or bulk operations, with **Restore Locally Only** or **Restore & Push to Cloud** recovery modes.
- **Secure `0600` Local Credential Persistence** — Stores OAuth tokens and provider credentials strictly locally inside `bridge/.state/` with owner-only `0600` file permissions and automatic refresh-token renewal across bridge restarts.

---

## Architecture

ContactsCraft runs entirely on your local machine as two lightweight components:

- **`bridge/` (Python 3.9+ / FastAPI)** — Local sync engine on `http://127.0.0.1:8765`, canonical contact and group store, E.164 normalization, Jaro-Winkler duplicate scoring, desktop loopback OAuth (PKCE) with automatic refresh-token renewal, field-level activity audit log, avatar cache, and per-provider `.vcf` backups under `bridge/.state/`.
- **`app/` (React / Vite / TypeScript / Tailwind CSS)** — Fast desktop-focused SPA (`base: './'`) for running via Vite or Craft Anything.

---

## Quick Start

### Prerequisites
- **Python 3.9+**
- **Node.js 18+** and **npm**

### 1. First-Time Setup

```bash
# Create Python virtual environment and install bridge dependencies
python3 -m venv bridge/.venv
bridge/.venv/bin/pip install -r bridge/requirements.txt

# Install frontend dependencies
cd app && npm install
cd ..

# Configure OAuth environment variables for Google / Microsoft browser sign-in
cp .env.example .env
```

Edit `.env` (gitignored) to supply your OAuth Client IDs as needed:

```dotenv
GOOGLE_CLIENT_ID=your-google-oauth-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-google-oauth-client-secret
MICROSOFT_CLIENT_ID=your-microsoft-entra-application-client-id
MICROSOFT_TENANT_ID=common
```

### 2. Launch ContactsCraft

```bash
chmod +x start.sh
./start.sh
```

`start.sh` launches the local Python sync bridge on `http://127.0.0.1:8765` and the Vite web UI on `http://localhost:5173`. Press `Ctrl+C` to stop both processes cleanly.

*(To run the bridge standalone: `bridge/.venv/bin/uvicorn bridge.server:app --host 127.0.0.1 --port 8765`.)*

### Local Workspace Mode (Offline / No Bridge)

When the local Python bridge (`http://127.0.0.1:8765`) is not running, the frontend opens in **Local Workspace** mode so you can explore filtering, Groups & Lists, Quick Parse, duplicate merging, LinkedIn/CSV/vCard imports, and exports locally without touching any external account. Starting the bridge switches the workspace back to **Live Bridge** mode automatically.

---

## Connecting Sync Providers

Open **Sync Sources** in the left sidebar and click **Add Source** (or one-click connect) to configure each provider.

### Apple macOS Contacts (Native Local Bridge)

1. Click **Connect macOS Contacts** in **Sync Sources** (no password required).
2. Grant macOS Contacts access when prompted. ContactsCraft pulls On My Mac, iCloud, Exchange, and Google containers mirrored in macOS Contacts and deduplicates them automatically with any active direct cloud connections.

### Apple iCloud (Direct CardDAV)

1. Sign in to [appleid.apple.com](https://appleid.apple.com) and go to **Sign-In and Security → App-Specific Passwords**.
2. Generate a new 16-character password labeled `ContactsCraft`.
3. In **Sync Sources → Apple iCloud (CardDAV)**, enter your Apple ID email and App-Specific Password.

### Google Contacts (Desktop Loopback OAuth)

1. Open [Google Cloud Console](https://console.cloud.google.com/), select or create a project, and enable the **Google People API**.
2. Under **APIs & Services → Credentials**, create an **OAuth 2.0 Client ID** with application type **Desktop app** (loopback `http://127.0.0.1` redirect URIs are supported automatically).
3. Add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` to `.env` (or enter them in **Sync Sources → Google Contacts → Config**).
4. Click **Sign in with Google** to authorize `https://www.googleapis.com/auth/contacts`. Refresh tokens are saved locally (`0600`) and renewed automatically.

### Microsoft 365 / Outlook.com (Desktop Loopback OAuth)

1. Open the [Microsoft Entra Admin Center / Azure Portal](https://portal.azure.com/) and create an **App registration** supporting personal Microsoft accounts and/or organizational accounts.
2. Under **Authentication**, add a **Mobile and desktop applications** redirect URI of `http://127.0.0.1` (and enable public client flows if required).
3. Under **API permissions**, add **Microsoft Graph → Delegated permissions → `Contacts.ReadWrite`**, `offline_access`, and `User.Read`.
4. Add `MICROSOFT_CLIENT_ID` and `MICROSOFT_TENANT_ID=common` to `.env` (or enter them in **Sync Sources → Microsoft 365 → Config**), then click **Sign in with Microsoft**.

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
- **Protected Local State:** Credentials, OAuth refresh tokens, contact caches, and `.vcf` snapshots stay strictly inside `bridge/.state/` (excluded by `.gitignore`, with `0600` token permissions).
- **No Analytics or Tracking:** ContactsCraft collects zero telemetry, zero crash reports, and zero usage data. See [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md) for details.

---

## License

Released under the [MIT License](LICENSE).
