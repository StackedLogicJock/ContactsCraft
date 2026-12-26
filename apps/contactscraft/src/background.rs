//! Scheduled quiet background sync worker running on an isolated Tokio thread.

use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, Sender};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use chrono::{DateTime, Utc};
use contactscraft_core::ProviderKind;
use contactscraft_engine::{Command, CommandOutput, CredentialStore, Engine, FileCredentialStore};
use contactscraft_sync::{
    LoopbackOAuthListener, PkcePair, ProviderCredentials, TokenExchangeParams,
    build_google_auth_url, build_m365_auth_url, build_oauth_http_client, exchange_oauth_code,
    fetch_oauth_email, oauth_token_url,
};

/// Parameters to run an interactive PKCE browser OAuth2 sign-in flow.
#[derive(Debug, Clone)]
pub struct OAuthStartParams {
    pub account_id: String,
    pub provider: ProviderKind,
    pub client_id: String,
    pub client_secret: Option<String>,
    pub tenant_id: Option<String>,
}

/// Commands sent from the UI thread to the background sync worker.
#[derive(Debug, Clone)]
pub enum BackgroundSyncCommand {
    SyncNow {
        provider: Option<String>,
        force: bool,
    },
    StartOAuth(OAuthStartParams),
    Shutdown,
}

/// Status events emitted from the background sync worker to the UI thread.
#[derive(Debug, Clone)]
pub enum BackgroundSyncEvent {
    Started(Option<String>),
    Completed(String),
    Error(String),
    OpenUrl(String),
    OAuthCompleted(String),
    OAuthFailed(String),
}

/// Handle controlling the background sync thread.
pub struct BackgroundSyncHandle {
    tx: Sender<BackgroundSyncCommand>,
    rx: Receiver<BackgroundSyncEvent>,
    _worker: Option<JoinHandle<()>>,
}

fn emit_event(
    tx: &Sender<BackgroundSyncEvent>,
    egui_ctx: &eframe::egui::Context,
    event: BackgroundSyncEvent,
) {
    let _ = tx.send(event);
    egui_ctx.request_repaint();
}

impl BackgroundSyncHandle {
    /// Start the background sync worker targeting `db_path` and `backup_dir`.
    #[must_use]
    pub fn spawn(
        db_path: PathBuf,
        backup_dir: PathBuf,
        creds_path: PathBuf,
        egui_ctx: eframe::egui::Context,
    ) -> Self {
        let (cmd_tx, cmd_rx) = mpsc::channel::<BackgroundSyncCommand>();
        let (evt_tx, evt_rx) = mpsc::channel::<BackgroundSyncEvent>();

        let worker = thread::Builder::new()
            .name("contactscraft-bg-sync".to_owned())
            .spawn(move || {
                let Ok(rt) = tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                else {
                    emit_event(
                        &evt_tx,
                        &egui_ctx,
                        BackgroundSyncEvent::Error(
                            "failed starting background sync runtime".to_owned(),
                        ),
                    );
                    return;
                };

                let mut last_auto_sync: Option<DateTime<Utc>> = None;
                loop {
                    match cmd_rx.recv_timeout(Duration::from_secs(60)) {
                        Ok(BackgroundSyncCommand::Shutdown)
                        | Err(mpsc::RecvTimeoutError::Disconnected) => {
                            break;
                        }
                        Ok(BackgroundSyncCommand::SyncNow { provider, force }) => {
                            let ctx = SyncJobCtx {
                                rt: &rt,
                                db_path: &db_path,
                                backup_dir: &backup_dir,
                                creds_path: &creds_path,
                                evt_tx: &evt_tx,
                                egui_ctx: &egui_ctx,
                            };
                            run_sync_once(&ctx, provider, force);
                            last_auto_sync = Some(Utc::now());
                        }
                        Ok(BackgroundSyncCommand::StartOAuth(params)) => {
                            let oauth_db_path = db_path.clone();
                            let oauth_backup_dir = backup_dir.clone();
                            let oauth_creds_path = creds_path.clone();
                            let oauth_evt_tx = evt_tx.clone();
                            let oauth_egui_ctx = egui_ctx.clone();
                            let _ = thread::Builder::new()
                                .name("contactscraft-oauth".to_owned())
                                .spawn(move || {
                                    let Ok(oauth_rt) =
                                        tokio::runtime::Builder::new_current_thread()
                                            .enable_all()
                                            .build()
                                    else {
                                        emit_event(
                                            &oauth_evt_tx,
                                            &oauth_egui_ctx,
                                            BackgroundSyncEvent::OAuthFailed(
                                                "failed starting OAuth runtime".to_owned(),
                                            ),
                                        );
                                        return;
                                    };
                                    run_oauth_once(
                                        &oauth_rt,
                                        &oauth_db_path,
                                        &oauth_backup_dir,
                                        &oauth_creds_path,
                                        params,
                                        &oauth_evt_tx,
                                        &oauth_egui_ctx,
                                    );
                                });
                        }
                        Err(mpsc::RecvTimeoutError::Timeout) => {
                            if is_auto_sync_due(&db_path, &backup_dir, &creds_path, last_auto_sync)
                            {
                                let ctx = SyncJobCtx {
                                    rt: &rt,
                                    db_path: &db_path,
                                    backup_dir: &backup_dir,
                                    creds_path: &creds_path,
                                    evt_tx: &evt_tx,
                                    egui_ctx: &egui_ctx,
                                };
                                run_sync_once(&ctx, None, false);
                                last_auto_sync = Some(Utc::now());
                            }
                        }
                    }
                }
            })
            .ok();

        Self {
            tx: cmd_tx,
            rx: evt_rx,
            _worker: worker,
        }
    }

