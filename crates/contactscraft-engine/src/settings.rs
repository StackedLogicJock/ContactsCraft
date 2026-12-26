//! Shared user preferences stored via `storytold/craft-libs`'s `craft-settings`.

pub use craft_settings::{Location as SettingsLocation, SettingsStore};
use serde::{Deserialize, Serialize};

/// Persisted display and backup preferences for ContactsCraft.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct AppPrefs {
    pub theme: String,
    pub density: String,
    pub name_format: String,
    pub visible_columns: Vec<String>,
    pub auto_sync_minutes: u32,
    pub retention_count: usize,
    pub auto_backup_before_sync: bool,
}

impl Default for AppPrefs {
    fn default() -> Self {
        Self {
            theme: "auto".to_owned(),
            density: "comfy".to_owned(),
            name_format: "first_last".to_owned(),
            visible_columns: vec![
                "name".to_owned(),
                "company".to_owned(),
                "email".to_owned(),
                "phone".to_owned(),
                "sources".to_owned(),
            ],
            auto_sync_minutes: 15,
            retention_count: 30,
            auto_backup_before_sync: true,
        }
    }
}

impl craft_settings::Settings for AppPrefs {
    const APP_ID: &'static str = "contactscraft";
    const SCHEMA_VERSION: u32 = 1;
}

/// Open the `craft-settings` store for [`AppPrefs`] at `location`.
#[must_use]
pub fn open_prefs_store(location: SettingsLocation) -> SettingsStore<AppPrefs> {
    SettingsStore::<AppPrefs>::open(location).0
}
