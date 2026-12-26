//! Root `ContactsCraftApp` orchestrating fonts, theme tokens, header bar, sidebar,
//! shortcuts, panels, modals, avatar decoding, preferences mapping, and command-first dispatch.

use contactscraft_engine::{AppPrefs, Command, CommandOutput, Engine, EngineError};
use egui::{CentralPanel, Context, Event, Key, Margin, Panel, RichText, Stroke, Ui};

use crate::avatar::AvatarCache;
use crate::dashboard::render_dashboard;
use crate::header::render_header_bar;
use crate::i18n::Catalog;
use crate::inspector::{InspectorAction, render_inspector};
use crate::modals::render_modals;
use crate::sidebar::{SidebarAction, render_sidebar};
use crate::state::{
    ActiveModal, ColumnId, ContactDraft, DEFAULT_VISIBLE_COLUMNS, HostAction, MergeTab, NavSection,
    RuntimeInfo, ToastNotice, ToastTone, UiState,
};
use crate::table::{TableCtx, filtered_contacts, render_contacts_view};
use crate::theme::{NameFormat, RowDensity, ThemeMode, apply_theme, install_fonts, pill_badge};
use crate::views::{render_activity, render_backups, render_sync_sources, render_trash};

/// Main desktop UI state holding the command-first `Engine`.
pub struct ContactsCraftApp {
    engine: Engine,
    catalog: Catalog,
    state: UiState,
    avatar_cache: AvatarCache,
    fonts_installed: bool,
    pending_host_actions: Vec<HostAction>,
}

impl std::fmt::Debug for ContactsCraftApp {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("ContactsCraftApp")
            .field("contacts", &self.state.contacts.len())
            .field("status", &self.state.live_status)
            .finish_non_exhaustive()
    }
}

impl ContactsCraftApp {
    /// Construct the desktop UI around an `Engine` and hydrate initial view snapshots.
    #[must_use]
    pub fn new(mut engine: Engine) -> Self {
        let catalog = Catalog::english();
        let live_status = match engine.dispatch(Command::Health) {
            Ok(CommandOutput::Health(report)) => format!(
                "{} v{} ({}) ready",
                report.app, report.version, report.stage
            ),
            Ok(_) => "ContactsCraft ready".to_owned(),
            Err(err) => err.to_string(),
        };
        let state = UiState {
            live_status,
            ..UiState::default()
        };
        let mut app = Self {
            engine,
            catalog,
            state,
            avatar_cache: AvatarCache::default(),
            fonts_installed: false,
            pending_host_actions: Vec::new(),
        };
        app.refresh();
        app
    }

    /// Apply persisted [`AppPrefs`] onto the active UI state.
    pub fn apply_prefs(&mut self, prefs: &AppPrefs) {
        self.state.theme_mode = match prefs.theme.trim().to_ascii_lowercase().as_str() {
            "light" => ThemeMode::Light,
            "dark" => ThemeMode::Dark,
            _ => ThemeMode::Auto,
        };
        self.state.density = match prefs.density.trim().to_ascii_lowercase().as_str() {
            "compact" => RowDensity::Compact,
            _ => RowDensity::Comfy,
        };
        self.state.name_format = match prefs.name_format.trim().to_ascii_lowercase().as_str() {
            "last_first" => NameFormat::LastFirst,
            _ => NameFormat::FirstLast,
        };
        let mut cols: Vec<ColumnId> = prefs
            .visible_columns
            .iter()
            .filter_map(|slug| ColumnId::from_slug(slug))
            .collect();
        if cols.is_empty() {
            cols = DEFAULT_VISIBLE_COLUMNS.to_vec();
        }
        if !cols.contains(&ColumnId::Name) {
            cols.insert(0, ColumnId::Name);
        }
        self.state.visible_columns = cols;
        self.state.backup_retention_count = prefs.retention_count.clamp(1, 500);
        self.state.backup_retention_draft = self.state.backup_retention_count.to_string();
        self.state.auto_backup_before_sync = prefs.auto_backup_before_sync;
        let _ = self.engine.dispatch(Command::UpdateBackupSettings {
            retention_count: self.state.backup_retention_count,
            auto_backup_before_sync: self.state.auto_backup_before_sync,
        });
    }

