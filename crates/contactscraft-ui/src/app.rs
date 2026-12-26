//! Root `ContactsCraftApp` orchestrating keyboard shortcuts, theme tokens, localization,
//! panels, modals, and command-first `Engine` dispatch.

use contactscraft_engine::{Command, CommandOutput, Engine, EngineError};
use egui::{CentralPanel, Context, Key, Panel, RichText, Ui};

use crate::i18n::Catalog;
use crate::inspector::{InspectorAction, render_inspector};
use crate::modals::render_modals;
use crate::sidebar::{SidebarAction, render_sidebar};
use crate::state::{ActiveModal, ContactDraft, HostAction, MergeTab, NavSection, UiState};
use crate::table::render_contacts_view;
use crate::theme::apply_theme;
use crate::views::{render_activity, render_backups, render_sync_sources, render_trash};

/// Main desktop UI state holding the command-first `Engine`.
pub struct ContactsCraftApp {
    engine: Engine,
    catalog: Catalog,
    state: UiState,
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
            pending_host_actions: Vec::new(),
        };
        app.refresh();
        app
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
    pub fn notify(&mut self, msg: impl Into<String>) {
        self.state.live_status = msg.into();
    }

    /// Mark whether background sync is currently executing.
    pub fn set_sync_running(&mut self, running: bool) {
        self.state.sync_running = running;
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
            self.state.active_modal = ActiveModal::MergeAndFix;
        }
        self.state.nav = nav;
    }

    /// Open a modal dialog.
    pub fn open_modal(&mut self, modal: ActiveModal) {
        if modal == ActiveModal::CommandPalette {
            self.state.palette_query.clear();
            self.state.focus_palette = true;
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
            .dispatch(Command::ListActivity { limit: Some(100) })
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

    fn handle_shortcuts(&mut self, ctx: &Context) {
        let wants_kb = ctx.egui_wants_keyboard_input();
        ctx.input(|i| {
            if i.modifiers.command && i.key_pressed(Key::K) {
                self.state.active_modal = ActiveModal::CommandPalette;
                self.state.palette_query.clear();
                self.state.focus_palette = true;
            } else if i.key_pressed(Key::Escape) {
                if self.state.active_modal != ActiveModal::None {
                    self.state.active_modal = ActiveModal::None;
                } else if self.state.inspector.is_some() {
                    self.state.inspector = None;
                }
            } else if !wants_kb && i.key_pressed(Key::Slash) {
                self.state.focus_search = true;
            } else if !wants_kb && i.key_pressed(Key::N) {
                self.state.inspector = Some(ContactDraft::new_empty());
            } else if !wants_kb && i.key_pressed(Key::S) {
                self.pending_host_actions.push(HostAction::TriggerSync {
                    provider: None,
                    force: false,
                });
            }
        });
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
        let palette = apply_theme(&ctx, self.state.theme_mode, self.state.density);
        self.handle_shortcuts(&ctx);

        // Live-region bottom status bar.
        Panel::bottom("cc_status_bar").show(ui, |ui| {
            ui.horizontal(|ui| {
                let sync_badge = if self.state.sync_running {
                    "Syncing..."
                } else {
                    "Idle"
                };
                ui.label(RichText::new(sync_badge).small().color(palette.accent_text));
                ui.separator();
                ui.label(
                    RichText::new(&self.state.live_status)
                        .small()
                        .color(palette.text),
                );
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.label(
                        RichText::new(format!(
                            "{} contacts · {} pending",
                            self.state.contacts.len(),
                            self.state.dry_run.total
                        ))
                        .small()
                        .color(palette.text_muted),
                    );
                });
            });
        });

        // Left navigation sidebar.
        if let Some(sidebar_action) = render_sidebar(ui, &self.state, &self.catalog, &palette) {
            match sidebar_action {
                SidebarAction::Navigate(nav) => self.set_nav(nav),
                SidebarAction::OpenModal(modal) => self.open_modal(modal),
                SidebarAction::DeleteGroup(gid) => {
                    if self.state.nav == NavSection::Group(gid) {
                        self.state.nav = NavSection::AllContacts;
                    }
                    if let Err(err) = self.dispatch(Command::DeleteGroup { id: gid }) {
                        self.state.live_status = err.to_string();
                    }
                }
                SidebarAction::DeleteSmartFilter(fid) => {
                    if self.state.nav == NavSection::SmartFilter(fid.clone()) {
                        self.state.nav = NavSection::AllContacts;
                        self.state.filter_match_ids = None;
                    }
                    if let Err(err) = self.dispatch(Command::DeleteSmartFilter { id: fid }) {
                        self.state.live_status = err.to_string();
                    }
                }
            }
        }

        // Right Inspector drawer.
        if let Some(inspector_action) =
            render_inspector(ui, &mut self.state, &self.catalog, &palette)
        {
            match inspector_action {
                InspectorAction::Save(cmd) => match self.dispatch(cmd) {
                    Ok(CommandOutput::Contact(saved)) => {
                        self.state.live_status =
                            format!("Saved {} {}", saved.first_name, saved.last_name);
                        self.state.inspector = None;
                    }
                    Ok(_) => self.state.inspector = None,
                    Err(err) => self.state.live_status = err.to_string(),
                },
                InspectorAction::Delete(cmd) => {
                    if let Err(err) = self.dispatch(cmd) {
                        self.state.live_status = err.to_string();
                    } else {
                        self.state.live_status = "Moved contact to 90-day Trash".to_owned();
                        self.state.inspector = None;
                    }
                }
                InspectorAction::OpenSmartFill => self.open_modal(ActiveModal::SmartFill),
                InspectorAction::Close => self.state.inspector = None,
            }
        }

        // Main central content area.
        CentralPanel::default().show(ui, |ui| match self.state.nav {
            NavSection::SyncSources => {
                let out = render_sync_sources(ui, &self.state, &self.catalog, &palette);
                if let Some(m) = out.open_modal {
                    self.open_modal(m);
                }
                self.pending_host_actions.extend(out.host_actions);
                self.run_command_list(out.commands);
            }
            NavSection::Backups => {
                let out = render_backups(ui, &self.state, &self.catalog, &palette);
                self.run_command_list(out.commands);
            }
            NavSection::Trash => {
                let out = render_trash(ui, &self.state, &self.catalog, &palette);
                self.run_command_list(out.commands);
            }
            NavSection::Activity => {
                let _ = render_activity(ui, &self.state, &self.catalog, &palette);
            }
            _ => {
                let out = render_contacts_view(ui, &mut self.state, &self.catalog, &palette);
                if let Some(draft) = out.open_inspector {
                    self.state.inspector = Some(draft);
                }
                if let Some(modal) = out.open_modal {
                    self.open_modal(modal);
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
    }
}
