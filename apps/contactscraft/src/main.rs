//! Desktop GUI entrypoint for ContactsCraft with background sync, persistent prefs, and optional system tray.

mod background;
mod logging;
mod tray;

use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use contactscraft_engine::{
    AppPrefs, Command, Engine, ExportFormat, FileCredentialStore, SettingsLocation, SettingsStore,
    open_prefs_store,
};
use contactscraft_ui::{ContactsCraftApp, HostAction, RuntimeInfo};
use eframe::egui::ViewportCommand;

use crate::background::{BackgroundSyncEvent, BackgroundSyncHandle, OAuthStartParams};
use crate::tray::{DesktopTray, TrayAction};

const MAX_PHOTO_BYTES: u64 = 10 * 1024 * 1024;

#[derive(Debug, Parser)]
#[command(name = "contactscraft", version, about = "ContactsCraft desktop app")]
struct Cli {
    /// Path to SQLite hub database (defaults to OS app data directory).
    #[arg(long)]
    db: Option<PathBuf>,
    /// Directory for partitioned `.vcf` backup snapshots.
    #[arg(long = "backup-dir")]
    backup_dir: Option<PathBuf>,
}

struct DesktopShell {
    app: ContactsCraftApp,
    prefs_store: SettingsStore<AppPrefs>,
    bg_sync: BackgroundSyncHandle,
    tray: Option<DesktopTray>,
    data_dir: PathBuf,
    logs_dir: PathBuf,
}

fn open_directory_in_os(path: &std::path::Path) -> Result<(), String> {
    std::fs::create_dir_all(path).map_err(|e| format!("failed creating folder: {e}"))?;
    #[cfg(target_os = "macos")]
    let mut cmd = std::process::Command::new("open");
    #[cfg(target_os = "windows")]
    let mut cmd = std::process::Command::new("explorer");
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = std::process::Command::new("xdg-open");
    cmd.arg(path)
        .spawn()
        .map_err(|e| format!("failed opening folder: {e}"))?;
    Ok(())
}

impl Drop for DesktopShell {
    fn drop(&mut self) {
        let _ = self.prefs_store.flush();
    }
}

impl DesktopShell {
    fn handle_host_actions(&mut self) {
        for action in self.app.take_host_actions() {
            match action {
                HostAction::TriggerSync { provider, force } => {
                    let target = provider.clone().unwrap_or_else(|| "all".to_owned());
                    logging::log_info(&format!("Triggering sync (target={target}, force={force})"));
                    self.app.set_syncing_target(Some(target));
                    self.app.notify("Syncing accounts...");
                    self.bg_sync.trigger_sync(provider, force);
                }
                HostAction::StartBrowserOAuth {
                    account_id,
                    provider,
                    client_id,
                    client_secret,
                    tenant_id,
                } => {
                    logging::log_info(&format!(
                        "Starting browser OAuth (provider={}, account_id={account_id})",
                        provider.as_key()
                    ));
                    self.app.set_oauth_in_progress(Some(account_id.clone()));
                    self.app.notify("Waiting for browser sign-in...");
                    self.bg_sync.start_oauth(OAuthStartParams {
                        account_id,
                        provider,
                        client_id,
                        client_secret,
                        tenant_id,
                    });
                }
                HostAction::PickImportFile => {
                    if let Some(path) = rfd::FileDialog::new()
                        .add_filter("Contacts", &["vcf", "csv"])
                        .pick_file()
                    {
                        match self.app.dispatch(Command::ImportFile { path }) {
                            Ok(contactscraft_engine::CommandOutput::Imported(report)) => {
                                let msg = format!(
                                    "Imported {} contact(s), skipped {} duplicate(s)",
                                    report.imported, report.skipped
                                );
                                logging::log_info(&msg);
                                self.app.notify(msg);
                            }
                            Ok(_) => self.app.notify("Imported contacts file"),
                            Err(err) => {
                                logging::log_error(&format!("Import failed: {err}"));
                                self.app.notify(err.to_string());
                            }
                        }
                    }
                }
                HostAction::PickExportFile(format) => {
                    let (label, ext) = match format {
                        ExportFormat::Vcf => ("vCard", "vcf"),
                        ExportFormat::Csv => ("CSV", "csv"),
                    };
                    if let Some(path) = rfd::FileDialog::new()
                        .add_filter(label, &[ext])
                        .set_file_name(format!("contactscraft-export.{ext}"))
                        .save_file()
                    {
                        match self.app.dispatch(Command::ExportFile { path, format }) {
                            Ok(contactscraft_engine::CommandOutput::Exported(report)) => {
                                let msg = format!(
                                    "Exported {} contact(s) to {}",
                                    report.exported,
                                    report
                                        .path
                                        .file_name()
                                        .and_then(|n| n.to_str())
                                        .unwrap_or("export file")
                                );
                                logging::log_info(&msg);
                                self.app.notify(msg);
                            }
                            Ok(_) => self.app.notify("Exported contacts file"),
                            Err(err) => {
                                logging::log_error(&format!("Export failed: {err}"));
                                self.app.notify(err.to_string());
                            }
                        }
                    }
                }
                HostAction::ExportDiagnostics(text) => {
                    let stamp = chrono::Utc::now().format("%Y-%m-%d");
                    if let Some(path) = rfd::FileDialog::new()
                        .add_filter("Text", &["txt"])
                        .set_file_name(format!("contactscraft-diagnostics-{stamp}.txt"))
                        .save_file()
                    {
                        let tail = logging::read_recent_log_tail(200);
                        let payload = if tail.is_empty() {
                            text
                        } else {
                            format!(
                                "{text}\n\n=== Runtime Log Tail (contactscraft.log) ===\n{tail}\n"
                            )
                        };
                        match std::fs::write(&path, payload.as_bytes()) {
                            Ok(()) => self.app.notify(format!(
                                "Exported diagnostics to {}",
                                path.file_name()
                                    .and_then(|n| n.to_str())
                                    .unwrap_or("diagnostics.txt")
                            )),
                            Err(err) => {
                                logging::log_error(&format!("Failed to export diagnostics: {err}"));
                                self.app
                                    .notify(format!("Failed to export diagnostics: {err}"));
                            }
                        }
                    }
                }
                HostAction::PickContactPhoto(contact_id) => {
                    self.pick_contact_photo(contact_id);
                }
                HostAction::OpenDataFolder => {
                    if let Err(err) = open_directory_in_os(&self.data_dir) {
                        logging::log_error(&err);
                        self.app.notify(err);
                    }
                }
                HostAction::OpenLogsFolder => {
                    if let Err(err) = open_directory_in_os(&self.logs_dir) {
                        logging::log_error(&err);
                        self.app.notify(err);
                    }
                }
            }
        }
    }

