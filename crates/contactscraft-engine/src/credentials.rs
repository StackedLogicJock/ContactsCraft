//! Pluggable credential storage (in-memory for tests, atomic private file for local desktop/CLI).

use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

use contactscraft_sync::ProviderCredentials;

use crate::commands::EngineError;

/// Abstract credential store keeping provider tokens/passwords separate from `contacts` tables.
pub trait CredentialStore: Send + Sync {
    /// Load credentials for an account ID.
    fn get(&self, account_id: &str) -> Result<Option<ProviderCredentials>, EngineError>;

    /// Persist credentials for an account ID.
    fn set(&mut self, account_id: &str, creds: ProviderCredentials) -> Result<(), EngineError>;

    /// Remove stored credentials for an account ID.
    fn remove(&mut self, account_id: &str) -> Result<(), EngineError>;

    /// Load all stored credentials keyed by account ID.
    fn load_all(&self) -> Result<HashMap<String, ProviderCredentials>, EngineError>;
}

/// Ephemeral in-memory credential store used by tests and default engine instances.
#[derive(Debug, Default)]
pub struct InMemoryCredentialStore {
    map: HashMap<String, ProviderCredentials>,
}

impl CredentialStore for InMemoryCredentialStore {
    fn get(&self, account_id: &str) -> Result<Option<ProviderCredentials>, EngineError> {
        Ok(self.map.get(account_id).cloned())
    }

    fn set(&mut self, account_id: &str, creds: ProviderCredentials) -> Result<(), EngineError> {
        self.map.insert(account_id.to_owned(), creds);
        Ok(())
    }

    fn remove(&mut self, account_id: &str) -> Result<(), EngineError> {
        self.map.remove(account_id);
        Ok(())
    }

    fn load_all(&self) -> Result<HashMap<String, ProviderCredentials>, EngineError> {
        Ok(self.map.clone())
    }
}

/// Atomic file-backed credential store with `0600` permissions on Unix.
#[derive(Debug)]
pub struct FileCredentialStore {
    path: PathBuf,
}

impl FileCredentialStore {
    /// Open or create a file-backed credential store at `path`.
    #[must_use]
    pub fn new(path: PathBuf) -> Self {
        Self { path }
    }

    fn read_map(&self) -> Result<HashMap<String, ProviderCredentials>, EngineError> {
        if !self.path.is_file() {
            return Ok(HashMap::new());
        }
        let text = fs::read_to_string(&self.path)
            .map_err(|e| EngineError::Storage(format!("failed reading credentials: {e}")))?;
        serde_json::from_str(&text)
            .map_err(|e| EngineError::Storage(format!("invalid credentials JSON: {e}")))
    }

    fn write_map(&self, map: &HashMap<String, ProviderCredentials>) -> Result<(), EngineError> {
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| EngineError::Storage(format!("failed creating cred dir: {e}")))?;
        }
        let bytes = serde_json::to_vec_pretty(map)
            .map_err(|e| EngineError::Storage(format!("credential serialize failed: {e}")))?;
        craft_atomic::atomic_write(&self.path, &bytes)
            .map_err(|e| EngineError::Storage(format!("failed writing credentials: {e}")))?;
        set_owner_only_permissions(&self.path);
        Ok(())
    }
}

#[cfg(unix)]
fn set_owner_only_permissions(path: &Path) {
    use std::os::unix::fs::PermissionsExt;
    if let Ok(meta) = fs::metadata(path) {
        let mut perms = meta.permissions();
        perms.set_mode(0o600);
        let _ = fs::set_permissions(path, perms);
    }
}

#[cfg(not(unix))]
fn set_owner_only_permissions(_path: &Path) {}

impl CredentialStore for FileCredentialStore {
    fn get(&self, account_id: &str) -> Result<Option<ProviderCredentials>, EngineError> {
        Ok(self.read_map()?.remove(account_id))
    }

    fn set(&mut self, account_id: &str, creds: ProviderCredentials) -> Result<(), EngineError> {
        let mut map = self.read_map()?;
        map.insert(account_id.to_owned(), creds);
        self.write_map(&map)
    }

    fn remove(&mut self, account_id: &str) -> Result<(), EngineError> {
        let mut map = self.read_map()?;
        map.remove(account_id);
        self.write_map(&map)
    }

    fn load_all(&self) -> Result<HashMap<String, ProviderCredentials>, EngineError> {
        self.read_map()
    }
}