    /// Export current UI display preferences into an [`AppPrefs`] snapshot for persistence.
    #[must_use]
    pub fn export_prefs(&self) -> AppPrefs {
        let theme = match self.state.theme_mode {
            ThemeMode::Auto => "auto",
            ThemeMode::Light => "light",
            ThemeMode::Dark => "dark",
        };
        let density = match self.state.density {
            RowDensity::Comfy => "comfy",
            RowDensity::Compact => "compact",
        };
        let name_format = match self.state.name_format {
            NameFormat::FirstLast => "first_last",
            NameFormat::LastFirst => "last_first",
        };
        AppPrefs {
            theme: theme.to_owned(),
            density: density.to_owned(),
            name_format: name_format.to_owned(),
            visible_columns: self
                .state
                .visible_columns
                .iter()
                .map(|c| c.slug().to_owned())
                .collect(),
            retention_count: self.state.backup_retention_count,
            auto_backup_before_sync: self.state.auto_backup_before_sync,
            ..AppPrefs::default()
        }
    }

    /// Access the live announcement / status line text.
    #[must_use]
    pub fn status_line(&self) -> &str {
        &self.state.live_status
    }

    /// Read-only access to current UI state (used by integration tests).
    #[must_use]
    pub fn ui_state(&self) -> &UiState {
        &self.state
    }

    /// Mutable access to UI state (used by integration tests).
    pub fn ui_state_mut(&mut self) -> &mut UiState {
        &mut self.state
    }

    /// Push a live-region status message.
    /// Show a status-bar notification and surface a transient bottom-right toast.
    pub fn notify(&mut self, msg: impl Into<String>) {
        let message = msg.into();
        self.state.live_status = message.clone();
        let low = message.to_ascii_lowercase();
        let tone = if low.contains("fail")
            || low.contains("error")
            || low.contains("blocked")
            || low.contains("exceeds")
        {
            ToastTone::Error
        } else if low.contains("finished")
            || low.contains("imported")
            || low.contains("exported")
            || low.contains("connected")
            || low.contains("saved")
            || low.contains("updated")
        {
            ToastTone::Success
        } else {
            ToastTone::Info
        };
        if self
            .state
            .toasts
            .last()
            .is_some_and(|t| t.message == message && t.created_at.elapsed().as_secs() < 2)
        {
            return;
        }
        let id = self.state.next_toast_id;
        self.state.next_toast_id = self.state.next_toast_id.saturating_add(1);
        self.state.toasts.push(ToastNotice {
            id,
            message,
            tone,
            created_at: std::time::Instant::now(),
        });
        if self.state.toasts.len() > 3 {
            let overflow = self.state.toasts.len() - 3;
            self.state.toasts.drain(0..overflow);
        }
    }

    /// Populate host runtime metadata shown in `Runtime & folders`.
    pub fn set_runtime_info(&mut self, info: RuntimeInfo) {
        self.state.runtime_info = info;
    }

    fn render_toasts(&mut self, ctx: &egui::Context, palette: &crate::theme::ThemePalette) {
        let lifetime = std::time::Duration::from_millis(4500);
        self.state
            .toasts
            .retain(|t| t.created_at.elapsed() < lifetime);
        if self.state.toasts.is_empty() {
            return;
        }
        ctx.request_repaint_after(std::time::Duration::from_millis(250));
        let mut dismissed_id: Option<u64> = None;
        egui::Area::new(egui::Id::unique("cc_toasts"))
            .anchor(egui::Align2::RIGHT_BOTTOM, egui::vec2(-16.0, -38.0))
            .order(egui::Order::Foreground)
            .show(ctx, |ui| {
                ui.with_layout(egui::Layout::bottom_up(egui::Align::Max), |ui| {
                    ui.spacing_mut().item_spacing.y = 6.0;
                    for toast in self.state.toasts.iter().rev() {
                        let dot_color = match toast.tone {
                            ToastTone::Success => palette.good,
                            ToastTone::Error => palette.bad,
                            ToastTone::Info => palette.accent,
                        };
                        let frame = egui::Frame::NONE
                            .fill(palette.raised)
                            .stroke(egui::Stroke::new(1.0, palette.border))
                            .corner_radius(egui::CornerRadius::same(4))
                            .inner_margin(Margin::symmetric(12, 8));
                        let resp = frame
                            .show(ui, |ui| {
                                ui.set_max_width(340.0);
                                ui.horizontal(|ui| {
                                    let (dot_rect, _) = ui.allocate_exact_size(
                                        egui::vec2(7.0, 7.0),
                                        egui::Sense::hover(),
                                    );
                                    ui.painter().rect_filled(
                                        dot_rect,
                                        egui::CornerRadius::same(1),
                                        dot_color,
                                    );
                                    ui.add(
                                        egui::Label::new(
                                            RichText::new(&toast.message)
                                                .font(crate::theme::semibold_font(11.5))
                                                .color(palette.text),
                                        )
                                        .wrap()
                                        .selectable(false),
                                    );
                                });
                            })
                            .response;
                        if resp
                            .interact(egui::Sense::click())
                            .on_hover_text("Click to dismiss")
                            .clicked()
                        {
                            dismissed_id = Some(toast.id);
                        }
                    }
                });
            });
        if let Some(id) = dismissed_id {
            self.state.toasts.retain(|t| t.id != id);
        }
    }