    fn pick_contact_photo(&mut self, contact_id: uuid::Uuid) {
        let Some(path) = rfd::FileDialog::new()
            .add_filter("Images", &["png", "jpg", "jpeg"])
            .pick_file()
        else {
            return;
        };
        let meta = match std::fs::metadata(&path) {
            Ok(m) => m,
            Err(err) => {
                self.app.notify(format!("Failed to read photo: {err}"));
                return;
            }
        };
        if meta.len() > MAX_PHOTO_BYTES {
            self.app
                .notify("Photo exceeds 10 MB limit; please choose a smaller image.");
            return;
        }
        let bytes = match std::fs::read(&path) {
            Ok(b) => b,
            Err(err) => {
                self.app.notify(format!("Failed to read photo: {err}"));
                return;
            }
        };
        match self.app.dispatch(Command::SetContactAvatar {
            contact_id,
            bytes: Some(bytes),
        }) {
            Ok(_) => self.app.notify("Updated contact photo"),
            Err(err) => self.app.notify(err.to_string()),
        }
    }

    fn poll_background_events(&mut self, ctx: &eframe::egui::Context) {
        for evt in self.bg_sync.poll_events() {
            match evt {
                BackgroundSyncEvent::Started(provider) => {
                    let target = provider.unwrap_or_else(|| "all".to_owned());
                    self.app.set_syncing_target(Some(target));
                    self.app.notify("Syncing accounts...");
                }
                BackgroundSyncEvent::Completed(msg) => {
                    self.app.set_syncing_target(None);
                    self.app.reload();
                    self.app.notify(msg);
                }
                BackgroundSyncEvent::Error(err) => {
                    self.app.set_syncing_target(None);
                    self.app.reload();
                    self.app.notify(err);
                }
                BackgroundSyncEvent::OpenUrl(url) => {
                    ctx.open_url(eframe::egui::OpenUrl::new_tab(url));
                }
                BackgroundSyncEvent::OAuthCompleted(message) => {
                    self.app.set_oauth_in_progress(None);
                    self.app.reload();
                    self.app.notify(message);
                }
                BackgroundSyncEvent::OAuthFailed(err) => {
                    self.app.set_oauth_in_progress(None);
                    self.app.notify(err);
                }
            }
        }
    }

    fn poll_tray(&mut self, ctx: &eframe::egui::Context) {
        let Some(tray) = &self.tray else {
            return;
        };
        for action in tray.poll_actions() {
            match action {
                TrayAction::ShowWindow => {
                    ctx.send_viewport_cmd(ViewportCommand::Visible(true));
                    ctx.send_viewport_cmd(ViewportCommand::Focus);
                }
                TrayAction::SyncNow => {
                    self.bg_sync.trigger_sync(None, false);
                }
                TrayAction::Quit => {
                    ctx.send_viewport_cmd(ViewportCommand::Close);
                }
            }
        }
    }

