//! Command-first application engine, SQLite storage, credential store, and automation
//! path sandboxing for ContactsCraft.

pub mod commands;
pub mod credentials;
pub mod engine;
pub mod sandbox;
pub mod settings;
pub mod store;

pub use commands::{
    ActivityEvent, Command, CommandOutput, EngineError, ExportFormat, ExportReport, HealthReport,
    ImportReport, MAX_ACCOUNTS_PER_PROVIDER, MergeExactReport, SignatureReport,
};
pub use contactscraft_sync::ProviderCredentials;
pub use credentials::{CredentialStore, FileCredentialStore, InMemoryCredentialStore};
pub use engine::Engine;
pub use sandbox::AutomationRoots;
pub use settings::{AppPrefs, SettingsLocation, SettingsStore, open_prefs_store};
pub use store::{HubStore, LegacyImportSummary, LoadedWorkspace};