    /// Mark whether background sync is currently executing.
    pub fn set_sync_running(&mut self, running: bool) {
        self.state.sync_running = running;
        if !running {
            self.state.syncing_target = None;
        } else if self.state.syncing_target.is_none() {
            self.state.syncing_target = Some("all".to_owned());
        }
    }

    /// Track the specific sync target (`Some("all")`, `Some(account_id)`, or `None` when idle).
    pub fn set_syncing_target(&mut self, target: Option<String>) {
        self.state.sync_running = target.is_some();
        self.state.syncing_target = target;
    }

    /// Track the account ID currently awaiting browser OAuth2 sign-in.
    pub fn set_oauth_in_progress(&mut self, account_id: Option<String>) {
        self.state.oauth_in_progress = account_id;
    }

    /// Switch sidebar navigation section.
    pub fn set_nav(&mut self, nav: NavSection) {
        if let NavSection::SmartFilter(ref id) = nav
            && let Ok(CommandOutput::FilterMatches { ids }) = self
                .engine
                .dispatch(Command::EvaluateSmartFilter { id: id.clone() })
        {
            self.state.filter_match_ids = Some(ids.into_iter().collect());
        } else {
            self.state.filter_match_ids = None;
        }
        if matches!(nav, NavSection::Duplicates) {
            self.state.merge_tab = MergeTab::Duplicates;
            self.open_modal(ActiveModal::MergeAndFix);
            if matches!(
                self.state.nav,
                NavSection::Dashboard
                    | NavSection::SyncSources
                    | NavSection::Backups
                    | NavSection::Trash
                    | NavSection::Activity
            ) {
                self.state.nav = NavSection::AllContacts;
            }
            return;
        }
        self.state.nav = nav;
    }

    /// Open a modal dialog.
    pub fn open_modal(&mut self, modal: ActiveModal) {
        match &modal {
            ActiveModal::CommandPalette => {
                self.state.palette_query.clear();
                self.state.palette_selected_idx = 0;
                self.state.focus_palette = true;
            }
            ActiveModal::Confirm(_) => {
                self.state.confirm_override_checked = false;
            }
            ActiveModal::BulkEdit => {
                self.state.bulk_draft = crate::state::BulkEditDraft::default();
            }
            ActiveModal::AddAccount => {
                self.state.account_draft = crate::state::AccountDraft::default();
            }
            ActiveModal::EditCredentials(acc_id) => {
                self.state.account_draft.clear_secrets();
                self.state.account_draft.apple_id.clear();
                self.state.account_draft.oauth_client_id.clear();
                self.state.account_draft.oauth_tenant_id =
                    crate::state::AccountDraft::env_oauth_tenant_id();
                if let Some(acc) = self
                    .state
                    .accounts
                    .iter()
                    .find(|a| a.id == *acc_id)
                    .cloned()
                {
                    self.state.account_draft.set_provider(acc.provider);
                    self.state.account_draft.name = acc.name;
                }
            }
            _ => {}
        }
        self.state.active_modal = modal;
    }

    /// Drain host-only actions (`TriggerSync`, native file dialogs) queued by the UI.
    pub fn take_host_actions(&mut self) -> Vec<HostAction> {
        std::mem::take(&mut self.pending_host_actions)
    }