    fn persist_prefs_if_changed(&mut self) {
        let next = self.app.export_prefs();
        if self.prefs_store.set(next) {
            let _ = self.prefs_store.flush();
        }
    }
}

impl eframe::App for DesktopShell {
    fn ui(&mut self, ui: &mut eframe::egui::Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        self.poll_tray(&ctx);
        self.poll_background_events(&ctx);
        self.app.render(ui);
        self.handle_host_actions();
        self.persist_prefs_if_changed();
    }
}

fn default_data_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("ContactsCraft")
}

fn load_app_icon() -> Option<std::sync::Arc<eframe::egui::IconData>> {
    const ICON_PNG: &[u8] =
        include_bytes!("../../../assets/app-icon/hicolor/256x256/apps/contactscraft.png");
    let img = image::load_from_memory(ICON_PNG).ok()?.to_rgba8();
    let (width, height) = img.dimensions();
    Some(std::sync::Arc::new(eframe::egui::IconData {
        rgba: img.into_raw(),
        width,
        height,
    }))
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let base = default_data_dir();
    let db_path = cli.db.unwrap_or_else(|| base.join("hub.db"));
    let backup_dir = cli.backup_dir.unwrap_or_else(|| base.join("backups"));
    let creds_path = db_path.parent().map_or_else(
        || base.join("credentials.json"),
        |p| p.join("credentials.json"),
    );

    let log_path = logging::init_logging(&base);
    let data_dir = db_path
        .parent()
        .map_or_else(|| base.clone(), std::path::Path::to_path_buf);
    let logs_dir = base.join("logs");
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let loc = info.location().map_or_else(
            || "unknown".to_owned(),
            |l| format!("{}:{}", l.file(), l.line()),
        );
        let msg = info
            .payload()
            .downcast_ref::<&str>()
            .copied()
            .or_else(|| info.payload().downcast_ref::<String>().map(String::as_str))
            .unwrap_or("non-string panic payload");
        logging::log_error(&format!("PANIC at {loc}: {msg}"));
        default_hook(info);
    }));
    let google_oauth_configured = contactscraft_ui::AccountDraft::env_oauth_client_id(
        contactscraft_core::ProviderKind::Google,
    )
    .is_some();
    let m365_oauth_configured =
        contactscraft_ui::AccountDraft::env_oauth_client_id(contactscraft_core::ProviderKind::M365)
            .is_some();
    logging::log_info(&format!(
        "Starting ContactsCraft v{} (db={}, backup_dir={}, log={}, google_oauth_env={}, m365_oauth_env={})",
        env!("CARGO_PKG_VERSION"),
        db_path.display(),
        backup_dir.display(),
        log_path.display(),
        google_oauth_configured,
        m365_oauth_configured
    ));

    let engine = match Engine::open(
        &db_path,
        backup_dir.clone(),
        None,
        Box::new(FileCredentialStore::new(creds_path.clone())),
    ) {
        Ok(e) => e,
        Err(err) => {
            logging::log_error(&format!("contactscraft failed to open store: {err}"));
            eprintln!("contactscraft failed to open store: {err}");
            return ExitCode::FAILURE;
        }
    };

    let mut viewport = eframe::egui::ViewportBuilder::default()
        .with_title("ContactsCraft")
        .with_min_inner_size([960.0, 620.0])
        .with_inner_size([1240.0, 780.0]);
    if let Some(icon) = load_app_icon() {
        viewport = viewport.with_icon(icon);
    }
    let options = eframe::NativeOptions {
        viewport,
        ..eframe::NativeOptions::default()
    };

    let result = eframe::run_native(
        "ContactsCraft",
        options,
        Box::new(move |cc| {
            let prefs_store = open_prefs_store(SettingsLocation::Auto);
            let mut app = ContactsCraftApp::new(engine);
            app.apply_prefs(prefs_store.get());
            let bg_sync =
                BackgroundSyncHandle::spawn(db_path, backup_dir, creds_path, cc.egui_ctx.clone());
            let tray = DesktopTray::try_new();
            app.set_runtime_info(RuntimeInfo {
                tray_active: tray.is_some(),
                data_dir: data_dir.display().to_string(),
                logs_dir: logs_dir.display().to_string(),
            });
            Ok(Box::new(DesktopShell {
                app,
                prefs_store,
                bg_sync,
                tray,
                data_dir,
                logs_dir,
            }))
        }),
    );
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            logging::log_error(&format!("contactscraft failed to start: {err}"));
            eprintln!("contactscraft failed to start: {err}");
            ExitCode::FAILURE
        }
    }
}
