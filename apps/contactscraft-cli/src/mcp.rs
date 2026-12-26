//! Pure-Rust newline-delimited JSON-RPC 2.0 MCP stdio server.
//!
//! Every tool dispatches identically through `contactscraft_engine::Engine` under the
//! caller-supplied `AutomationRoots` sandbox (ArtCraft Rule 18).

use std::path::PathBuf;

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use contactscraft_core::{
    BackupProvider, BackupReason, CanonicalContact, ContactProfile, EmailEntry, GroupProviderKind,
    HygieneIssueType, MergeFieldOverrides, PhoneEntry, SmartFilter,
};
use contactscraft_engine::{Command, Engine, ExportFormat};
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use uuid::Uuid;

const MAX_MCP_LINE_BYTES: u64 = 2 * 1024 * 1024;

fn tool_definitions() -> Value {
    json!([
        { "name": "health", "description": "Return workspace health and safety constants.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "list_contacts", "description": "List contacts with optional search query.", "inputSchema": { "type": "object", "properties": { "query": { "type": "string" } } } },
        { "name": "get_contact", "description": "Get a contact by UUID.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "create_contact", "description": "Create a new canonical contact.", "inputSchema": { "type": "object", "required": ["first_name"], "properties": { "first_name": { "type": "string" }, "last_name": { "type": "string" }, "email": { "type": "string" }, "phone": { "type": "string" }, "company": { "type": "string" } } } },
        { "name": "update_contact", "description": "Replace an existing canonical contact JSON payload.", "inputSchema": { "type": "object", "required": ["contact"], "properties": { "contact": { "type": "object" } } } },
        { "name": "bulk_update_contacts", "description": "Bulk update fields on multiple contact UUIDs.", "inputSchema": { "type": "object", "required": ["contact_ids"], "properties": { "contact_ids": { "type": "array", "items": { "type": "string" } }, "company": { "type": "string" }, "title": { "type": "string" }, "profile": { "type": "string" }, "pinned": { "type": "boolean" }, "clear_notes": { "type": "boolean" } } } },
        { "name": "delete_contact", "description": "Move a contact into 90-day Trash.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "bulk_delete_contacts", "description": "Move multiple contacts into 90-day Trash (enforces mass-deletion guard unless force=true).", "inputSchema": { "type": "object", "required": ["contact_ids"], "properties": { "contact_ids": { "type": "array", "items": { "type": "string" } }, "force": { "type": "boolean" } } } },
        { "name": "set_contact_avatar", "description": "Set or clear a contact photo (base64-encoded image bytes, or null to remove).", "inputSchema": { "type": "object", "required": ["contact_id"], "properties": { "contact_id": { "type": "string" }, "base64_bytes": { "type": ["string", "null"] } } } },
        { "name": "parse_signature", "description": "Extract contact fields from raw signature text.", "inputSchema": { "type": "object", "required": ["text"], "properties": { "text": { "type": "string" } } } },
        { "name": "list_groups", "description": "List unified contact groups.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "create_group", "description": "Create a contact group.", "inputSchema": { "type": "object", "required": ["name"], "properties": { "name": { "type": "string" }, "member_ids": { "type": "array", "items": { "type": "string" } } } } },
        { "name": "update_group", "description": "Rename or update members on a contact group.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" }, "name": { "type": "string" }, "member_ids": { "type": "array", "items": { "type": "string" } } } } },
        { "name": "delete_group", "description": "Delete a contact group.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "list_smart_filters", "description": "List saved Smart Filters.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "save_smart_filter", "description": "Create or update a Smart Filter.", "inputSchema": { "type": "object", "required": ["filter"], "properties": { "filter": { "type": "object" } } } },
        { "name": "delete_smart_filter", "description": "Delete a Smart Filter by ID.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "evaluate_smart_filter", "description": "Return matching contact UUIDs for a Smart Filter.", "inputSchema": { "type": "object", "required": ["id"], "properties": { "id": { "type": "string" } } } },
        { "name": "scan_duplicates", "description": "Run Union-Find duplicate clustering.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "merge_contacts", "description": "Merge two or more duplicate contacts.", "inputSchema": { "type": "object", "required": ["contact_ids"], "properties": { "contact_ids": { "type": "array", "items": { "type": "string" } }, "primary_id": { "type": "string" }, "overrides": { "type": "object" } } } },
        { "name": "merge_all_exact", "description": "Batch-merge all exact-match duplicate clusters.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "ignore_duplicate_pair", "description": "Ignore a pair of contact UUIDs in future duplicate scans.", "inputSchema": { "type": "object", "required": ["a", "b"], "properties": { "a": { "type": "string" }, "b": { "type": "string" } } } },
        { "name": "scan_hygiene", "description": "Scan for duplicate fields, unformatted phones, and empty stubs.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "apply_hygiene_fix", "description": "Apply one hygiene fix to a contact.", "inputSchema": { "type": "object", "required": ["contact_id", "issue_type"], "properties": { "contact_id": { "type": "string" }, "issue_type": { "type": "string" } } } },
        { "name": "list_accounts", "description": "List configured sync accounts.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "sync_preview", "description": "Compute read-only outbound Sync Dry-Run Preview.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "sync_run", "description": "Run an async sync cycle across enabled accounts.", "inputSchema": { "type": "object", "properties": { "provider": { "type": "string" }, "force": { "type": "boolean" } } } },
        { "name": "list_trash", "description": "List recoverable contacts in 90-day Trash.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "restore_trash", "description": "Restore a contact from 90-day Trash.", "inputSchema": { "type": "object", "required": ["contact_id"], "properties": { "contact_id": { "type": "string" } } } },
        { "name": "purge_trash", "description": "Permanently purge one contact (or all Trash when omitted).", "inputSchema": { "type": "object", "properties": { "contact_id": { "type": "string" } } } },
        { "name": "list_backups", "description": "List saved .vcf backup snapshots.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "create_backup", "description": "Create a manual unified .vcf backup snapshot.", "inputSchema": { "type": "object", "properties": {} } },
        { "name": "restore_backup", "description": "Restore contacts from a named .vcf snapshot.", "inputSchema": { "type": "object", "required": ["provider", "filename"], "properties": { "provider": { "type": "string" }, "filename": { "type": "string" }, "push_to_cloud": { "type": "boolean" } } } },
        { "name": "import_file", "description": "Import a .vcf or .csv file inside --automation-read-root.", "inputSchema": { "type": "object", "required": ["path"], "properties": { "path": { "type": "string" } } } },
        { "name": "export_file", "description": "Export contacts to .vcf or .csv inside --automation-write-root.", "inputSchema": { "type": "object", "required": ["path", "format"], "properties": { "path": { "type": "string" }, "format": { "type": "string", "enum": ["vcf", "csv"] } } } },
        { "name": "list_activity", "description": "List redacted audit/activity events.", "inputSchema": { "type": "object", "properties": { "limit": { "type": "integer" } } } }
    ])
}

fn req_str<'a>(args: &'a Value, key: &str) -> Result<&'a str, String> {
    args.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| format!("missing required string argument '{key}'"))
}

fn req_uuid(args: &Value, key: &str) -> Result<Uuid, String> {
    let raw = req_str(args, key)?;
    Uuid::parse_str(raw).map_err(|e| format!("invalid UUID for '{key}': {e}"))
}

fn parse_uuid_vec(args: &Value, key: &str) -> Result<Vec<Uuid>, String> {
    let Some(arr) = args.get(key).and_then(Value::as_array) else {
        return Ok(Vec::new());
    };
    let mut out = Vec::with_capacity(arr.len());
    for item in arr {
        let s = item
            .as_str()
            .ok_or_else(|| format!("'{key}' items must be UUID strings"))?;
        out.push(Uuid::parse_str(s).map_err(|e| format!("invalid UUID in '{key}': {e}"))?);
    }
    Ok(out)
}

fn map_contact_tool(name: &str, args: &Value) -> Result<Option<Command>, String> {
    let cmd = match name {
        "list_contacts" => Command::ListContacts {
            query: args.get("query").and_then(Value::as_str).map(str::to_owned),
            group_id: None,
            profile: None,
        },
        "get_contact" => Command::GetContact {
            id: req_uuid(args, "id")?,
        },
        "create_contact" => {
            let mut contact = CanonicalContact {
                id: Uuid::new_v4(),
                first_name: req_str(args, "first_name")?.trim().to_owned(),
                last_name: args
                    .get("last_name")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_owned(),
                company: args
                    .get("company")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned),
                ..CanonicalContact::default()
            };
            if let Some(email) = args
                .get("email")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                contact.emails.push(EmailEntry {
                    label: "Work".to_owned(),
                    email: email.to_owned(),
                });
            }
            if let Some(phone) = args
                .get("phone")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                contact.phones.push(PhoneEntry {
                    label: "Mobile".to_owned(),
                    number: phone.to_owned(),
                    country_code: None,
                });
            }
            Command::CreateContact {
                contact: Box::new(contact),
            }
        }
        "update_contact" => {
            let val = args
                .get("contact")
                .cloned()
                .ok_or_else(|| "missing required object argument 'contact'".to_owned())?;
            let contact: CanonicalContact =
                serde_json::from_value(val).map_err(|e| format!("invalid contact: {e}"))?;
            Command::UpdateContact {
                contact: Box::new(contact),
            }
        }
        "bulk_update_contacts" => {
            let profile = match args.get("profile").and_then(Value::as_str) {
                Some(raw) => Some(
                    serde_json::from_value::<ContactProfile>(Value::String(raw.to_owned()))
                        .map_err(|e| format!("invalid profile: {e}"))?,
                ),
                None => None,
            };
            Command::BulkUpdateContacts {
                contact_ids: parse_uuid_vec(args, "contact_ids")?,
                company: args
                    .get("company")
                    .and_then(Value::as_str)
                    .map(str::to_owned),
                title: args.get("title").and_then(Value::as_str).map(str::to_owned),
                profile,
                pinned: args.get("pinned").and_then(Value::as_bool),
                add_group_ids: parse_uuid_vec(args, "add_group_ids")?,
                remove_group_ids: parse_uuid_vec(args, "remove_group_ids")?,
                clear_notes: args
                    .get("clear_notes")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            }
        }
        "delete_contact" => Command::DeleteContact {
            id: req_uuid(args, "id")?,
        },
        "bulk_delete_contacts" => Command::BulkDeleteContacts {
            contact_ids: parse_uuid_vec(args, "contact_ids")?,
            force: args.get("force").and_then(Value::as_bool).unwrap_or(false),
        },
        "set_contact_avatar" => {
            let contact_id = req_uuid(args, "contact_id")?;
            let bytes = match args.get("base64_bytes") {
                None | Some(Value::Null) => None,
                Some(Value::String(s)) if s.trim().is_empty() => None,
                Some(Value::String(s)) => Some(
                    BASE64_STANDARD
                        .decode(s.trim())
                        .map_err(|e| format!("invalid base64_bytes: {e}"))?,
                ),
                Some(_) => {
                    return Err("'base64_bytes' must be a base64 string or null".to_owned());
                }
            };
            Command::SetContactAvatar { contact_id, bytes }
        }
        "parse_signature" => Command::ParseSignature {
            text: req_str(args, "text")?.to_owned(),
        },
        _ => return Ok(None),
    };
    Ok(Some(cmd))
}

fn map_group_filter_tool(name: &str, args: &Value) -> Result<Option<Command>, String> {
    let cmd = match name {
        "list_groups" => Command::ListGroups,
        "create_group" => Command::CreateGroup {
            name: req_str(args, "name")?.to_owned(),
            provider: GroupProviderKind::All,
            member_ids: parse_uuid_vec(args, "member_ids")?,
        },
        "update_group" => Command::UpdateGroup {
            id: req_uuid(args, "id")?,
            name: args.get("name").and_then(Value::as_str).map(str::to_owned),
            member_ids: if args.get("member_ids").is_some() {
                Some(parse_uuid_vec(args, "member_ids")?)
            } else {
                None
            },
        },
        "delete_group" => Command::DeleteGroup {
            id: req_uuid(args, "id")?,
        },
        "list_smart_filters" => Command::ListSmartFilters,
        "save_smart_filter" => {
            let val = args
                .get("filter")
                .cloned()
                .ok_or_else(|| "missing required object argument 'filter'".to_owned())?;
            let filter: SmartFilter =
                serde_json::from_value(val).map_err(|e| format!("invalid smart filter: {e}"))?;
            Command::SaveSmartFilter { filter }
        }
        "delete_smart_filter" => Command::DeleteSmartFilter {
            id: req_str(args, "id")?.to_owned(),
        },
        "evaluate_smart_filter" => Command::EvaluateSmartFilter {
            id: req_str(args, "id")?.to_owned(),
        },
        _ => return Ok(None),
    };
    Ok(Some(cmd))
}

fn map_dedupe_sync_tool(name: &str, args: &Value) -> Result<Option<Command>, String> {
    let cmd = match name {
        "scan_duplicates" => Command::ScanDuplicates,
        "merge_contacts" => {
            let primary_id = match args.get("primary_id").and_then(Value::as_str) {
                Some(raw) if !raw.is_empty() => {
                    Some(Uuid::parse_str(raw).map_err(|e| format!("invalid primary_id: {e}"))?)
                }
                _ => None,
            };
            let overrides = match args.get("overrides") {
                Some(val) if !val.is_null() => Some(
                    serde_json::from_value::<MergeFieldOverrides>(val.clone())
                        .map_err(|e| format!("invalid overrides: {e}"))?,
                ),
                _ => None,
            };
            Command::MergeContacts {
                contact_ids: parse_uuid_vec(args, "contact_ids")?,
                primary_id,
                overrides,
            }
        }
        "merge_all_exact" => Command::MergeAllExact,
        "ignore_duplicate_pair" => Command::IgnoreDuplicatePair {
            a: req_uuid(args, "a")?,
            b: req_uuid(args, "b")?,
        },
        "scan_hygiene" => Command::ScanHygiene,
        "apply_hygiene_fix" => {
            let issue_raw = req_str(args, "issue_type")?;
            let issue_type: HygieneIssueType =
                serde_json::from_value(Value::String(issue_raw.to_owned()))
                    .map_err(|e| format!("invalid issue_type: {e}"))?;
            Command::ApplyHygieneFix {
                contact_id: req_uuid(args, "contact_id")?,
                issue_type,
            }
        }
        "list_accounts" => Command::ListAccounts,
        "sync_preview" => Command::SyncPreview,
        "sync_run" => Command::SyncRun {
            provider_filter: args
                .get("provider")
                .and_then(Value::as_str)
                .map(str::to_owned),
            force: args.get("force").and_then(Value::as_bool).unwrap_or(false),
        },
        _ => return Ok(None),
    };
    Ok(Some(cmd))
}

fn map_tool_to_command(name: &str, args: &Value) -> Result<Command, String> {
    if name == "health" {
        return Ok(Command::Health);
    }
    if let Some(cmd) = map_contact_tool(name, args)? {
        return Ok(cmd);
    }
    if let Some(cmd) = map_group_filter_tool(name, args)? {
        return Ok(cmd);
    }
    if let Some(cmd) = map_dedupe_sync_tool(name, args)? {
        return Ok(cmd);
    }
    match name {
        "list_trash" => Ok(Command::ListTrash),
        "restore_trash" => Ok(Command::RestoreTrash {
            contact_id: req_uuid(args, "contact_id")?,
        }),
        "purge_trash" => {
            let contact_id = match args.get("contact_id").and_then(Value::as_str) {
                Some(raw) if !raw.is_empty() => {
                    Some(Uuid::parse_str(raw).map_err(|e| format!("invalid contact_id: {e}"))?)
                }
                _ => None,
            };
            Ok(Command::PurgeTrash { contact_id })
        }
        "list_backups" => Ok(Command::ListBackups { provider: None }),
        "create_backup" => Ok(Command::CreateBackup {
            provider: BackupProvider::Unified,
            reason: BackupReason::Manual,
        }),
        "restore_backup" => {
            let prov_raw = req_str(args, "provider")?;
            let provider = BackupProvider::from_dir_name(prov_raw)
                .ok_or_else(|| format!("invalid backup provider '{prov_raw}'"))?;
            Ok(Command::RestoreBackup {
                provider,
                filename: req_str(args, "filename")?.to_owned(),
                push_to_cloud: args
                    .get("push_to_cloud")
                    .and_then(Value::as_bool)
                    .unwrap_or(false),
            })
        }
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
                .map(|n| usize::try_from(n).unwrap_or(usize::MAX)),
        }),
        other => Err(format!("unknown tool '{other}'")),
    }
}

