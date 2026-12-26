//! Scheduled quiet background sync worker running on an isolated Tokio thread.

use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, Sender};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use chrono::{DateTime, Utc};
use contactscraft_core::ProviderKind;
use contactscraft_engine::{Command, CommandOutput, CredentialStore, Engine, FileCredentialStore};
use contactscraft_sync::{
    LoopbackOAuthListener, PkcePair, TokenExchangeParams, build_google_auth_url,
    build_m365_auth_url, build_oauth_http_client, exchange_oauth_code, oauth_token_url,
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
    Started,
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

impl BackgroundSyncHandle {
    /// Start the background sync worker targeting `db_path` and `backup_dir`.
    #[must_use]
    pub fn spawn(db_path: PathBuf, backup_dir: PathBuf, creds_path: PathBuf) -> Self {
        let (cmd_tx, cmd_rx) = mpsc::channel::<BackgroundSyncCommand>();
        let (evt_tx, evt_rx) = mpsc::channel::<BackgroundSyncEvent>();

        let worker = thread::Builder::new()
            .name("contactscraft-bg-sync".to_owned())
            .spawn(move || {
                let Ok(rt) = tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                else {
                    let _ = evt_tx.send(BackgroundSyncEvent::Error(
                        "failed starting background sync runtime".to_owned(),
                    ));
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
                            run_sync_once(
                                &rt,
                                &db_path,
                                &backup_dir,
                                &creds_path,
                                provider,
                                force,
                                &evt_tx,
                            );
                            last_auto_sync = Some(Utc::now());
                        }
                        Ok(BackgroundSyncCommand::StartOAuth(params)) => {
                            run_oauth_once(&rt, &creds_path, params, &evt_tx);
                        }
                        Err(mpsc::RecvTimeoutError::Timeout) => {
                            if is_auto_sync_due(&db_path, &backup_dir, &creds_path, last_auto_sync)
                            {
                                run_sync_once(
                                    &rt,
                                    &db_path,
                                    &backup_dir,
                                    &creds_path,
                                    None,
                                    false,
                                    &evt_tx,
                                );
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
    creds_path: &Path,
    params: OAuthStartParams,
    evt_tx: &Sender<BackgroundSyncEvent>,
) {
    let result = rt.block_on(execute_oauth_flow(creds_path, &params, evt_tx));
    match result {
        Ok(msg) => {
            let _ = evt_tx.send(BackgroundSyncEvent::OAuthCompleted(msg));
        }
        Err(err) => {
            let _ = evt_tx.send(BackgroundSyncEvent::OAuthFailed(err));
        }
    }
}

async fn execute_oauth_flow(
    creds_path: &Path,
    params: &OAuthStartParams,
    evt_tx: &Sender<BackgroundSyncEvent>,
) -> Result<String, String> {
    let listener = LoopbackOAuthListener::bind()
        .await
        .map_err(|e| e.to_string())?;
    let pkce = PkcePair::generate();
    let (auth_url, scope) = match params.provider {
        ProviderKind::Google => (
            build_google_auth_url(&params.client_id, listener.redirect_uri(), &pkce)
                .map_err(|e| e.to_string())?,
            Some("https://www.googleapis.com/auth/contacts"),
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

    let _ = evt_tx.send(BackgroundSyncEvent::OpenUrl(auth_url));
    let redirect_uri = listener.redirect_uri().to_owned();
    let code = listener
        .wait_for_code(&pkce.state, Duration::from_secs(300))
        .await
        .map_err(|e| e.to_string())?;
    let token_url =
        oauth_token_url(params.provider, params.tenant_id.as_deref()).map_err(|e| e.to_string())?;
    let http = build_oauth_http_client().map_err(|e| e.to_string())?;
    let creds = exchange_oauth_code(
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

    let mut store = FileCredentialStore::new(creds_path.to_path_buf());
    store
        .set(&params.account_id, creds)
        .map_err(|e| e.to_string())?;
    Ok(format!("Connected account {}", params.account_id))
}

fn run_sync_once(
    rt: &tokio::runtime::Runtime,
    db_path: &Path,
    backup_dir: &Path,
    creds_path: &Path,
    provider: Option<String>,
    force: bool,
    evt_tx: &Sender<BackgroundSyncEvent>,
) {
    let _ = evt_tx.send(BackgroundSyncEvent::Started);
    let mut engine = match Engine::open(
        db_path,
        backup_dir.to_path_buf(),
        None,
        Box::new(FileCredentialStore::new(creds_path.to_path_buf())),
    ) {
        Ok(e) => e,
        Err(err) => {
            let _ = evt_tx.send(BackgroundSyncEvent::Error(err.to_string()));
            return;
        }
    };
    let res = rt.block_on(engine.dispatch_async(Command::SyncRun {
        provider_filter: provider,
        force,
    }));
    match res {
        Ok(CommandOutput::SyncResult(report)) => {
            let msg = format!(
                "Sync finished: {} pulled, {} pushed, {} conflicts",
                report.pulled, report.pushed, report.conflicts
            );
            let _ = evt_tx.send(BackgroundSyncEvent::Completed(msg));
        }
        Ok(_) => {
            let _ = evt_tx.send(BackgroundSyncEvent::Completed("Sync finished".to_owned()));
        }
        Err(err) => {
            let _ = evt_tx.send(BackgroundSyncEvent::Error(err.to_string()));
        }
    }
}