    /// Trigger an immediate sync cycle.
    pub fn trigger_sync(&self, provider: Option<String>, force: bool) {
        let _ = self
            .tx
            .send(BackgroundSyncCommand::SyncNow { provider, force });
    }

    /// Start an interactive browser OAuth2 PKCE sign-in flow on the background runtime.
    pub fn start_oauth(&self, params: OAuthStartParams) {
        let _ = self.tx.send(BackgroundSyncCommand::StartOAuth(params));
    }

    /// Poll all pending background sync events without blocking the UI thread.
    #[must_use]
    pub fn poll_events(&self) -> Vec<BackgroundSyncEvent> {
        let mut events = Vec::new();
        while let Ok(evt) = self.rx.try_recv() {
            events.push(evt);
        }
        events
    }
}

impl Drop for BackgroundSyncHandle {
    fn drop(&mut self) {
        let _ = self.tx.send(BackgroundSyncCommand::Shutdown);
    }
}

fn is_auto_sync_due(
    db_path: &Path,
    backup_dir: &Path,
    creds_path: &Path,
    last_auto_sync: Option<DateTime<Utc>>,
) -> bool {
    let Ok(mut engine) = Engine::open(
        db_path,
        backup_dir.to_path_buf(),
        None,
        Box::new(FileCredentialStore::new(creds_path.to_path_buf())),
    ) else {
        return false;
    };
    let Ok(CommandOutput::Accounts { accounts }) = engine.dispatch(Command::ListAccounts) else {
        return false;
    };
    let min_interval = accounts
        .iter()
        .filter(|a| a.enabled && a.auto_sync_minutes > 0)
        .map(|a| i64::from(a.auto_sync_minutes))
        .min();
    let Some(minutes) = min_interval else {
        return false;
    };
    match last_auto_sync {
        None => true,
        Some(prev) => Utc::now().signed_duration_since(prev).num_minutes() >= minutes,
    }
}

