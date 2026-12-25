# ContactsCraft — Workspace Rules & Architecture Invariants

## 1. Product & Naming Constraints
- ContactsCraft is a local-first, open-source contact management and multi-provider sync tool (`Local macOS Contacts`, `Apple iCloud CardDAV`, `Google Contacts`, `Microsoft 365`).
- Never mention commercial contact manager brand names anywhere in code, comments, UI copy, or documentation.

## 2. Stack, Verification & Change Discipline
- **Backend (`bridge/`):** Python + FastAPI + SQLite. Always use `bridge/.venv/bin/python` for imports, scripts, and tests (e.g., `bridge/.venv/bin/python -c "import bridge.server, bridge.sync_engine"`).
- **Frontend (`app/`):** React + TypeScript + Vite. Verify UI changes with `cd app && npm run build`.
- **Change Discipline:** Inspect logs and root causes before modifying sync logic, keep edits minimal, and summarize exact file diffs after each task.
- **Single-Flight Sync:** Keep sync execution guarded by a single-flight lock so browser refreshes or concurrent triggers cannot overlap provider runs.

## 3. Sync Engine & Provider Invariants
- **3-Way Baseline State (`source_links`):** Never overwrite local fields during `pull()` when a remote record's `etag` or normalized `content_hash` matches the stored `source_link` baseline. Always persist updated `content_hash` and `avatar_hash` on `source_links` immediately after `push()` succeeds.
- **Google People API (`bridge/providers/google.py`):**
  - Extract ETags from `metadata.sources` where `type == "CONTACT"` (ignore `PROFILE` sources).
  - Deduplicate `batchUpdateContacts` payloads by `resourceName`.
  - Check HTTP status on `POST https://people.googleapis.com/v1/people:batchDeleteContacts` (`{"resourceNames": [...]}`) and log non-2xx responses as errors.
  - Never call `batchCreateContacts` when a matching normalized email, last-10-digit phone, or normalized full name already exists in `connections.list`.
  - After `updateContactPhoto` succeeds, store the local contact's current `avatar_hash` on the `google` `source_link` so Google's server-side JPEG re-encoding does not trigger infinite `avatar_hash_mismatch` loops.
- **macOS `Contacts.framework` (`bridge/providers/macos_contacts.py`):**
  - macOS Internet Accounts (`iCloud`, `Google`, `Exchange`, `On My Mac`) live in isolated containers and never sync across accounts.
  - Skip mirrored `Google` and `Exchange` macOS containers when direct cloud connectors are enabled.
  - Target only verified primary `iCloud` or `On My Mac` (`local`) containers by explicit identifier. Never pass `container=None` or fall back to secondary `CardDAV` (`type=3`) containers.
  - Handle `CNErrorDomain Code=206` (read-only records) and `NSCocoaErrorDomain Code=134092` (mirrored container CoreData faults) cleanly without re-queuing those contacts on subsequent syncs.

## 4. UI & UX Conventions (`app/src/`)
- Use official `macOS` casing (never `MacOS`), labeled `Local macOS Contacts` on the Sync Sources card and `macOS (Local)` in sidebar filters and badges.
- Gate macOS-specific provider cards and Help documentation to macOS (`darwin`).
- Position `Local macOS Contacts` as an optional macOS fallback (zero-setup iCloud / On My Mac, or One-Way Pull for IT-restricted corporate Exchange/Google Workspace accounts where third-party OAuth is blocked).
- Hide paused/disconnected providers (such as `Apple iCloud CardDAV` when `Local macOS Contacts` is active) from the left `SOURCES` sidebar filter list.