    /// Dispatch a command through the embedded engine and refresh view snapshots on success.
    pub fn dispatch(&mut self, command: Command) -> Result<CommandOutput, EngineError> {
        let is_parse = matches!(command, Command::ParseSignature { .. });
        let out = self.engine.dispatch(command)?;
        if is_parse {
            if let CommandOutput::Signature(sig) = &out {
                self.state.smart_fill_result = Some(sig.clone());
                self.state.live_status = "Parsed signature locally".to_owned();
            }
            return Ok(out);
        }
        self.refresh();
        Ok(out)
    }

    /// Reload workspace state from SQLite and refresh all cached view snapshots.
    pub fn reload(&mut self) {
        if let Err(err) = self.engine.reload() {
            self.state.live_status = err.to_string();
        }
        self.refresh();
    }

    /// Reload all cached view snapshots from the command-first engine.
    pub fn refresh(&mut self) {
        if let Ok(CommandOutput::Contacts { contacts }) =
            self.engine.dispatch(Command::ListContacts {
                query: None,
                group_id: None,
                profile: None,
            })
        {
            self.state.contacts = contacts;
        }
        if let Ok(CommandOutput::Groups { groups }) = self.engine.dispatch(Command::ListGroups) {
            self.state.groups = groups;
        }
        if let Ok(CommandOutput::SmartFilters { filters }) =
            self.engine.dispatch(Command::ListSmartFilters)
        {
            self.state.smart_filters = filters;
        }
        if let Ok(CommandOutput::Accounts { accounts }) =
            self.engine.dispatch(Command::ListAccounts)
        {
            self.state.accounts = accounts;
        }
        if let Ok(CommandOutput::CredentialStatuses { account_ids }) =
            self.engine.dispatch(Command::ListCredentialStatuses)
        {
            self.state.configured_credential_ids = account_ids.into_iter().collect();
        }
        if let Ok(CommandOutput::Duplicates { clusters }) =
            self.engine.dispatch(Command::ScanDuplicates)
        {
            self.state.duplicates = clusters;
        }
        if let Ok(CommandOutput::HygieneIssues { issues }) =
            self.engine.dispatch(Command::ScanHygiene)
        {
            self.state.hygiene = issues;
        }
        if let Ok(CommandOutput::SyncPreview(plan)) = self.engine.dispatch(Command::SyncPreview) {
            self.state.dry_run = *plan;
        }
        if let Ok(CommandOutput::BackupSettings {
            retention_count,
            auto_backup_before_sync,
            backup_dir,
        }) = self.engine.dispatch(Command::GetBackupSettings)
        {
            self.state.backup_retention_count = retention_count;
            self.state.backup_retention_draft = retention_count.to_string();
            self.state.auto_backup_before_sync = auto_backup_before_sync;
            self.state.backup_dir_display = backup_dir;
        }
        if let Ok(CommandOutput::Backups { backups }) = self
            .engine
            .dispatch(Command::ListBackups { provider: None })
        {
            self.state.backups = backups;
        }
        if let Ok(CommandOutput::Trash { items }) = self.engine.dispatch(Command::ListTrash) {
            self.state.trash = items;
        }
        if let Ok(CommandOutput::Activity { events }) = self
            .engine
            .dispatch(Command::ListActivity { limit: Some(200) })
        {
            self.state.activity = events;
        }
        if let NavSection::SmartFilter(ref id) = self.state.nav
            && let Ok(CommandOutput::FilterMatches { ids }) = self
                .engine
                .dispatch(Command::EvaluateSmartFilter { id: id.clone() })
        {
            self.state.filter_match_ids = Some(ids.into_iter().collect());
        }
    }

    fn move_row_focus(&mut self, forward: bool) {
        let rows = filtered_contacts(&self.state);
        if rows.is_empty() {
            self.state.focused_contact_id = None;
            return;
        }
        let next_idx = match self
            .state
            .focused_contact_id
            .and_then(|id| rows.iter().position(|c| c.id == id))
        {
            Some(idx) if forward => (idx + 1).min(rows.len() - 1),
            Some(idx) => idx.saturating_sub(1),
            None if forward => 0,
            None => rows.len() - 1,
        };
        self.state.focused_contact_id = Some(rows[next_idx].id);
        self.state.scroll_to_focused = true;
    }

