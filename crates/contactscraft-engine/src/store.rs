//! SQLite persistence layer (`rusqlite` bundled, WAL mode) plus read-only V1 `hub_state.json` import.

use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

use chrono::{DateTime, Utc};
use contactscraft_core::{
    AccountConfig, CanonicalContact, ContactGroup, DeletedContactTombstone, DeletedGroupTombstone,
    IgnoredPairs, SmartFilter,
};
use contactscraft_sync::HubState;
use rusqlite::{Connection, params};
use serde::{Serialize, de::DeserializeOwned};

use crate::commands::{ActivityEvent, EngineError};

/// Summary returned by `HubStore::import_legacy_hub_state_json`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LegacyImportSummary {
    pub contacts_imported: usize,
    pub groups_imported: usize,
    pub accounts_imported: usize,
}

/// Persisted snapshot of all workspace data loaded into `Engine`.
#[derive(Debug, Clone, Default)]
pub struct LoadedWorkspace {
    pub hub: HubState,
    pub smart_filters: Vec<SmartFilter>,
    pub ignored_pairs: IgnoredPairs,
    pub activity_log: Vec<ActivityEvent>,
}

/// SQLite-backed canonical storage engine.
pub struct HubStore {
    conn: Connection,
}

impl std::fmt::Debug for HubStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("HubStore").finish_non_exhaustive()
    }
}

