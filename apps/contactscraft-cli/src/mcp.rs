//! Pure-Rust newline-delimited JSON-RPC 2.0 MCP stdio server.
//!
//! Every tool dispatches identically through `contactscraft_engine::Engine` under the
//! caller-supplied `AutomationRoots` sandbox (ArtCraft Rule 18).

use std::path::PathBuf;

use contactscraft_core::{BackupProvider, BackupReason, CanonicalContact, EmailEntry, PhoneEntry};
use contactscraft_engine::{Command, Engine, ExportFormat};
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use uuid::Uuid;

fn tool_definitions() -> Value {
    json!([
        { "name": "health", "description": "Return workspace health and safety constants.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "list_contacts", "description": "List contacts with optional search query.", "inputSchema": { "type": "object", "properties": { "query": { "type": "string" } } } },
        { "name": "get_contact", "description": "Get a contact by UUID.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "create_contact", "description": "Create a new canonical contact.", "inputSchema": { "type": "object", "required": ["first_name"], "properties": { "first_name": { "type": "string" }, "last_name": { "type": "string" }, "email": { "type": "string" }, "phone": { "type": "string" }, "company": { "type": "string" } } } },
        { "name": "delete_contact", "description": "Move a contact into 90-day Trash.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "parse_signature", "description": "Extract contact fields from raw signature text.", "inputSchema": { "type": "object", "required": ["text"], "properties": { "text": { "type": "string" } } } },
        { "name": "list_groups", "description": "List unified contact groups.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "scan_duplicates", "description": "Run Union-Find duplicate clustering.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "merge_all_exact", "description": "Batch-merge all exact-match duplicate clusters.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "scan_hygiene", "description": "Scan for duplicate fields, unformatted phones, and empty stubs.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "sync_preview", "description": "Compute read-only outbound Sync Dry-Run Preview.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "list_trash", "description": "List recoverable contacts in 90-day Trash.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "restore_trash", "description": "Restore a contact from 90-day Trash.", "inputSchema": { "type": "object", "required": ["contact_id"], "properties": { "contact_id": { "type": "string" } } } },
        { "name": "list_backups", "description": "List saved .vcf backup snapshots.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "create_backup", "description": "Create a manual unified .vcf backup snapshot.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "import_file", "description": "Import a .vcf or .csv file inside --automation-read-root.", "inputSchema": { "type": "object", "required": ["path"], "properties": { "path": { "type": "string" } } } },
        { "name": "export_file", "description": "Export contacts to .vcf or .csv inside --automation-write-root.", "inputSchema": { "type": "object", "required": ["path", "format"], "properties": { "path": { "type": "string" }, "format": { "type": "string", "enum": ["vcf", "csv"] } } } },
        { "name": "list_activity", "description": "List redacted audit/activity events.", "inputSchema": { "type": "object", "properties": { "limit": { "type": "integer" } } } }
    ])
}

fn req_str<'a>(args: &'a Value, key: &str) -> Result<&'a str, String> {
    args.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("missing required string argument '{key}'"))
}

fn req_uuid(args: &Value, key: &str) -> Result<Uuid, String> {
    let raw = req_str(args, key)?;
    Uuid::parse_str(raw).map_err(|e| format!("invalid UUID for '{key}': {e}"))
}

