# ContactsCraft Roadmap

ContactsCraft is a local-first, open-source contact manager, multi-provider sync bridge, deduplication workspace, and backup hub.

## Current Milestone (v0.1 — Local Hub & Multi-Account Sync)
- **Local-First Hub:** React + TypeScript SPA (`app/`) backed by a local FastAPI bridge (`bridge/`) storing canonical contacts, groups, tombstones, and sync state atomically in `bridge/.state/hub_state.json`.
- **Multi-Provider Sync:** `Local macOS Contacts` (`Contacts.framework`), `Apple iCloud CardDAV`, `Google Contacts` (People API), and `Microsoft 365` (Graph API), with multi-account support (soft cap of 5 per cloud provider).
- **Safety & Hygiene:** 3-way baseline echo suppression, E.164 + Jaro-Winkler deduplication, mass-deletion threshold guard, and automatic pre-sync/pre-merge `.vcf` snapshots.
- **Automated Tests:** Synthetic-data `unittest` suite in `bridge/tests/`.

## Next Milestones
1. **Desktop Packaging (`packaging/macos/`, `.github/workflows/`):**
   - Signed & notarized macOS `.app` / `.dmg` bundle with `NSContactsUsageDescription` and `com.apple.security.personal-information.addressbook` entitlements so Contacts permissions work cleanly outside Terminal.
   - CI workflows for tests, frontend build, and packaging lint.
2. **Linux & Windows Packaging:**
   - Cross-platform packaging scripts (`packaging/linux/`, `packaging/windows/`) for cloud-only sync (`iCloud`, `Google`, `Microsoft 365`).
3. **Additional Sync Providers:**
   - **Generic CardDAV & Yahoo Contacts:** Add a configurable CardDAV connector (supporting Yahoo Contacts via app-specific password, Fastmail, Nextcloud, Synology, and Radicale).
   - **Proton Contacts:** `.vcf` import/export is supported today; live sync will be evaluated if Proton exposes CardDAV in Proton Mail Bridge or a public Contacts API.
4. **Core Sync & Contact Management Enhancements:**
   - **Selective Sync / Account Scoping:** Route specific groups or tags to specific accounts (e.g., keep `Work` in Microsoft 365 and `Personal` in iCloud/Google without cross-polluting corporate directories).
   - **Menu Bar / System Tray & Background Sync:** Run quiet scheduled syncs (`auto_sync_minutes`) from the macOS Menu Bar or Windows System Tray with native status badges and quick actions.
   - **Sync Dry-Run Preview & Recently Deleted (Trash):** Preview exact creates, updates, and deletions per provider before running **Sync Now**, plus a 30-day Trash view for easy recovery.
   - **Extended vCard Fields & Local Scanning:** Add Website/Social URLs, Anniversaries/Custom dates, Related People, and local vCard QR / business-card OCR into **Smart Fill**.
5. **Optional AI & MCP Integration (Bring Your Own Assistant):**
   - **Local MCP Server:** Expose a permission-scoped Model Context Protocol (MCP) server so users can connect their own assistant (Ollama, Gemini, Copilot, Claude, or any MCP client) to search, organize, and suggest merges safely.
   - **BYO AI Connector:** Optional integration with local runtimes (Ollama / `llama.cpp`) or user-provided LLM endpoints for messy Smart Fill parsing, natural-language filtering, and ambiguous merge explanations—keeping the base installer lightweight.
6. **Long-Term Craft Native Alignment:**
   - Evaluate migrating core vCard/sync/CLI automation into Rust (`craft-libs` compatible) and an optional native `egui` interface.