    fn inspector_is_dirty(&self) -> bool {
        let Some(ref draft) = self.state.inspector else {
            return false;
        };
        let base = self.state.contacts.iter().find(|c| c.id == draft.id);
        draft.is_dirty(base)
    }

    fn request_open_inspector(&mut self, next: ContactDraft) {
        if self.inspector_is_dirty() {
            self.state.inspector_discard_confirm = true;
            self.state.inspector_pending_draft = Some(next);
        } else {
            self.state.inspector = Some(next);
            self.state.inspector_discard_confirm = false;
            self.state.inspector_pending_draft = None;
        }
    }

    fn handle_shortcuts(&mut self, ctx: &Context) {
        let wants_kb = ctx.egui_wants_keyboard_input();
        let mut cmd_k = false;
        let mut esc = false;
        let mut slash = false;
        let mut key_n = false;
        let mut key_s = false;
        let mut help = false;
        let mut move_down = false;
        let mut move_up = false;
        let mut enter = false;

        ctx.input(|i| {
            cmd_k = i.modifiers.command && i.key_pressed(Key::K);
            esc = i.key_pressed(Key::Escape);
            slash = i.key_pressed(Key::Slash);
            key_n = i.key_pressed(Key::N);
            key_s = i.key_pressed(Key::S);
            help = i.key_pressed(Key::Questionmark)
                || i.events
                    .iter()
                    .any(|ev| matches!(ev, Event::Text(t) if t == "?"));
            move_down = i.key_pressed(Key::J) || i.key_pressed(Key::ArrowDown);
            move_up = i.key_pressed(Key::K) || i.key_pressed(Key::ArrowUp);
            enter = i.key_pressed(Key::Enter);
        });

        if cmd_k {
            self.open_modal(ActiveModal::CommandPalette);
        } else if esc {
            if self.state.inline_edit.is_some() {
                self.state.inline_edit = None;
            } else if self.state.active_modal != ActiveModal::None {
                self.state.active_modal = ActiveModal::None;
            } else if self.state.inspector.is_some() {
                if self.inspector_is_dirty() && !self.state.inspector_discard_confirm {
                    self.state.inspector_discard_confirm = true;
                } else {
                    self.state.inspector = self.state.inspector_pending_draft.take();
                    self.state.inspector_discard_confirm = false;
                }
            }
        } else if !wants_kb
            && self.state.inline_edit.is_none()
            && self.state.active_modal == ActiveModal::None
        {
            if slash {
                self.state.focus_search = true;
            } else if key_n {
                self.state.inspector = Some(ContactDraft::new_empty());
            } else if key_s {
                self.pending_host_actions.push(HostAction::TriggerSync {
                    provider: None,
                    force: false,
                });
            } else if help {
                self.open_modal(ActiveModal::Help);
            } else if move_down {
                self.move_row_focus(true);
            } else if move_up {
                self.move_row_focus(false);
            } else if enter
                && let Some(id) = self.state.focused_contact_id
                && let Some(contact) = self.state.contacts.iter().find(|c| c.id == id)
            {
                self.state.inspector = Some(ContactDraft::from_contact(contact));
            }
        }
    }

    fn run_command_list(&mut self, commands: Vec<Command>) {
        for cmd in commands {
            if let Err(err) = self.dispatch(cmd) {
                self.state.live_status = err.to_string();
            }
        }
    }