fn invalid_request(id: Value, msg: &str) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": id,
        "error": { "code": -32600, "message": format!("Invalid Request: {msg}") }
    })
}

async fn handle_request(engine: &mut Engine, req: &Value) -> Option<Value> {
    let Some(obj) = req.as_object() else {
        return Some(invalid_request(Value::Null, "request must be an object"));
    };
    let id = obj.get("id").cloned();
    let method = match obj.get("method").and_then(Value::as_str) {
        Some(m) => m,
        None => {
            return id.map(|resp_id| invalid_request(resp_id, "missing or non-string method"));
        }
    };

    // Notifications carry no `id` and expect no reply.
    let resp_id = id?;
    if method == "notifications/initialized" {
        return None;
    }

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
            let params = obj.get("params").unwrap_or(&Value::Null);
            let tool_name = params.get("name").and_then(Value::as_str).unwrap_or("");
            let args = params.get("arguments").unwrap_or(&Value::Null);
            let tool_result = match map_tool_to_command(tool_name, args) {
                Ok(cmd) => match engine.dispatch_async(cmd).await {
                    Ok(out) => {
                        let text = serde_json::to_string(&out).unwrap_or_else(|_| "{}".to_owned());
                        json!({
                            "content": [{ "type": "text", "text": text }],
                            "isError": false
                        })
                    }
                    Err(err) => json!({
                        "content": [{ "type": "text", "text": err.to_string() }],
                        "isError": true
                    }),
                },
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

async fn read_bounded_line(
    reader: &mut BufReader<tokio::io::Stdin>,
) -> Result<Option<Vec<u8>>, std::io::Error> {
    let mut buf = Vec::new();
    let read = reader
        .take(MAX_MCP_LINE_BYTES + 1)
        .read_until(b'\n', &mut buf)
        .await?;
    if read == 0 {
        return Ok(None);
    }
    if (buf.len() as u64) > MAX_MCP_LINE_BYTES {
        // Drain rest of oversized line so framing stays aligned.
        let mut discard = Vec::new();
        while !buf.ends_with(b"\n") {
            buf.clear();
            let n = reader.take(8192).read_until(b'\n', &mut discard).await?;
            if n == 0 || discard.ends_with(b"\n") {
                break;
            }
            discard.clear();
        }
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "MCP request line exceeds 2 MiB limit",
        ));
    }
    Ok(Some(buf))
}