fn map_tool_to_command(name: &str, args: &Value) -> Result<Command, String> {
    match name {
        "health" => Ok(Command::Health),
        "list_contacts" => Ok(Command::ListContacts {
            query: args.get("query").and_then(Value::as_str).map(str::to_owned),
            group_id: None,
            profile: None,
        }),
        "get_contact" => Ok(Command::GetContact {
            id: req_uuid(args, "id")?,
        }),
        "create_contact" => {
            let mut contact = CanonicalContact {
                id: Uuid::new_v4(),
                first_name: req_str(args, "first_name")?.to_owned(),
                last_name: args
                    .get("last_name")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_owned(),
                company: args
                    .get("company")
                    .and_then(Value::as_str)
                    .map(str::to_owned),
                ..CanonicalContact::default()
            };
            if let Some(email) = args.get("email").and_then(Value::as_str) {
                contact.emails.push(EmailEntry {
                    label: "Work".to_owned(),
                    email: email.to_owned(),
                });
            }
            if let Some(phone) = args.get("phone").and_then(Value::as_str) {
                contact.phones.push(PhoneEntry {
                    label: "Mobile".to_owned(),
                    number: phone.to_owned(),
                    country_code: None,
                });
            }
            Ok(Command::CreateContact {
                contact: Box::new(contact),
            })
        }
        "delete_contact" => Ok(Command::DeleteContact {
            id: req_uuid(args, "id")?,
        }),
        "parse_signature" => Ok(Command::ParseSignature {
            text: req_str(args, "text")?.to_owned(),
        }),
        "list_groups" => Ok(Command::ListGroups),
        "scan_duplicates" => Ok(Command::ScanDuplicates),
        "merge_all_exact" => Ok(Command::MergeAllExact),
        "scan_hygiene" => Ok(Command::ScanHygiene),
        "sync_preview" => Ok(Command::SyncPreview),
        "list_trash" => Ok(Command::ListTrash),
        "restore_trash" => Ok(Command::RestoreTrash {
            contact_id: req_uuid(args, "contact_id")?,
        }),
        "list_backups" => Ok(Command::ListBackups { provider: None }),
        "create_backup" => Ok(Command::CreateBackup {
            provider: BackupProvider::Unified,
            reason: BackupReason::Manual,
        }),
        "import_file" => Ok(Command::ImportFile {
            path: PathBuf::from(req_str(args, "path")?),
        }),
        "export_file" => {
            let format = match req_str(args, "format")?.to_ascii_lowercase().as_str() {
                "vcf" => ExportFormat::Vcf,
                "csv" => ExportFormat::Csv,
                other => return Err(format!("unsupported export format '{other}'")),
            };
            Ok(Command::ExportFile {
                path: PathBuf::from(req_str(args, "path")?),
                format,
            })
        }
        "list_activity" => Ok(Command::ListActivity {
            limit: args
                .get("limit")
                .and_then(Value::as_u64)
                .map(|n| n as usize),
        }),
        other => Err(format!("unknown tool '{other}'")),
    }
}

fn handle_request(engine: &mut Engine, req: &Value) -> Option<Value> {
    let method = req.get("method").and_then(Value::as_str).unwrap_or("");
    let id = req.get("id").cloned();

    // Notifications carry no `id` and expect no reply.
    if id.is_none() || method == "notifications/initialized" {
        return None;
    }
    let resp_id = id.unwrap_or(Value::Null);

    let response = match method {
        "initialize" => json!({
            "jsonrpc": "2.0",
            "id": resp_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": { "tools": {} },
                "serverInfo": {
                    "name": "contactscraft-cli",
                    "version": env!("CARGO_PKG_VERSION"),
                }
            }
        }),
        "ping" => json!({ "jsonrpc": "2.0", "id": resp_id, "result": {} }),
        "tools/list" => json!({
            "jsonrpc": "2.0",
            "id": resp_id,
            "result": { "tools": tool_definitions() }
        }),
        "tools/call" => {
            let params = req.get("params").unwrap_or(&Value::Null);
            let tool_name = params.get("name").and_then(Value::as_str).unwrap_or("");
            let args = params.get("arguments").unwrap_or(&Value::Null);
            let tool_result = match map_tool_to_command(tool_name, args)
                .and_then(|cmd| engine.dispatch(cmd).map_err(|e| e.to_string()))
            {
                Ok(out) => {
                    let text = serde_json::to_string(&out).unwrap_or_else(|_| "{}".to_owned());
                    json!({
                        "content": [{ "type": "text", "text": text }],
                        "isError": false
                    })
                }
                Err(err_msg) => json!({
                    "content": [{ "type": "text", "text": err_msg }],
                    "isError": true
                }),
            };
            json!({
                "jsonrpc": "2.0",
                "id": resp_id,
                "result": tool_result
            })
        }
        other => json!({
            "jsonrpc": "2.0",
            "id": resp_id,
            "error": { "code": -32601, "message": format!("method not found: {other}") }
        }),
    };
    Some(response)
}

/// Serve newline-delimited JSON-RPC 2.0 MCP requests over stdin/stdout until EOF.
pub async fn serve_stdio(mut engine: Engine) -> Result<(), Box<dyn std::error::Error>> {
    let stdin = BufReader::new(tokio::io::stdin());
    let mut lines = stdin.lines();
    let mut stdout = tokio::io::stdout();

    while let Some(line) = lines.next_line().await? {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let req: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(err) => {
                let err_resp = json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": { "code": -32700, "message": format!("parse error: {err}") }
                });
                let mut buf = serde_json::to_vec(&err_resp)?;
                buf.push(b'\n');
                stdout.write_all(&buf).await?;
                stdout.flush().await?;
                continue;
            }
        };
        if let Some(resp) = handle_request(&mut engine, &req) {
            let mut buf = serde_json::to_vec(&resp)?;
            buf.push(b'\n');
            stdout.write_all(&buf).await?;
            stdout.flush().await?;
        }
    }
    Ok(())
}