    /// Render the complete desktop application frame.
    pub fn render(&mut self, ui: &mut Ui) {
        let ctx = ui.ctx().clone();
        if !self.fonts_installed {
            install_fonts(&ctx);
            self.fonts_installed = true;
        }
        let palette = apply_theme(&ctx, self.state.theme_mode, self.state.density);
        self.handle_shortcuts(&ctx);

        // Live-region bottom status bar.
        let status_frame = egui::Frame::NONE
            .fill(palette.panel)
            .stroke(Stroke::new(1.0, palette.divider))
            .inner_margin(Margin::symmetric(14, 5));
        Panel::bottom("cc_status_bar")
            .frame(status_frame)
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    if self.state.sync_running {
                        egui::Frame::NONE
                            .fill(palette.warn_soft)
                            .stroke(Stroke::new(1.0, palette.warn))
                            .corner_radius(egui::CornerRadius::same(5))
                            .inner_margin(Margin::symmetric(7, 2))
                            .show(ui, |ui| {
                                ui.horizontal(|ui| {
                                    ui.spacing_mut().item_spacing.x = 5.0;
                                    crate::icons::paint_spinner(ui, 11.0, palette.warn);
                                    ui.label(
                                        RichText::new("Syncing...")
                                            .font(crate::theme::semibold_font(10.5))
                                            .color(palette.warn),
                                    );
                                });
                            });
                    } else {
                        pill_badge(
                            ui,
                            "Idle",
                            palette.accent_text,
                            palette.accent_soft,
                            palette.border,
                        );
                    }
                    let status_resp = ui.label(
                        RichText::new(self.state.live_status.to_ascii_uppercase())
                            .font(crate::theme::semibold_font(10.0))
                            .color(palette.text_muted),
                    );
                    status_resp.widget_info(|| {
                        egui::WidgetInfo::labeled(
                            egui::Role::Label,
                            true,
                            format!("Status: {}", self.state.live_status),
                        )
                    });
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.label(
                            RichText::new(
                                format!(
                                    "{} contacts · {} pending",
                                    self.state.contacts.len(),
                                    self.state.dry_run.total
                                )
                                .to_ascii_uppercase(),
                            )
                            .font(crate::theme::semibold_font(10.0))
                            .color(palette.text_muted),
                        );
                    });
                });
            });

        // Left navigation sidebar.
        if let Some(sidebar_action) = render_sidebar(ui, &mut self.state, &self.catalog, &palette) {
            match sidebar_action {
                SidebarAction::Navigate(nav) => self.set_nav(nav),
                SidebarAction::OpenModal(modal) => self.open_modal(modal),
            }
        }

        // Sleek top HeaderBar across the main workspace.
        let header_out = render_header_bar(ui, &mut self.state, &self.catalog, &palette);
        if let Some(draft) = header_out.open_inspector {
            self.state.inspector = Some(draft);
        }
        if let Some(modal) = header_out.open_modal {
            self.open_modal(modal);
        }
        self.pending_host_actions.extend(header_out.host_actions);

        // Right Inspector drawer.
        if let Some(inspector_action) = render_inspector(
            ui,
            &mut self.state,
            &mut self.avatar_cache,
            &self.catalog,
            &palette,
        ) {
            match inspector_action {
                InspectorAction::Save(cmd) => match self.dispatch(cmd) {
                    Ok(CommandOutput::Contact(saved)) => {
                        self.state.live_status =
                            format!("Saved {} {}", saved.first_name, saved.last_name);
                        self.state.inspector = None;
                        self.state.inspector_discard_confirm = false;
                        self.state.inspector_pending_draft = None;
                    }
                    Ok(_) => {
                        self.state.inspector = None;
                        self.state.inspector_discard_confirm = false;
                        self.state.inspector_pending_draft = None;
                    }
                    Err(err) => self.state.live_status = err.to_string(),
                },
                InspectorAction::Delete(cmd) => {
                    if let Err(err) = self.dispatch(cmd) {
                        self.state.live_status = err.to_string();
                    } else {
                        self.state.live_status = "Moved contact to 90-day Trash".to_owned();
                        self.state.inspector = None;
                        self.state.inspector_discard_confirm = false;
                        self.state.inspector_pending_draft = None;
                    }
                }
                InspectorAction::PickPhoto(id) => {
                    self.pending_host_actions
                        .push(HostAction::PickContactPhoto(id));
                }
                InspectorAction::RemovePhoto(id) => {
                    if let Err(err) = self.dispatch(Command::SetContactAvatar {
                        contact_id: id,
                        bytes: None,
                    }) {
                        self.state.live_status = err.to_string();
                    } else {
                        self.state.live_status = "Removed contact photo".to_owned();
                    }
                }
                InspectorAction::CopyText { label, value } => {
                    ctx.copy_text(value);
                    self.state.live_status = format!("Copied {label} to clipboard");
                }
                InspectorAction::OpenSmartFill => self.open_modal(ActiveModal::SmartFill),
                InspectorAction::Close => {
                    self.state.inspector = self.state.inspector_pending_draft.take();
                    self.state.inspector_discard_confirm = false;
                }
            }
        }

        // Main central content area.
        let central_frame = egui::Frame::NONE.fill(palette.bg);
        CentralPanel::default()
            .frame(central_frame)
            .show(ui, |ui| match self.state.nav {
                NavSection::Dashboard => {
                    let out = render_dashboard(ui, &self.state, &self.catalog, &palette);
                    if let Some(nav) = out.navigate {
                        self.set_nav(nav);
                    }
                    if let Some((modal, tab)) = out.open_modal {
                        if let Some(t) = tab {
                            self.state.merge_tab = t;
                        }
                        self.open_modal(modal);
                    }
                    if let Some(draft) = out.open_inspector {
                        self.state.inspector = Some(draft);
                    }
                    self.pending_host_actions.extend(out.host_actions);
                    self.run_command_list(out.commands);
                }
                NavSection::SyncSources => {
                    let out = render_sync_sources(ui, &mut self.state, &self.catalog, &palette);
                    if let Some(tab) = out.open_help_tab {
                        self.state.help_tab = tab;
                        self.open_modal(ActiveModal::Help);
                    }
                    if let Some(m) = out.open_modal {
                        self.open_modal(m);
                    }
                    if let Some(provider) = out.open_add_account {
                        self.open_modal(ActiveModal::AddAccount);
                        self.state.account_draft.set_provider(provider);
                    }
                    self.pending_host_actions.extend(out.host_actions);
                    self.run_command_list(out.commands);
                }
                NavSection::Backups => {
                    let out = render_backups(ui, &mut self.state, &self.catalog, &palette);
                    if let Some(tab) = out.open_help_tab {
                        self.state.help_tab = tab;
                        self.open_modal(ActiveModal::Help);
                    }
                    if let Some(m) = out.open_modal {
                        self.open_modal(m);
                    }
                    self.run_command_list(out.commands);
                }
                NavSection::Trash => {
                    let out = render_trash(ui, &self.state, &self.catalog, &palette);
                    if let Some(tab) = out.open_help_tab {
                        self.state.help_tab = tab;
                        self.open_modal(ActiveModal::Help);
                    }
                    if let Some(m) = out.open_modal {
                        self.open_modal(m);
                    }
                    self.run_command_list(out.commands);
                }
                NavSection::Activity => {
                    let out = render_activity(ui, &mut self.state, &self.catalog, &palette);
                    if let Some(m) = out.open_modal {
                        self.open_modal(m);
                    }
                    self.pending_host_actions.extend(out.host_actions);
                    self.run_command_list(out.commands);
                }
                _ => {
                    let mut table_ctx = TableCtx {
                        avatar_cache: &mut self.avatar_cache,
                        catalog: &self.catalog,
                        palette: &palette,
                    };
                    let out = render_contacts_view(ui, &mut self.state, &mut table_ctx);
                    if out.close_inspector {
                        self.state.inspector = None;
                        self.state.inspector_discard_confirm = false;
                        self.state.inspector_pending_draft = None;
                    } else if let Some(draft) = out.open_inspector {
                        self.request_open_inspector(draft);
                    }
                    if let Some(modal) = out.open_modal {
                        self.open_modal(modal);
                    }
                    if let Some(provider) = out.open_add_account {
                        self.open_modal(ActiveModal::AddAccount);
                        self.state.account_draft.set_provider(provider);
                    }
                    if let Some(tab) = out.open_help_tab {
                        self.state.help_tab = tab;
                        self.open_modal(ActiveModal::Help);
                    }
                    self.pending_host_actions.extend(out.host_actions);
                    self.run_command_list(out.commands);
                }
            });

        // Active modal overlays.
        let modal_out = render_modals(&ctx, &mut self.state, &self.catalog, &palette);
        if let Some(draft) = modal_out.open_inspector {
            self.state.inspector = Some(draft);
        }
        if let Some(nav) = modal_out.navigate {
            self.set_nav(nav);
        }
        if let Some(m) = modal_out.open_modal {
            self.open_modal(m);
        }
        if modal_out.close {
            self.state.active_modal = ActiveModal::None;
        }
        self.pending_host_actions.extend(modal_out.host_actions);
        self.run_command_list(modal_out.commands);

        // Bottom-right ArtCraft-style toast notifications.
        self.render_toasts(&ctx, &palette);
    }
}