async fn write_json_line(
    stdout: &mut tokio::io::Stdout,
    value: &Value,
) -> Result<(), Box<dyn std::error::Error>> {
    let mut buf = serde_json::to_vec(value)?;
    buf.push(b'\n');
    stdout.write_all(&buf).await?;
    stdout.flush().await?;
    Ok(())
}

/// Serve newline-delimited JSON-RPC 2.0 MCP requests over stdin/stdout until EOF.
pub async fn serve_stdio(mut engine: Engine) -> Result<(), Box<dyn std::error::Error>> {
    let mut reader = BufReader::new(tokio::io::stdin());
    let mut stdout = tokio::io::stdout();

    loop {
        let bytes = match read_bounded_line(&mut reader).await {
            Ok(Some(b)) => b,
            Ok(None) => break,
            Err(err) => {
                let err_resp = invalid_request(Value::Null, &err.to_string());
                write_json_line(&mut stdout, &err_resp).await?;
                continue;
            }
        };
        let line = String::from_utf8_lossy(&bytes);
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
                write_json_line(&mut stdout, &err_resp).await?;
                continue;
            }
        };
        if let Some(resp) = handle_request(&mut engine, &req).await {
            write_json_line(&mut stdout, &resp).await?;
        }
    }
    Ok(())
}
