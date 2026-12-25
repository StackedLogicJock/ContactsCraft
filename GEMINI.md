# ContactsCraft

Local-first contact manager, multi-provider sync bridge, deduplication workspace, and backup hub for macOS Contacts, iCloud (CardDAV), Google Contacts, and Microsoft 365 / Outlook.com.

## Architecture

- **Frontend (`app/`)**: React 18 + TypeScript + Vite 6 + Tailwind CSS SPA (`base: './'`).
  - Entry & state: `app/src/App.tsx`, `app/src/api.ts` (connects to `http://127.0.0.1:8765`), `app/src/localStore.ts` (`localStorage` fallback when the bridge is offline).
  - UI components live in `app/src/components/`.
- **Backend (`bridge/`)**: Python 3.9+ FastAPI + Uvicorn service (`bridge.server:app`) bound to `127.0.0.1:8765`.
  - Core modules: `bridge/server.py` (REST API), `bridge/sync_engine.py` (`HubSyncEngine`), `bridge/models.py` (Pydantic schemas), `bridge/dedupe.py` (E.164 + Jaro-Winkler matching), `bridge/backups.py` (`.vcf` snapshots), `bridge/oauth_flow.py` (loopback OAuth).
  - Provider adapters in `bridge/providers/`: `macos_contacts.py` (native `Contacts.framework` / `AddressBook.framework`), `icloud.py` (CardDAV), `google.py` (People API), `m365.py` (Microsoft Graph).
- **Persistence & Sync Layer (`bridge/.state/`)**:
  - ContactsCraft does **not** use an in-repo SQLite database; canonical contacts, groups, tombstones, and sync state are stored atomically in `bridge/.state/hub_state.json`.
  - Credentials/OAuth tokens (`credentials.json`, `token.json`, `m365_token_cache.json`), `activity_log.json`, `ignored_duplicates.json`, cached `avatars/` & `photos/`, and pre-sync/merge/import `.vcf` snapshots are also stored under `bridge/.state/`.

## Local Commands

- **Run full stack (bridge + UI)**: `./start.sh` (starts bridge on `http://127.0.0.1:8765` and Vite UI on `http://localhost:5173`)
- **Run backend standalone**: `bridge/.venv/bin/uvicorn bridge.server:app --host 127.0.0.1 --port 8765`
- **Frontend dev server**: `cd app && npm run dev`
- **Frontend typecheck & build**: `cd app && npm run build` (`tsc && vite build`)
- **Tests**: No automated test suite is currently configured in the repository.

## Safety Rules (Contact Data & Local Databases)

1. **Never modify, truncate, or delete local contact stores**: Do not edit or delete `bridge/.state/hub_state.json`, `.vcf` backup snapshots, or any local SQLite files (`*.db`, `*.sqlite*`, or macOS `~/Library/Application Support/AddressBook/*.abcddb`) directly via shell or scripts.
2. **Use official APIs/frameworks only**: Interact with macOS Contacts exclusively through `bridge/providers/macos_contacts.py` (`Contacts.framework` / `AddressBook.framework`), never by opening macOS AddressBook SQLite files directly.
3. **Preserve `bridge/.state/` and secrets**: Never read, print, commit, or overwrite `bridge/.state/credentials.json`, `token.json`, `m365_token_cache.json`, or `.env`.
4. **Backup before destructive sync/merge**: Keep `MASS_DELETE_THRESHOLD` guards and pre-sync/pre-merge `.vcf` snapshot creation in `bridge/backups.py` intact when modifying sync or merge logic.
