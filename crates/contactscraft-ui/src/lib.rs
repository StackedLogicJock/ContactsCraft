//! Native `egui` / `craft-ui` desktop views for ContactsCraft.
//!
//! All state mutations dispatch strictly through `contactscraft_engine::Engine::dispatch`.

pub mod app;
pub mod i18n;
pub mod inspector;
pub mod modals;
pub mod sidebar;
pub mod state;
pub mod table;
pub mod theme;
pub mod views;

pub use app::ContactsCraftApp;
pub use i18n::Catalog;
pub use state::{
    ALL_COLUMNS, AccountDraft, ActiveModal, BulkEditDraft, ColumnId, ContactDraft,
    DEFAULT_VISIBLE_COLUMNS, HostAction, MergeTab, NavSection, SmartFilterDraft, SortColumn,
    SortDir, UiState, format_contact_name,
};
pub use theme::{NameFormat, RowDensity, ThemeMode, ThemePalette, apply_theme, resolve_palette};
