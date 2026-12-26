//! Rotating, redacted runtime file logger writing to `<data_dir>/logs/contactscraft.log`.

use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

use chrono::Utc;

const MAX_LOG_BYTES: u64 = 2 * 1024 * 1024;
const LOG_FILE_NAME: &str = "contactscraft.log";
const ROTATED_FILE_NAME: &str = "contactscraft.log.1";

struct LogWriter {
    path: PathBuf,
    rotated_path: PathBuf,
    file: Option<File>,
    written: u64,
}

impl LogWriter {
    fn open(path: PathBuf, rotated_path: PathBuf) -> Self {
        let written = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)
            .ok();
        Self {
            path,
            rotated_path,
            file,
            written,
        }
    }

    fn rotate_if_needed(&mut self, incoming: u64) {
        if self.written.saturating_add(incoming) <= MAX_LOG_BYTES {
            return;
        }
        self.file.take();
        let _ = fs::remove_file(&self.rotated_path);
        let _ = fs::rename(&self.path, &self.rotated_path);
        self.file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .ok();
        self.written = 0;
    }

    fn write_entry(&mut self, level: &str, message: &str) {
        let ts = Utc::now().format("%Y-%m-%dT%H:%M:%SZ");
        let sanitized = message.replace(['\r', '\n'], " ");
        let line = format!("[{ts}] [{level}] {sanitized}\n");
        let bytes = line.as_bytes();
        self.rotate_if_needed(bytes.len() as u64);
        if let Some(ref mut file) = self.file
            && file.write_all(bytes).is_ok()
        {
            let _ = file.flush();
            self.written = self.written.saturating_add(bytes.len() as u64);
        }
    }
}

static LOGGER: OnceLock<Mutex<LogWriter>> = OnceLock::new();

/// Initialize the global rotating log file under `<base_dir>/logs/contactscraft.log`.
pub fn init_logging(base_dir: &Path) -> PathBuf {
    let logs_dir = base_dir.join("logs");
    let _ = fs::create_dir_all(&logs_dir);
    let log_path = logs_dir.join(LOG_FILE_NAME);
    let rotated_path = logs_dir.join(ROTATED_FILE_NAME);
    let _ = LOGGER.get_or_init(|| Mutex::new(LogWriter::open(log_path.clone(), rotated_path)));
    log_path
}

/// Append an informational log line.
pub fn log_info(message: &str) {
    if let Some(mutex) = LOGGER.get()
        && let Ok(mut writer) = mutex.lock()
    {
        writer.write_entry("INFO", message);
    }
}

/// Append an error log line.
pub fn log_error(message: &str) {
    if let Some(mutex) = LOGGER.get()
        && let Ok(mut writer) = mutex.lock()
    {
        writer.write_entry("ERROR", message);
    }
}

/// Return up to the last `max_lines` lines from the active runtime log file.
#[must_use]
pub fn read_recent_log_tail(max_lines: usize) -> String {
    let Some(mutex) = LOGGER.get() else {
        return String::new();
    };
    let path = {
        let Ok(writer) = mutex.lock() else {
            return String::new();
        };
        writer.path.clone()
    };
    let Ok(content) = fs::read_to_string(path) else {
        return String::new();
    };
    let lines: Vec<&str> = content.lines().collect();
    let start = lines.len().saturating_sub(max_lines);
    lines[start..].join("\n")
}
