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
3. **Long-Term Craft Native Alignment:**
   - Evaluate migrating core vCard/sync/CLI automation into Rust (`craft-libs` compatible) and an optional native `egui` interface.
