//! Workspace task runner enforcing architectural layers, lint rules, and CI gates.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

struct LayerRule {
    manifest: &'static str,
    allowed_internal: &'static [&'static str],
    forbidden_any: &'static [&'static str],
}

const LAYER_RULES: &[LayerRule] = &[
    LayerRule {
        manifest: "crates/contactscraft-vcard/Cargo.toml",
        allowed_internal: &[],
        forbidden_any: &[],
    },
    LayerRule {
        manifest: "crates/contactscraft-core/Cargo.toml",
        allowed_internal: &["contactscraft-vcard"],
        forbidden_any: &[],
    },
    LayerRule {
        manifest: "crates/contactscraft-sync/Cargo.toml",
        allowed_internal: &["contactscraft-core", "contactscraft-vcard"],
        forbidden_any: &["contactscraft-ui", "contactscraft-engine"],
    },
    LayerRule {
        manifest: "crates/contactscraft-macos/Cargo.toml",
        allowed_internal: &["contactscraft-core", "contactscraft-sync"],
        forbidden_any: &[
            "contactscraft-ui",
            "contactscraft-engine",
            "reqwest",
            "rusqlite",
        ],
    },
    LayerRule {
        manifest: "crates/contactscraft-engine/Cargo.toml",
        allowed_internal: &[
            "contactscraft-core",
            "contactscraft-vcard",
            "contactscraft-sync",
            "contactscraft-macos",
        ],
        forbidden_any: &["contactscraft-ui"],
    },
    LayerRule {
        manifest: "crates/contactscraft-ui/Cargo.toml",
        allowed_internal: &["contactscraft-core", "contactscraft-engine"],
        forbidden_any: &["contactscraft-sync", "reqwest", "rusqlite"],
    },
    LayerRule {
        manifest: "apps/contactscraft-cli/Cargo.toml",
        allowed_internal: &[
            "contactscraft-core",
            "contactscraft-engine",
            "contactscraft-macos",
            "contactscraft-sync",
            "contactscraft-vcard",
        ],
        forbidden_any: &["contactscraft-ui", "egui", "eframe"],
    },
];

const WORKSPACE_CRATES: &[&str] = &[
    "contactscraft-vcard",
    "contactscraft-core",
    "contactscraft-sync",
    "contactscraft-macos",
    "contactscraft-engine",
    "contactscraft-ui",
];

fn repo_root() -> PathBuf {
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    match manifest_dir.parent() {
        Some(parent) => parent.to_path_buf(),
        None => manifest_dir,
    }
}

fn parse_dependency_names(toml_text: &str) -> Vec<String> {
    let mut in_deps = false;
    let mut deps = Vec::new();
    for raw_line in toml_text.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') {
            in_deps = line.ends_with("dependencies]");
            continue;
        }
        if !in_deps {
            continue;
        }
        if let Some((lhs, _rhs)) = line.split_once('=') {
            let name = lhs.trim();
            let base = name.split('.').next().unwrap_or(name).trim();
            if !base.is_empty() {
                deps.push(base.to_owned());
            }
        }
    }
    deps
}

fn has_workspace_lints(toml_text: &str) -> bool {
    let mut in_lints = false;
    for raw_line in toml_text.lines() {
        let line = raw_line.trim();
        if line.starts_with('[') {
            in_lints = line == "[lints]";
            continue;
        }
        if in_lints && line.replace(' ', "") == "workspace=true" {
            return true;
        }
    }
    false
}

fn check_layers(root: &Path) -> Result<(), String> {
    let mut errors = Vec::new();
    for rule in LAYER_RULES {
        let path = root.join(rule.manifest);
        let text = fs::read_to_string(&path)
            .map_err(|err| format!("failed reading {}: {err}", path.display()))?;
        let deps = parse_dependency_names(&text);
        for dep in deps {
            if WORKSPACE_CRATES.contains(&dep.as_str())
                && !rule.allowed_internal.contains(&dep.as_str())
            {
                errors.push(format!(
                    "{}: forbidden internal dependency `{dep}`",
                    rule.manifest
                ));
            }
            if rule.forbidden_any.contains(&dep.as_str()) {
                errors.push(format!("{}: forbidden dependency `{dep}`", rule.manifest));
            }
        }
    }
    if errors.is_empty() {
        println!("layer-check: ok");
        Ok(())
    } else {
        Err(errors.join("\n"))
    }
}

fn walk_files(dir: &Path, out: &mut Vec<PathBuf>) -> Result<(), String> {
    if !dir.is_dir() {
        return Ok(());
    }
    let entries =
        fs::read_dir(dir).map_err(|err| format!("failed reading dir {}: {err}", dir.display()))?;
    for entry in entries {
        let entry = entry.map_err(|err| format!("failed reading entry: {err}"))?;
        let path = entry.path();
        if path.is_dir() {
            walk_files(&path, out)?;
        } else {
            out.push(path);
        }
    }
    Ok(())
}