fn run_oauth_once(
    rt: &tokio::runtime::Runtime,
    db_path: &Path,
    backup_dir: &Path,
    creds_path: &Path,
    params: OAuthStartParams,
    evt_tx: &Sender<BackgroundSyncEvent>,
    egui_ctx: &eframe::egui::Context,
) {
    let result = rt.block_on(execute_oauth_flow(
        db_path, backup_dir, creds_path, &params, evt_tx, egui_ctx,
    ));
    match result {
        Ok(msg) => {
            crate::logging::log_info(&format!("OAuth completed: {msg}"));
            emit_event(evt_tx, egui_ctx, BackgroundSyncEvent::OAuthCompleted(msg));
        }
        Err(err) => {
            crate::logging::log_error(&format!("OAuth failed: {err}"));
            emit_event(evt_tx, egui_ctx, BackgroundSyncEvent::OAuthFailed(err));
        }
    }
}

async fn execute_oauth_flow(
    db_path: &Path,
    backup_dir: &Path,
    creds_path: &Path,
    params: &OAuthStartParams,
    evt_tx: &Sender<BackgroundSyncEvent>,
    egui_ctx: &eframe::egui::Context,
) -> Result<String, String> {
    let listener = LoopbackOAuthListener::bind_localhost()
        .await
        .map_err(|e| e.to_string())?;
    let pkce = PkcePair::generate();
    let (auth_url, scope) = match params.provider {
        ProviderKind::Google => (
            build_google_auth_url(&params.client_id, listener.redirect_uri(), &pkce)
                .map_err(|e| e.to_string())?,
            Some("openid email https://www.googleapis.com/auth/contacts"),
        ),
        ProviderKind::M365 => {
            let tenant = params.tenant_id.as_deref().unwrap_or("common");
            (
                build_m365_auth_url(&params.client_id, tenant, listener.redirect_uri(), &pkce)
                    .map_err(|e| e.to_string())?,
                Some("offline_access User.Read Contacts.ReadWrite"),
            )
        }
        _ => {
            return Err("Browser OAuth2 is only supported for Google and Microsoft 365".to_owned());
        }
    };

    let redirect_uri = listener.redirect_uri().to_owned();
    crate::logging::log_info(&format!(
        "OAuth loopback listener ready (provider={}, account_id={}, redirect_uri={redirect_uri})",
        params.provider.as_key(),
        params.account_id
    ));
    emit_event(evt_tx, egui_ctx, BackgroundSyncEvent::OpenUrl(auth_url));
    let code = listener
        .wait_for_code(&pkce.state, Duration::from_secs(300))
        .await
        .map_err(|e| e.to_string())?;
    let token_url =
        oauth_token_url(params.provider, params.tenant_id.as_deref()).map_err(|e| e.to_string())?;
    let http = build_oauth_http_client().map_err(|e| e.to_string())?;
    let mut creds = exchange_oauth_code(
        &http,
        TokenExchangeParams {
            token_url: &token_url,
            client_id: &params.client_id,
            client_secret: params.client_secret.as_deref(),
            tenant_id: params.tenant_id.as_deref(),
            code: &code,
            verifier: &pkce.verifier,
            redirect_uri: &redirect_uri,
            scope,
            now: Utc::now(),
        },
    )
    .await
    .map_err(|e| e.to_string())?;

    let fetched_email = if let ProviderCredentials::OAuth2 {
        access_token,
        email,
        ..
    } = &mut creds
    {
        if email.is_none() {
            *email = fetch_oauth_email(&http, params.provider, access_token).await;
        }
        email.clone()
    } else {
        None
    };
    crate::logging::log_info(&format!(
        "OAuth token exchange succeeded (provider={}, account_id={}, email_hydrated={})",
        params.provider.as_key(),
        params.account_id,
        fetched_email.is_some()
    ));

    let mut store = FileCredentialStore::new(creds_path.to_path_buf());
    store
        .set(&params.account_id, creds)
        .map_err(|e| e.to_string())?;

    if let Some(ref email) = fetched_email
        && let Ok(mut engine) = Engine::open(
            db_path,
            backup_dir.to_path_buf(),
            None,
            Box::new(FileCredentialStore::new(creds_path.to_path_buf())),
        )
        && let Ok(CommandOutput::Accounts { accounts }) = engine.dispatch(Command::ListAccounts)
        && let Some(mut acc) = accounts.iter().find(|a| a.id == params.account_id).cloned()
    {
        acc.account_email = Some(email.clone());
        let name_is_default = acc.name.starts_with("Google Contacts")
            || acc.name.starts_with("Microsoft 365")
            || acc.name.trim().is_empty();
        if name_is_default {
            let candidate = match acc.provider {
                ProviderKind::Google => format!("Google ({email})"),
                ProviderKind::M365 => format!("Microsoft 365 ({email})"),
                _ => acc.name.clone(),
            };
            let taken = accounts.iter().any(|other| {
                other.id != acc.id
                    && other.provider == acc.provider
                    && other.name.eq_ignore_ascii_case(&candidate)
            });
            if !taken {
                acc.name = candidate;
            }
        }
        let _ = engine.dispatch(Command::UpdateAccount { account: acc });
    }

    Ok(match fetched_email {
        Some(email) => format!("Connected {email}"),
        None => format!("Connected account {}", params.account_id),
    })
}