const SCHEMA_SQL: &str = r#"
CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS smart_filters (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deleted_contacts (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deleted_groups (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_tokens (
    account_id TEXT PRIMARY KEY,
    token TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv_meta (
    key TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    timestamp TEXT NOT NULL,
    json TEXT NOT NULL
);
"#;

impl HubStore {
    /// Open or create a WAL-mode SQLite database at `path`.
    pub fn open(path: &Path) -> Result<Self, EngineError> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| EngineError::Storage(format!("failed creating db dir: {e}")))?;
        }
        let conn = Connection::open(path)
            .map_err(|e| EngineError::Storage(format!("failed opening sqlite db: {e}")))?;
        conn.pragma_update(None, "journal_mode", "WAL")
            .map_err(|e| EngineError::Storage(format!("failed enabling WAL mode: {e}")))?;
        conn.execute_batch(SCHEMA_SQL)
            .map_err(|e| EngineError::Storage(format!("failed initializing schema: {e}")))?;
        Ok(Self { conn })
    }

    /// Open an isolated in-memory SQLite database (used by tests and default GUI shell).
    pub fn open_in_memory() -> Result<Self, EngineError> {
        let conn = Connection::open_in_memory()
            .map_err(|e| EngineError::Storage(format!("failed opening in-memory db: {e}")))?;
        conn.execute_batch(SCHEMA_SQL)
            .map_err(|e| EngineError::Storage(format!("failed initializing schema: {e}")))?;
        Ok(Self { conn })
    }

    fn load_json_rows<T: DeserializeOwned>(&self, table: &str) -> Result<Vec<T>, EngineError> {
        let sql = format!("SELECT json FROM {table}");
        let mut stmt = self
            .conn
            .prepare(&sql)
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        let rows = stmt
            .query_map([], |row| row.get::<_, String>(0))
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        let mut out = Vec::new();
        for row in rows {
            let text = row.map_err(|e| EngineError::Storage(e.to_string()))?;
            let val: T =
                serde_json::from_str(&text).map_err(|e| EngineError::Storage(e.to_string()))?;
            out.push(val);
        }
        Ok(out)
    }

    /// Load the entire workspace state from SQLite.
    pub fn load_workspace(&self) -> Result<LoadedWorkspace, EngineError> {
        let contacts: Vec<CanonicalContact> = self.load_json_rows("contacts")?;
        let groups: Vec<ContactGroup> = self.load_json_rows("groups")?;
        let accounts: Vec<AccountConfig> = self.load_json_rows("accounts")?;
        let deleted_contacts: Vec<DeletedContactTombstone> =
            self.load_json_rows("deleted_contacts")?;
        let deleted_groups: Vec<DeletedGroupTombstone> = self.load_json_rows("deleted_groups")?;
        let smart_filters: Vec<SmartFilter> = self.load_json_rows("smart_filters")?;

        let mut sync_tokens = BTreeMap::new();
        {
            let mut stmt = self
                .conn
                .prepare("SELECT account_id, token FROM sync_tokens")
                .map_err(|e| EngineError::Storage(e.to_string()))?;
            let rows = stmt
                .query_map([], |row| {
                    Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
                })
                .map_err(|e| EngineError::Storage(e.to_string()))?;
            for row in rows {
                let (k, v) = row.map_err(|e| EngineError::Storage(e.to_string()))?;
                sync_tokens.insert(k, v);
            }
        }

        let ignored_pairs: IgnoredPairs = match self.conn.query_row(
            "SELECT json FROM kv_meta WHERE key = 'ignored_pairs'",
            [],
            |row| row.get::<_, String>(0),
        ) {
            Ok(text) => {
                serde_json::from_str(&text).map_err(|e| EngineError::Storage(e.to_string()))?
            }
            Err(rusqlite::Error::QueryReturnedNoRows) => IgnoredPairs::default(),
            Err(e) => return Err(EngineError::Storage(e.to_string())),
        };

        let mut activity_log = Vec::new();
        {
            let mut stmt = self
                .conn
                .prepare("SELECT json FROM activity_log ORDER BY seq DESC LIMIT 500")
                .map_err(|e| EngineError::Storage(e.to_string()))?;
            let rows = stmt
                .query_map([], |row| row.get::<_, String>(0))
                .map_err(|e| EngineError::Storage(e.to_string()))?;
            for row in rows {
                let text = row.map_err(|e| EngineError::Storage(e.to_string()))?;
                let evt: ActivityEvent =
                    serde_json::from_str(&text).map_err(|e| EngineError::Storage(e.to_string()))?;
                activity_log.push(evt);
            }
        }

        Ok(LoadedWorkspace {
            hub: HubState {
                contacts,
                groups,
                accounts,
                deleted_contacts,
                deleted_groups,
                sync_tokens,
            },
            smart_filters,
            ignored_pairs,
            activity_log,
        })
    }

    fn replace_json_table<T: Serialize>(
        tx: &rusqlite::Transaction<'_>,
        table: &str,
        items: impl Iterator<Item = (String, T)>,
    ) -> Result<(), EngineError> {
        let del_sql = format!("DELETE FROM {table}");
        tx.execute(&del_sql, [])
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        let ins_sql = format!("INSERT INTO {table} (id, json) VALUES (?1, ?2)");
        let mut stmt = tx
            .prepare(&ins_sql)
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        for (id, item) in items {
            let json =
                serde_json::to_string(&item).map_err(|e| EngineError::Storage(e.to_string()))?;
            stmt.execute(params![id, json])
                .map_err(|e| EngineError::Storage(e.to_string()))?;
        }
        Ok(())
    }

    /// Persist the entire workspace atomically inside a single SQLite transaction.
    pub fn save_workspace(&mut self, ws: &LoadedWorkspace) -> Result<(), EngineError> {
        let tx = self
            .conn
            .transaction()
            .map_err(|e| EngineError::Storage(e.to_string()))?;

        Self::replace_json_table(
            &tx,
            "contacts",
            ws.hub.contacts.iter().map(|c| (c.id.to_string(), c)),
        )?;
        Self::replace_json_table(
            &tx,
            "groups",
            ws.hub.groups.iter().map(|g| (g.id.to_string(), g)),
        )?;
        Self::replace_json_table(
            &tx,
            "accounts",
            ws.hub.accounts.iter().map(|a| (a.id.clone(), a)),
        )?;
        Self::replace_json_table(
            &tx,
            "deleted_contacts",
            ws.hub
                .deleted_contacts
                .iter()
                .map(|t| (t.contact_id.clone(), t)),
        )?;
        Self::replace_json_table(
            &tx,
            "deleted_groups",
            ws.hub
                .deleted_groups
                .iter()
                .map(|t| (t.group_id.clone(), t)),
        )?;
        Self::replace_json_table(
            &tx,
            "smart_filters",
            ws.smart_filters.iter().map(|f| (f.id.clone(), f)),
        )?;

        tx.execute("DELETE FROM sync_tokens", [])
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        for (acc_id, token) in &ws.hub.sync_tokens {
            tx.execute(
                "INSERT INTO sync_tokens (account_id, token) VALUES (?1, ?2)",
                params![acc_id, token],
            )
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        }

        let ignored_json = serde_json::to_string(&ws.ignored_pairs)
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        tx.execute(
            "INSERT INTO kv_meta (key, json) VALUES ('ignored_pairs', ?1)
             ON CONFLICT(key) DO UPDATE SET json = excluded.json",
            params![ignored_json],
        )
        .map_err(|e| EngineError::Storage(e.to_string()))?;

        tx.commit()
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        Ok(())
    }

    /// Append a redacted `ActivityEvent` to the SQLite audit log.
    pub fn append_activity(&self, event: &ActivityEvent) -> Result<(), EngineError> {
        let json = serde_json::to_string(event).map_err(|e| EngineError::Storage(e.to_string()))?;
        self.conn
            .execute(
                "INSERT OR IGNORE INTO activity_log (id, timestamp, json) VALUES (?1, ?2, ?3)",
                params![event.id, event.timestamp.to_rfc3339(), json],
            )
            .map_err(|e| EngineError::Storage(e.to_string()))?;
        Ok(())
    }

    /// Read-only import from a legacy V1 `hub_state.json` snapshot without modifying the source file.
    pub fn import_legacy_hub_state_json(
        &mut self,
        path: &Path,
        now: DateTime<Utc>,
    ) -> Result<LegacyImportSummary, EngineError> {
        let text = fs::read_to_string(path)
            .map_err(|e| EngineError::Storage(format!("failed reading legacy json: {e}")))?;
        let raw: serde_json::Value = serde_json::from_str(&text)
            .map_err(|e| EngineError::Validation(format!("invalid legacy json: {e}")))?;

        let mut ws = self.load_workspace()?;
        let mut contacts_imported = 0usize;
        if let Some(arr) = raw.get("contacts").and_then(serde_json::Value::as_array) {
            for item in arr {
                if let Ok(mut c) = serde_json::from_value::<CanonicalContact>(item.clone()) {
                    if c.updated_at.is_none() {
                        c.updated_at = Some(now);
                    }
                    ws.hub.contacts.push(c);
                    contacts_imported += 1;
                }
            }
        }
        let mut groups_imported = 0usize;
        if let Some(arr) = raw.get("groups").and_then(serde_json::Value::as_array) {
            for item in arr {
                if let Ok(g) = serde_json::from_value::<ContactGroup>(item.clone()) {
                    ws.hub.groups.push(g);
                    groups_imported += 1;
                }
            }
        }
        let mut accounts_imported = 0usize;
        if let Some(arr) = raw.get("accounts").and_then(serde_json::Value::as_array) {
            for item in arr {
                if let Ok(a) = serde_json::from_value::<AccountConfig>(item.clone()) {
                    ws.hub.accounts.push(a);
                    accounts_imported += 1;
                }
            }
        }

        self.save_workspace(&ws)?;
        Ok(LegacyImportSummary {
            contacts_imported,
            groups_imported,
            accounts_imported,
        })
    }
}