fn has_macos_adapter_lints(toml_text: &str) -> bool {
    let required = [
        "unsafe_code = \"deny\"",
        "unwrap_used = \"deny\"",
        "expect_used = \"deny\"",
        "panic = \"deny\"",
        "todo = \"deny\"",
        "unimplemented = \"deny\"",
        "cognitive_complexity = \"deny\"",
        "too_many_arguments = \"deny\"",
        "wildcard_imports = \"deny\"",
        "while_float = \"deny\"",
    ];
    required.iter().all(|needle| toml_text.contains(needle))
}

fn check_unsafe_safety_comments(path: &Path, text: &str, errors: &mut Vec<String>) {
    let lines: Vec<&str> = text.lines().collect();
    for (idx, line) in lines.iter().enumerate() {
        let trimmed = line.trim();
        if trimmed.starts_with("//") {
            continue;
        }
        if trimmed.contains("unsafe {") {
            let start = idx.saturating_sub(4);
            let has_safety = lines[start..=idx]
                .iter()
                .any(|prev| prev.contains("// SAFETY:"));
            if !has_safety {
                errors.push(format!(
                    "missing `// SAFETY:` comment before `unsafe` block at {}:{}",
                    path.display(),
                    idx + 1
                ));
            }
        }
    }
}

fn check_lint_rules(root: &Path) -> Result<(), String> {
    let mut errors = Vec::new();
    let forbidden_exts = ["js", "ts", "tsx", "jsx", "py"];
    let macos_manifest = root.join("crates/contactscraft-macos/Cargo.toml");
    let macos_bridge = root.join("crates/contactscraft-macos/src/bridge.rs");

    let mut files = Vec::new();
    walk_files(&root.join("crates"), &mut files)?;
    walk_files(&root.join("apps"), &mut files)?;

    for file in files {
        if let Some(ext) = file.extension().and_then(|e| e.to_str())
            && forbidden_exts.contains(&ext)
        {
            errors.push(format!(
                "non-Rust source file forbidden in workspace: {}",
                file.display()
            ));
        }
        if file.file_name().and_then(|n| n.to_str()) == Some("Cargo.toml") {
            let text = fs::read_to_string(&file)
                .map_err(|err| format!("failed reading {}: {err}", file.display()))?;
            if file == macos_manifest {
                if !has_macos_adapter_lints(&text) {
                    errors.push(format!(
                        "missing required explicit lints in {}",
                        file.display()
                    ));
                }
            } else if !has_workspace_lints(&text) {
                errors.push(format!(
                    "missing `[lints] workspace = true` in {}",
                    file.display()
                ));
            }
        }
        if file.extension().and_then(|e| e.to_str()) == Some("rs") {
            let text = fs::read_to_string(&file)
                .map_err(|err| format!("failed reading {}: {err}", file.display()))?;
            if text.contains("allow(unsafe_code)") {
                if file == macos_bridge {
                    check_unsafe_safety_comments(&file, &text, &mut errors);
                } else {
                    errors.push(format!(
                        "disallowed `allow(unsafe_code)` outside V2 platform adapter: {}",
                        file.display()
                    ));
                }
            }
        }
    }

    if errors.is_empty() {
        println!("lint-rules: ok");
        Ok(())
    } else {
        Err(errors.join("\n"))
    }
}

fn run_cargo(args: &[&str]) -> Result<(), String> {
    let status = Command::new("cargo")
        .args(args)
        .status()
        .map_err(|err| format!("failed launching `cargo {}`: {err}", args.join(" ")))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!(
            "`cargo {}` failed with status {status}",
            args.join(" ")
        ))
    }
}

fn run() -> Result<(), String> {
    let root = repo_root();
    let task = env::args().nth(1).unwrap_or_else(|| "ci".to_owned());
    match task.as_str() {
        "layer-check" => check_layers(&root),
        "lint-rules" => check_lint_rules(&root),
        "ci" => {
            check_layers(&root)?;
            check_lint_rules(&root)?;
            run_cargo(&["fmt", "--all", "--", "--check"])?;
            run_cargo(&["check", "--workspace", "--all-targets"])?;
            run_cargo(&[
                "clippy",
                "--workspace",
                "--all-targets",
                "--",
                "-D",
                "warnings",
            ])?;
            run_cargo(&["test", "--workspace"])?;
            Ok(())
        }
        other => Err(format!(
            "unknown xtask command `{other}` (expected: layer-check, lint-rules, ci)"
        )),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("xtask error:\n{err}");
            ExitCode::FAILURE
        }
    }
}
