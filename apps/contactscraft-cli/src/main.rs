//! Headless CLI and pure-Rust MCP stdio server for ContactsCraft.

mod mcp;

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand, ValueEnum};
use contactscraft_core::{BackupProvider, BackupReason, CanonicalContact, EmailEntry, PhoneEntry};
use contactscraft_engine::{AutomationRoots, Command, Engine, ExportFormat, FileCredentialStore};
use uuid::Uuid;

#[derive(Debug, Parser)]
#[command(
    name = "contactscraft-cli",
    version,
    about = "Headless CLI and MCP server for ContactsCraft"
)]
struct Cli {
    /// Path to SQLite hub database (defaults to OS app data directory).
    #[arg(long, global = true)]
    db: Option<PathBuf>,
    /// Directory for partitioned `.vcf` backup snapshots.
    #[arg(long = "backup-dir", global = true)]
    backup_dir: Option<PathBuf>,
    #[command(subcommand)]
    command: Subcommands,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum CliExportFormat {
    Vcf,
    Csv,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum CliBackupProvider {
    Macos,
    Icloud,
    Google,
    M365,
    Unified,
}

impl From<CliBackupProvider> for BackupProvider {
    fn from(p: CliBackupProvider) -> Self {
        match p {
            CliBackupProvider::Macos => Self::MacOs,
            CliBackupProvider::Icloud => Self::ICloud,
            CliBackupProvider::Google => Self::Google,
            CliBackupProvider::M365 => Self::M365,
            CliBackupProvider::Unified => Self::Unified,
        }
    }
}

#[derive(Debug, Subcommand)]
enum Subcommands {
    /// Emit engine health and safety invariant status as JSON.
    Health,
    /// Contact operations.
    Contacts {
        #[command(subcommand)]
        action: ContactActions,
    },
    /// Group operations.
    Groups {
        #[command(subcommand)]
        action: GroupActions,
    },
    /// Deduplication operations.
    Dedupe {
        #[command(subcommand)]
        action: DedupeActions,
    },
    /// Single-contact hygiene operations.
    Hygiene {
        #[command(subcommand)]
        action: HygieneActions,
    },
    /// Sync operations.
    Sync {
        #[command(subcommand)]
        action: SyncActions,
    },
    /// Backup snapshot operations.
    Backups {
        #[command(subcommand)]
        action: BackupActions,
    },
    /// 90-day Trash operations.
    Trash {
        #[command(subcommand)]
        action: TrashActions,
    },
    /// Import a `.vcf` or `.csv` / LinkedIn `Connections.csv` file.
    Import { path: PathBuf },
    /// Export contacts to `.vcf` or `.csv`.
    Export {
        path: PathBuf,
        #[arg(long, value_enum, default_value_t = CliExportFormat::Vcf)]
        format: CliExportFormat,
    },
    /// List redacted activity log entries.
    Activity {
        #[arg(long, default_value_t = 50)]
        limit: usize,
    },
    /// Start the sandboxed MCP server over stdio (requires both automation root directories).
    Mcp {
        /// Allowed directory for read operations.
        #[arg(long = "automation-read-root")]
        automation_read_root: Option<PathBuf>,
        /// Allowed directory for write operations.
        #[arg(long = "automation-write-root")]
        automation_write_root: Option<PathBuf>,
    },
}

#[derive(Debug, Subcommand)]
enum ContactActions {
    List {
        #[arg(long)]
        query: Option<String>,
    },
    Get {
        id: Uuid,
    },
    Create {
        #[arg(long)]
        first_name: String,
        #[arg(long, default_value = "")]
        last_name: String,
        #[arg(long)]
        email: Option<String>,
        #[arg(long)]
        phone: Option<String>,
        #[arg(long)]
        company: Option<String>,
    },
    Delete {
        id: Uuid,
    },
    ParseSignature {
        text: String,
    },
}

#[derive(Debug, Subcommand)]
enum GroupActions {
    List,
    Create { name: String },
    Delete { id: Uuid },
}

#[derive(Debug, Subcommand)]
enum DedupeActions {
    Scan,
    MergeExact,
}

#[derive(Debug, Subcommand)]
enum HygieneActions {
    Scan,
}

#[derive(Debug, Subcommand)]
enum SyncActions {
    Preview,
    Run {
        #[arg(long)]
        provider: Option<String>,
        #[arg(long, default_value_t = false)]
        force: bool,
    },
}

#[derive(Debug, Subcommand)]
enum BackupActions {
    List {
        #[arg(long, value_enum)]
        provider: Option<CliBackupProvider>,
    },
    Create {
        #[arg(long, value_enum, default_value_t = CliBackupProvider::Unified)]
        provider: CliBackupProvider,
    },
}

#[derive(Debug, Subcommand)]
enum TrashActions {
    List,
    Restore { contact_id: Uuid },
    Purge { contact_id: Option<Uuid> },
}

fn default_data_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("ContactsCraft")
}

fn open_engine(
    db: Option<PathBuf>,
    backup_dir: Option<PathBuf>,
    roots: Option<AutomationRoots>,
) -> Result<Engine, Box<dyn std::error::Error>> {
    let base = default_data_dir();
    let db_path = db.unwrap_or_else(|| base.join("hub.db"));
    let backups = backup_dir.unwrap_or_else(|| base.join("backups"));
    let creds_path = db_path.parent().map_or_else(
        || base.join("credentials.json"),
        |p| p.join("credentials.json"),
    );
    let creds = Box::new(FileCredentialStore::new(creds_path));
    Ok(Engine::open(&db_path, backups, roots, creds)?)
}

fn to_command(sub: Subcommands) -> Result<Option<Command>, Box<dyn std::error::Error>> {
    let cmd = match sub {
        Subcommands::Health => Command::Health,
        Subcommands::Contacts { action } => match action {
            ContactActions::List { query } => Command::ListContacts {
                query,
                group_id: None,
                profile: None,
            },
            ContactActions::Get { id } => Command::GetContact { id },
            ContactActions::Create {
                first_name,
                last_name,
                email,
                phone,
                company,
            } => {
                let mut contact = CanonicalContact {
                    id: Uuid::new_v4(),
                    first_name,
                    last_name,
                    company,
                    ..CanonicalContact::default()
                };
                if let Some(e) = email {
                    contact.emails.push(EmailEntry {
                        label: "Work".to_owned(),
                        email: e,
                    });
                }
                if let Some(p) = phone {
                    contact.phones.push(PhoneEntry {
                        label: "Mobile".to_owned(),
                        number: p,
                        country_code: None,
                    });
                }
                Command::CreateContact {
                    contact: Box::new(contact),
                }
            }
            ContactActions::Delete { id } => Command::DeleteContact { id },
            ContactActions::ParseSignature { text } => Command::ParseSignature { text },
        },
        Subcommands::Groups { action } => match action {
            GroupActions::List => Command::ListGroups,
            GroupActions::Create { name } => Command::CreateGroup {
                name,
                provider: contactscraft_core::GroupProviderKind::All,
                member_ids: Vec::new(),
            },
            GroupActions::Delete { id } => Command::DeleteGroup { id },
        },
        Subcommands::Dedupe { action } => match action {
            DedupeActions::Scan => Command::ScanDuplicates,
            DedupeActions::MergeExact => Command::MergeAllExact,
        },
        Subcommands::Hygiene { action } => match action {
            HygieneActions::Scan => Command::ScanHygiene,
        },
        Subcommands::Sync { action } => match action {
            SyncActions::Preview => Command::SyncPreview,
            SyncActions::Run { provider, force } => Command::SyncRun {
                provider_filter: provider,
                force,
            },
        },
        Subcommands::Backups { action } => match action {
            BackupActions::List { provider } => Command::ListBackups {
                provider: provider.map(Into::into),
            },
            BackupActions::Create { provider } => Command::CreateBackup {
                provider: provider.into(),
                reason: BackupReason::Manual,
            },
        },
        Subcommands::Trash { action } => match action {
            TrashActions::List => Command::ListTrash,
            TrashActions::Restore { contact_id } => Command::RestoreTrash { contact_id },
            TrashActions::Purge { contact_id } => Command::PurgeTrash { contact_id },
        },
        Subcommands::Import { path } => Command::ImportFile { path },
        Subcommands::Export { path, format } => Command::ExportFile {
            path,
            format: match format {
                CliExportFormat::Vcf => ExportFormat::Vcf,
                CliExportFormat::Csv => ExportFormat::Csv,
            },
        },
        Subcommands::Activity { limit } => Command::ListActivity { limit: Some(limit) },
        Subcommands::Mcp { .. } => return Ok(None),
    };
    Ok(Some(cmd))
}

#[tokio::main]
async fn main() -> ExitCode {
    match run().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("error: {err}");
            ExitCode::FAILURE
        }
    }
}

async fn run() -> Result<(), Box<dyn std::error::Error>> {
    let cli = Cli::parse();
    if let Subcommands::Mcp {
        automation_read_root,
        automation_write_root,
    } = cli.command
    {
        let (Some(read_root), Some(write_root)) = (automation_read_root, automation_write_root)
        else {
            return Err(
                "refusing to start mcp: both --automation-read-root and --automation-write-root are required"
                    .into(),
            );
        };
        let roots = AutomationRoots::new(&read_root, &write_root)?;
        let engine = open_engine(cli.db, cli.backup_dir, Some(roots))?;
        return mcp::serve_stdio(engine).await;
    }

    let mut engine = open_engine(cli.db, cli.backup_dir, None)?;
    if let Some(cmd) = to_command(cli.command)? {
        let output = engine.dispatch_async(cmd).await?;
        println!("{}", serde_json::to_string_pretty(&output)?);
    }
    Ok(())
}
