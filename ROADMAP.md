# ContactsCraft Roadmap

ContactsCraft is a local-first, open-source contact manager, multi-provider sync bridge, deduplication workspace, and backup hub.

## Current Milestone (v0.1 — Local Hub, Multi-Account Sync & Desktop Releases)
- **Local-First Hub:** React + TypeScript SPA (`app/`) backed by a local FastAPI bridge (`bridge/`) storing canonical contacts, groups, tombstones, and sync state atomically in `hub_state.json`.
- **Multi-Provider Sync &amp; Isolation:** `Local macOS Contacts` (`Contacts.framework`), `Apple iCloud CardDAV`, `Google Contacts` (People API), and `Microsoft 365` (Graph API), with multi-account support (soft cap of 5 per cloud provider), read-only cloud counts before initial sync, **Selective Sync / Group Scoping**, and **Work / Personal / Shared** account &amp; contact isolation.
- **Sync Safety, Bulk Editing &amp; Background Sync:** **Sync Dry-Run Preview** before committing changes, **90-Day Trash** recovery, **Bulk Field Editing** (Company, Title, Profile, Pin, Groups, Notes) with automatic `.vcf` backups, and cross-platform **Menu Bar / System Tray** quick-access with scheduled quiet background sync.
- **Merge & Fix + Safety:** 3-way baseline echo suppression, Union-Find duplicate clustering (`E.164` + email + swapped/fuzzy names), side-by-side merge preview with field pickers, batch Merge All Exact Matches, remote-duplicate tombstone cleanup, single-contact hygiene fixes, mass-deletion guard, and automatic `.vcf` snapshots.
- **Cross-Platform Desktop Packaging & CI:** Signed & Apple-notarized macOS `.dmg` (`NSContactsUsageDescription` + AddressBook entitlement), Windows `.zip`, and Linux `.tar.gz` bundles built and published via GitHub Actions (`.github/workflows/ci.yml`), backed by a 37-test synthetic suite (`bridge/tests/`).

## Next Milestones
1. **Distribution Trust & OAuth Verification:**
   - Complete public Google OAuth app verification and Microsoft Entra publisher verification.
   - Add Windows Authenticode code signing (e.g., Azure Trusted Signing or SignPath) so Windows `.exe` downloads launch without SmartScreen prompts.
2. **Additional Sync Providers:**
   - **Generic CardDAV & Yahoo Contacts:** Add a configurable CardDAV connector (supporting Yahoo Contacts via app-specific password, Fastmail, Nextcloud, Synology, and Radicale).
   - **Proton Contacts:** `.vcf` import/export is supported today; live sync will be evaluated if Proton exposes CardDAV in Proton Mail Bridge or a public Contacts API.
3. **Core Sync & Contact Management Enhancements:**
   - **Extended vCard Fields & Local Scanning:** Add Website/Social URLs, Anniversaries/Custom dates, Related People, and local vCard QR / business-card OCR into **Smart Fill**.
   - **Browser &amp; Email Client Extensions:** Optional lightweight browser/email add-ons to save or look up contacts directly from webmail or LinkedIn without leaving the page.
4. **Optional AI & MCP Integration (Bring Your Own Assistant):**
   - **Local MCP Server:** Expose a permission-scoped Model Context Protocol (MCP) server so users can connect their own assistant (Ollama, Gemini, Copilot, Claude, or any MCP client) to search, organize, and suggest merges safely.
   - **BYO AI Connector:** Optional integration with local runtimes (Ollama / `llama.cpp`) or user-provided LLM endpoints for messy Smart Fill parsing, natural-language filtering, and ambiguous merge explanations—keeping the base installer lightweight.
5. **Long-Term Craft Native Alignment:**
   - Evaluate migrating core vCard/sync/CLI automation into Rust (`craft-libs` compatible) and an optional native `egui` interface.
