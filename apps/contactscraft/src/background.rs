//! Scheduled quiet background sync worker running on an isolated Tokio thread.

use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, Sender};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use chrono::{DateTime, Utc};
use contactscraft_engine::{Command, CommandOutput, Engine, FileCredentialStore};

/// Commands sent from the UI thread to the background sync worker.
#[derive(Debug, Clone)]
pub enum BackgroundSyncCommand {
    SyncNow {
        provider: Option<String>,
        force: bool,
    },
    Shutdown,
}

/// Status events emitted from the background sync worker to the UI thread.
#[derive(Debug, Clone)]
pub enum BackgroundSyncEvent {
    Started,
    Completed(String),
    Error(String),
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