struct SyncJobCtx<'a> {
    rt: &'a tokio::runtime::Runtime,
    db_path: &'a Path,
    backup_dir: &'a Path,
    creds_path: &'a Path,
    evt_tx: &'a Sender<BackgroundSyncEvent>,
    egui_ctx: &'a eframe::egui::Context,
}

fn run_sync_once(ctx: &SyncJobCtx<'_>, provider: Option<String>, force: bool) {
    crate::logging::log_info(&format!(
        "Background sync started (provider={}, force={force})",
        provider.as_deref().unwrap_or("all")
    ));
    emit_event(
        ctx.evt_tx,
        ctx.egui_ctx,
        BackgroundSyncEvent::Started(provider.clone()),
    );
    let mut engine = match Engine::open(
        ctx.db_path,
        ctx.backup_dir.to_path_buf(),
        None,
        Box::new(FileCredentialStore::new(ctx.creds_path.to_path_buf())),
    ) {
        Ok(e) => e,
        Err(err) => {
            crate::logging::log_error(&format!("Failed opening engine for sync: {err}"));
            emit_event(
                ctx.evt_tx,
                ctx.egui_ctx,
                BackgroundSyncEvent::Error(err.to_string()),
            );
            return;
        }
    };
    let res = ctx.rt.block_on(engine.dispatch_async(Command::SyncRun {
        provider_filter: provider,
        force,
    }));
    match res {
        Ok(CommandOutput::SyncResult(report)) => {
            for (acc_id, acc_report) in &report.accounts {
                if let Some(err) = acc_report.error.as_deref() {
                    crate::logging::log_error(&format!("Account {acc_id} sync error: {err}"));
                } else {
                    crate::logging::log_info(&format!(
                        "Account {acc_id}: pulled={}, pushed={}, deleted={}, conflicts={}, skipped={}",
                        acc_report.pulled,
                        acc_report.pushed,
                        acc_report.deleted,
                        acc_report.conflicts,
                        acc_report.skipped
                    ));
                }
            }
            let msg = format!(
                "Sync finished: {} pulled, {} pushed, {} conflicts",
                report.pulled, report.pushed, report.conflicts
            );
            crate::logging::log_info(&msg);
            emit_event(
                ctx.evt_tx,
                ctx.egui_ctx,
                BackgroundSyncEvent::Completed(msg),
            );
        }
        Ok(_) => {
            crate::logging::log_info("Sync finished");
            emit_event(
                ctx.evt_tx,
                ctx.egui_ctx,
                BackgroundSyncEvent::Completed("Sync finished".to_owned()),
            );
        }
        Err(err) => {
            crate::logging::log_error(&format!("Background sync failed: {err}"));
            emit_event(
                ctx.evt_tx,
                ctx.egui_ctx,
                BackgroundSyncEvent::Error(err.to_string()),
            );
        }
    }
}
