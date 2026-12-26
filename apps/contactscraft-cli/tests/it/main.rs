use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};

fn make_temp_dir(label: &str) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let dir = std::env::temp_dir().join(format!(
        "contactscraft_cli_it_{label}_{}_{nanos}",
        std::process::id()
    ));
    fs::create_dir_all(&dir)?;
    Ok(dir)
}

fn fixture_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/fixtures")
        .join(name)
}

#[test]
fn cli_health_import_list_and_export() -> Result<(), Box<dyn std::error::Error>> {
    let bin = env!("CARGO_BIN_EXE_contactscraft-cli");
    let dir = make_temp_dir("cli")?;
    let db = dir.join("hub.db");
    let backups = dir.join("backups");

    let health = Command::new(bin)
        .args(["--db"])
        .arg(&db)
        .args(["--backup-dir"])
        .arg(&backups)
        .arg("health")
        .output()?;
    assert!(health.status.success());
    let json_health: Value = serde_json::from_slice(&health.stdout)?;
    assert_eq!(
        json_health.get("type").and_then(Value::as_str),
        Some("health")
    );

    let imp = Command::new(bin)
        .args(["--db"])
        .arg(&db)
        .args(["--backup-dir"])
        .arg(&backups)
        .arg("import")
        .arg(fixture_path("sample_linkedin_connections.csv"))
        .output()?;
    assert!(imp.status.success());
    let json_imp: Value = serde_json::from_slice(&imp.stdout)?;
    assert_eq!(json_imp.get("imported").and_then(Value::as_u64), Some(3));

    let out_csv = dir.join("exported.csv");
    let exp = Command::new(bin)
        .args(["--db"])
        .arg(&db)
        .args(["--backup-dir"])
        .arg(&backups)
        .arg("export")
        .arg(&out_csv)
        .args(["--format", "csv"])
        .output()?;
    assert!(exp.status.success());
    assert!(out_csv.is_file());

    fs::remove_dir_all(&dir)?;
    Ok(())
}

#[test]
fn mcp_refuses_to_start_without_both_roots() -> Result<(), Box<dyn std::error::Error>> {
    let bin = env!("CARGO_BIN_EXE_contactscraft-cli");
    let read_dir = make_temp_dir("read_only")?;

    let no_args = Command::new(bin).arg("mcp").output()?;
    assert!(!no_args.status.success());

    let missing_write = Command::new(bin)
        .args(["mcp", "--automation-read-root"])
        .arg(&read_dir)
        .output()?;
    assert!(!missing_write.status.success());

    fs::remove_dir_all(&read_dir)?;
    Ok(())
}

#[test]
fn mcp_stdio_initialize_tools_and_sandbox_enforcement() -> Result<(), Box<dyn std::error::Error>> {
    let bin = env!("CARGO_BIN_EXE_contactscraft-cli");
    let base = make_temp_dir("mcp_stdio")?;
    let read_dir = base.join("read");
    let write_dir = base.join("write");
    fs::create_dir_all(&read_dir)?;
    fs::create_dir_all(&write_dir)?;
    let sample_csv = read_dir.join("linkedin.csv");
    fs::copy(fixture_path("sample_linkedin_connections.csv"), &sample_csv)?;
    let outside_secret = base.join("outside.csv");
    fs::write(&outside_secret, "First Name,Last Name\nNo,Read\n")?;

    let mut child = Command::new(bin)
        .args(["--db"])
        .arg(base.join("hub.db"))
        .args(["--backup-dir"])
        .arg(base.join("backups"))
        .args(["mcp", "--automation-read-root"])
        .arg(&read_dir)
        .args(["--automation-write-root"])
        .arg(&write_dir)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;

    let mut stdin = child.stdin.take().ok_or("failed capturing mcp stdin")?;
    let stdout = child.stdout.take().ok_or("failed capturing mcp stdout")?;
    let mut reader = BufReader::new(stdout);

    let send = |stdin: &mut std::process::ChildStdin,
                reader: &mut BufReader<std::process::ChildStdout>,
                msg: Value|
     -> Result<Value, Box<dyn std::error::Error>> {
        let mut line = serde_json::to_vec(&msg)?;
        line.push(b'\n');
        stdin.write_all(&line)?;
        stdin.flush()?;
        let mut resp = String::new();
        reader.read_line(&mut resp)?;
        Ok(serde_json::from_str(&resp)?)
    };

    let init = send(
        &mut stdin,
        &mut reader,
        json!({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
    )?;
    assert_eq!(
        init.pointer("/result/serverInfo/name")
            .and_then(Value::as_str),
        Some("contactscraft-cli")
    );

    let tools = send(
        &mut stdin,
        &mut reader,
        json!({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    )?;
    assert!(
        tools
            .pointer("/result/tools")
            .and_then(Value::as_array)
            .is_some_and(|a| a.len() >= 30)
    );

    // Non-object JSON-RPC payload returns -32600 Invalid Request.
    let bad_env = send(&mut stdin, &mut reader, json!([1, 2, 3]))?;
    assert_eq!(
        bad_env.pointer("/error/code").and_then(Value::as_i64),
        Some(-32600)
    );

    // Empty email/phone strings are ignored on create_contact.
    let created = send(
        &mut stdin,
        &mut reader,
        json!({
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {
                "name": "create_contact",
                "arguments": { "first_name": "Clean", "email": "   ", "phone": "" }
            }
        }),
    )?;
    let text = created
        .pointer("/result/content/0/text")
        .and_then(Value::as_str)
        .ok_or("missing created text")?;
    let contact_val: Value = serde_json::from_str(text)?;
    assert!(
        contact_val
            .get("emails")
            .and_then(Value::as_array)
            .is_some_and(Vec::is_empty)
    );
    assert!(
        contact_val
            .get("phones")
            .and_then(Value::as_array)
            .is_some_and(Vec::is_empty)
    );

    // Import inside read root succeeds.
    let imp_ok = send(
        &mut stdin,
        &mut reader,
        json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": { "name": "import_file", "arguments": { "path": sample_csv } }
        }),
    )?;
    assert_eq!(
        imp_ok.pointer("/result/isError").and_then(Value::as_bool),
        Some(false)
    );

    // Import outside read root is rejected cleanly with isError: true.
    let imp_bad = send(
        &mut stdin,
        &mut reader,
        json!({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": { "name": "import_file", "arguments": { "path": outside_secret } }
        }),
    )?;
    assert_eq!(
        imp_bad.pointer("/result/isError").and_then(Value::as_bool),
        Some(true)
    );

    // Export inside write root succeeds; outside write root fails.
    let exp_ok = send(
        &mut stdin,
        &mut reader,
        json!({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": { "name": "export_file", "arguments": { "path": write_dir.join("out.vcf"), "format": "vcf" } }
        }),
    )?;
    assert_eq!(
        exp_ok.pointer("/result/isError").and_then(Value::as_bool),
        Some(false)
    );

    let exp_bad = send(
        &mut stdin,
        &mut reader,
        json!({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": { "name": "export_file", "arguments": { "path": base.join("escape.vcf"), "format": "vcf" } }
        }),
    )?;
    assert_eq!(
        exp_bad.pointer("/result/isError").and_then(Value::as_bool),
        Some(true)
    );

    drop(stdin);
    let status = child.wait()?;
    assert!(status.success());
    fs::remove_dir_all(&base)?;
    Ok(())
}
