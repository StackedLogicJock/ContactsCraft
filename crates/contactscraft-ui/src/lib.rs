//! Native `egui` / `craft-ui` desktop views for ContactsCraft.
//!
//! All state mutations dispatch strictly through `contactscraft_engine::Engine::dispatch`.

pub mod app;
pub mod avatar;
pub mod dashboard;
pub mod header;
pub mod i18n;
pub mod icons;
pub mod inspector;
pub mod modals;
pub mod sidebar;
pub mod state;
pub mod table;
pub mod theme;
pub mod views;

pub use app::ContactsCraftApp;
pub use avatar::{AvatarCache, contact_initials};
pub use i18n::Catalog;
pub use state::{
    ALL_COLUMNS, AccountDraft, ActiveModal, BulkEditDraft, ColumnFilterMode, ColumnId,
    ConfirmAction, ContactDraft, DEFAULT_VISIBLE_COLUMNS, HelpTab, HostAction, InlineEditState,
    MergeTab, NavSection, RuntimeInfo, SmartFilterDraft, SortColumn, SortDir, UiState,
    format_contact_name,
};
pub use table::{compute_rendered_column_widths, filtered_contacts};
pub use theme::{NameFormat, RowDensity, ThemeMode, ThemePalette, apply_theme, resolve_palette};
