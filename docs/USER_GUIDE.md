# ContactsCraft User Guide

Welcome to **ContactsCraft** — one clean, private address book for your Apple, Google, and Microsoft contacts.

---

## 1. Getting Started & Connecting Accounts

Open **Sync Sources** in the left sidebar and click **Add Source**:

- **Google Contacts:** Click **Sign in with Browser** and choose your Google account. You can connect up to **5** Google accounts (each appears with its own email address).
- **Microsoft 365 / Outlook.com:** Click **Sign in with Browser** and sign in with your Microsoft account (up to **5** accounts).
- **Apple iCloud:** Sign in at [account.apple.com](https://account.apple.com), go to **Sign-In and Security → App-Specific Passwords**, generate a password for ContactsCraft, and enter your Apple ID + that 16-character password.
- **Local macOS Contacts (Mac only):** Connects directly to Apple Contacts on your Mac (`iCloud` and `On My Mac`).
  - *Note:* If you also connect Google or Microsoft 365 directly, ContactsCraft automatically skips those mirrored folders inside Local macOS Contacts so you don't get duplicates.

---

## 2. Choosing Sync Modes

Each connected account has its own sync mode dropdown:

- **Two-Way Sync (Both ways):** Keeps contacts in sync in both directions.
- **Download Only (One-way pull):** Brings contacts into ContactsCraft without changing or deleting anything in that cloud account. Great when trying ContactsCraft for the first time.
- **Upload Only (One-way push):** Sends your organized ContactsCraft contacts out to that account without pulling changes back.

You can also use the **On/Off switch** on any card to temporarily pause syncing for that account without disconnecting it, or click the **pencil icon** next to an account name to rename it (for example, `Personal Google` or `Work Google`).

---

## 3. Finding & Merging Duplicates

1. Click **Duplicates** under **Smart Filters** in the left sidebar (or the **Duplicates** pill in the top bar).
2. Review matched people side by side and choose which details to keep.
3. Click **Merge** to combine them cleanly—ContactsCraft automatically creates a backup snapshot before merging.

---

## 4. Groups, Smart Fill & Imports

- **Groups & Lists:** Organize contacts into groups in the left sidebar. Groups sync with Google Labels, Microsoft Categories, and Apple iCloud Lists.
- **Smart Fill:** Open any contact (or click **+ New**), click **Smart Fill**, and paste an email signature or block of contact text to fill in name, email, phone, company, and address automatically.
- **Import & Export:** In **Sync Sources**, import `.vcf`, `.csv`, or LinkedIn `Connections.csv` exports, or use **Export** in the top bar to save `.csv` / `.vcf` files anytime.

---

## 5. Display Preferences & Keyboard Shortcuts

Click **Display** in the top bar to customize:
- **Appearance:** `Light`, `Dark`, or `Auto` (matches your system).
- **Name Format:** `First Last` or `Last, First`.
- **Row Spacing:** `Comfy` (with job title/company subtitle) or `Compact` (tight single-line rows to see more contacts at once).
- **Columns & Sort Order:** Show/hide columns and sort by Name, Company, or Recently Updated.

**Keyboard Shortcuts:**
- `⌘K` or `/` — Focus the search bar
- `n` — Create a new contact
- `Esc` — Close open dialogs or the contact details panel

---

## 6. Backups & Safe Restore

ContactsCraft automatically saves timestamped `.vcf` snapshots before syncs and merges.
- Open **Backups** in the left sidebar to browse, download, or restore any snapshot.
- Restoring recovers contacts into your local workspace first; your cloud accounts are only updated when you run **Sync**.
- If a sync ever tries to delete more than 25 contacts at once, ContactsCraft's **Mass-Delete Guard** pauses and protects your data.
