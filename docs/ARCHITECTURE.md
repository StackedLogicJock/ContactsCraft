# ContactsCraft — Architecture & Developer Guide

This document covers the internal architecture, local development setup, packaging, and testing for contributors.

## Architecture Overview

ContactsCraft runs locally on your machine with two main components (plus a unified desktop entry point for packaged builds):

- **`app/` (React 18 + TypeScript + Vite + Tailwind CSS):** Desktop-focused SPA (`base: './'`) providing the contacts table, inspector drawer, Sync Sources, Dashboard, Backups, and Activity views.
- **`bridge/` (Python 3.9+ / FastAPI + Uvicorn):** Local sync engine (`127.0.0.1:8765`), canonical contact/group store, E.164 phone normalization, Union-Find duplicate clustering + single-contact hygiene fixes + remote-duplicate tombstones on merge, loopback OAuth (PKCE) with read-only cloud counts, and automatic `.vcf` backup snapshots.
- **`bridge/desktop.py`:** Standalone launcher used by PyInstaller builds (`ContactsCraft.app`, `ContactsCraft.exe`, `contactscraft`). It serves `app/dist/` directly from FastAPI, loads optional `.env` defaults from `CONTACTSCRAFT_STATE_DIR` or the bundle (`sys._MEIPASS`), supports `--check` for bundle verification, and stores state in standard OS app-data directories (`CONTACTSCRAFT_STATE_DIR`).

## Local Persistence

When running from source, ContactsCraft stores canonical state, credentials (`0600` permissions), activity logs, avatar caches, and `.vcf` snapshots under `bridge/.state/` (gitignored). In packaged desktop builds, state is stored under:
- **macOS:** `~/Library/Application Support/ContactsCraft`
- **Windows:** `%LOCALAPPDATA%\ContactsCraft`
- **Linux:** `${XDG_DATA_HOME:-~/.local/share}/ContactsCraft`

---

## Development Setup

### Prerequisites
- **Python 3.9+**
- **Node.js 18+** and **npm**

### 1. Install Dependencies

```bash
python3 -m venv bridge/.venv
bridge/.venv/bin/pip install -r bridge/requirements.txt

cd app && npm install
cd ..

cp .env.example .env
```

Configure optional OAuth Client IDs in `.env` (gitignored) for Google or Microsoft 365 browser sign-in:

```dotenv
GOOGLE_CLIENT_ID=your-google-oauth-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-google-oauth-client-secret
M365_CLIENT_ID=your-microsoft-entra-application-client-id
M365_TENANT_ID=common
```

### 2. Run in Dev Mode

```bash
chmod +x start.sh
./start.sh
```

`start.sh` starts the local FastAPI backend on `http://127.0.0.1:8765` and the Vite UI on `http://localhost:5173`.

---

## Automated Tests

All tests in `bridge/tests/` use 100% synthetic contact data and isolated temporary directories:

```bash
# Backend unit & API pathway tests
bridge/.venv/bin/python -m unittest discover -s bridge/tests -v

# Frontend typecheck & production build
cd app && npm run build
```

---

## Packaging Standalone Builds

- **macOS (`.app` & `.dmg`):**
  ```bash
  ./packaging/macos/package.sh 0.1.0
  ./packaging/macos/verify.sh
  ./packaging/macos/dmg.sh 0.1.0
  ```
  *(Set `APPLE_SIGN_IDENTITY`, `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, and `APPLE_TEAM_ID` for Developer ID signing & Apple notarization; set `CONTACTSCRAFT_BUNDLE_ENV=1` to include `.env` OAuth defaults.)*
- **Windows (`ContactsCraft.exe` & `.zip`):**
  ```powershell
  ./packaging/windows/package.ps1 -Version 0.1.0
  ./packaging/windows/verify.ps1
  ```
- **Linux (`.tar.gz`):**
  ```bash
  ./packaging/linux/package.sh 0.1.0
  ./packaging/linux/verify.sh
  ```
