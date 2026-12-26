//! Pluggable credential storage (in-memory for tests, locked owner-only atomic file for desktop/CLI).

use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime};

use contactscraft_sync::ProviderCredentials;
use uuid::Uuid;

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

fn process_cred_mutex() -> &'static Mutex<()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(()))
}

struct FileLockGuard {
    lock_path: PathBuf,
}

impl FileLockGuard {
    fn acquire(target: &Path) -> Result<Self, EngineError> {
        let mut lock_name = target
            .file_name()
            .map(std::ffi::OsStr::to_os_string)
            .unwrap_or_else(|| std::ffi::OsString::from("credentials"));
        lock_name.push(".lock");
        let lock_path = target.with_file_name(lock_name);
        if let Some(parent) = lock_path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| EngineError::Storage(format!("failed creating cred dir: {e}")))?;
        }

        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            match OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&lock_path)
            {
                Ok(mut f) => {
                    let _ = writeln!(f, "{}", std::process::id());
                    return Ok(Self { lock_path });
                }
                Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {
                    let stale = fs::metadata(&lock_path)
                        .and_then(|m| m.modified())
                        .ok()
                        .and_then(|mtime| SystemTime::now().duration_since(mtime).ok())
                        .is_some_and(|age| age > Duration::from_secs(30));
                    if stale {
                        let _ = fs::remove_file(&lock_path);
                        continue;
                    }
                    if Instant::now() >= deadline {
                        return Err(EngineError::Storage(
                            "timed out waiting for credential store lock".to_owned(),
                        ));
                    }
                    std::thread::sleep(Duration::from_millis(10));
                }
                Err(err) => {
                    return Err(EngineError::Storage(format!(
                        "failed acquiring credential lock: {err}"
                    )));
                }
            }
        }
    }
}

impl Drop for FileLockGuard {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.lock_path);
    }
}

/// Atomic, cross-process locked file-backed credential store with `0600` creation mode on Unix.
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
        atomic_write_private(&self.path, &bytes)
    }

    fn with_locked_update<F>(&self, f: F) -> Result<(), EngineError>
    where
        F: FnOnce(&mut HashMap<String, ProviderCredentials>),
    {
        let _in_proc = process_cred_mutex()
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let _file_lock = FileLockGuard::acquire(&self.path)?;
        let mut map = self.read_map()?;
        f(&mut map);
        self.write_map(&map)
    }
}

#[cfg(unix)]
fn atomic_write_private(path: &Path, bytes: &[u8]) -> Result<(), EngineError> {
    use std::os::unix::fs::OpenOptionsExt;

    let tmp_name = format!(
        ".{}.{}.tmp",
        path.file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("credentials"),
        Uuid::new_v4()
    );
    let tmp_path = path.with_file_name(tmp_name);
    let write_res: std::io::Result<()> = (|| {
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&tmp_path)?;
        file.write_all(bytes)?;
        file.sync_all()?;
        drop(file);
        fs::rename(&tmp_path, path)?;
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(EngineError::Storage(format!(
            "failed writing credentials: {err}"
        )));
    }
    Ok(())
}

#[cfg(not(unix))]
fn atomic_write_private(path: &Path, bytes: &[u8]) -> Result<(), EngineError> {
    craft_atomic::atomic_write(path, bytes)
        .map_err(|e| EngineError::Storage(format!("failed writing credentials: {e}")))
}

impl CredentialStore for FileCredentialStore {
    fn get(&self, account_id: &str) -> Result<Option<ProviderCredentials>, EngineError> {
        let _in_proc = process_cred_mutex()
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        Ok(self.read_map()?.remove(account_id))
    }

    fn set(&mut self, account_id: &str, creds: ProviderCredentials) -> Result<(), EngineError> {
        let id = account_id.to_owned();
        self.with_locked_update(|map| {
            map.insert(id, creds);
        })
    }

    fn remove(&mut self, account_id: &str) -> Result<(), EngineError> {
        let id = account_id.to_owned();
        self.with_locked_update(|map| {
            map.remove(&id);
        })
    }

    fn load_all(&self) -> Result<HashMap<String, ProviderCredentials>, EngineError> {
        let _in_proc = process_cred_mutex()
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        self.read_map()
    }
}
