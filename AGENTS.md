# ContactsCraft — Community Rules & Architecture Invariants

This repository follows the Craft community repository conventions (dual-licensed under `LICENSE-MIT` or `LICENSE-APACHE`; see `NOTICE` for attributions and trademark notice).

The key words MUST, MUST NOT, SHOULD, SHOULD NOT, and MAY are used as in RFC 2119 and RFC 8174.

## General Repository Rules

1. **Operator & Safety:** Never run destructive commands, reveal secrets/personal contact data, or commit credentials (`bridge/.state/`, `credentials.json`, `token.json`, `m365_token_cache.json`, `.env`).
2. **PR Scope:** Keep edits minimal and focused on one task or issue; summarize exact file diffs after each task.
3. **Synthetic Test Data:** All automated tests (`bridge/tests/`) MUST use 100% synthetic/fake contact data and isolated temporary directories—never read or mutate live user contacts or `bridge/.state/`.
4. **Honest Reporting:** Never present unsupported, partial, or placeholder behavior as success.

## This repository

ContactsCraft currently ships as a **React + TypeScript SPA (`app/`)** paired with a **Python FastAPI local bridge (`bridge/`)** (an intentional stack exception while desktop packaging and potential future native Rust/Craft-lib alignment are evaluated; see `ROADMAP.md`).

### 1. Product & Naming Constraints
- ContactsCraft is a local-first, open-source contact management and multi-provider sync tool (`Local macOS Contacts`, `Apple iCloud CardDAV`, `Google Contacts`, `Microsoft 365`).
- Never mention commercial contact manager brand names anywhere in code, comments, UI copy, or documentation.

### 2. Stack, Verification & Change Discipline
- **Backend (`bridge/`):** Python + FastAPI + atomic JSON state (`bridge/.state/hub_state.json`). Always use `bridge/.venv/bin/python` for imports, scripts, and tests:
  - `bridge/.venv/bin/python -c "import bridge.server, bridge.sync_engine, bridge.providers.macos_contacts"`
  - `bridge/.venv/bin/python -m unittest discover -s bridge/tests -v`
- **Frontend (`app/`):** React + TypeScript + Vite. Verify UI changes with `cd app && npm run build`.
- **Change Discipline:** Inspect logs and root causes before modifying sync logic, keep edits minimal, and summarize exact file diffs after each task.
- **Single-Flight Sync:** Keep sync execution guarded by a single-flight lock so browser refreshes or concurrent triggers cannot overlap provider runs.

### 3. Sync Engine & Provider Invariants
- **3-Way Baseline State (`links`):** Never overwrite local fields during `pull()` when a remote record's `etag` or normalized `content_hash` matches the stored `ProviderLink` baseline. Always persist updated `last_synced_hash` and `last_synced_avatar_hash` immediately after `push()` succeeds.
- **Google People API (`bridge/providers/google.py`):**
  - Extract ETags from `metadata.sources` where `type == "CONTACT"` (ignore `PROFILE` sources).
  - Deduplicate `batchUpdateContacts` payloads by `resourceName`.
  - Check HTTP status on `POST https://people.googleapis.com/v1/people:batchDeleteContacts` (`{"resourceNames": [...]}`) and log non-2xx responses as errors.
  - Never call `batchCreateContacts` when a matching normalized email, last-10-digit phone, or normalized full name already exists in `connections.list`.
  - After `updateContactPhoto` succeeds, store the local contact's current `avatar_hash` on the `google` link so Google's server-side JPEG re-encoding does not trigger infinite `avatar_hash_mismatch` loops.
- **macOS `Contacts.framework` (`bridge/providers/macos_contacts.py`):**
  - macOS Internet Accounts (`iCloud`, `Google`, `Exchange`, `On My Mac`) live in isolated containers and never sync across accounts.
  - Skip mirrored `Google` and `Exchange` macOS containers when direct cloud connectors are enabled.
  - Target only verified primary `iCloud` or `On My Mac` (`local`) containers by explicit identifier. Never pass `container=None` or fall back to secondary `CardDAV` (`type=3`) containers.
  - Handle `CNErrorDomain Code=206` (read-only records) and `NSCocoaErrorDomain Code=134092` (mirrored container CoreData faults) cleanly without re-queuing those contacts on subsequent syncs.

### 4. UI & UX Conventions (`app/src/`)
- Use official `macOS` casing (never `MacOS`), labeled `Local macOS Contacts` on the Sync Sources card and `macOS (Local)` in sidebar filters and badges.
- Gate macOS-specific provider cards and Help documentation to macOS (`darwin`).
- Position `Local macOS Contacts` as an optional macOS fallback (iCloud / On My Mac, or pull-only for IT-restricted Exchange/Google accounts where OAuth is blocked).
- Hide paused/disconnected providers (such as `Apple iCloud CardDAV` when `Local macOS Contacts` is active) from the left `SOURCES` sidebar filter list.
