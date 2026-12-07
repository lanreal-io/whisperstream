//! Content-free packaged-engine lifecycle diagnostics.
//!
//! A packaged desktop shell has no console, so `eprintln!` output is lost. The
//! events recorded here are appended to the backend's own `whisperstream.log`
//! as `whisperstream.shell` lines, so a failed or slow engine start leaves
//! evidence in the one file users export or send, even when the engine never
//! writes a line itself. Callers pass only code-authored event names, enum
//! states and numbers: never sidecar output, paths or raw error text, the same
//! content-free rule as every backend log line.
//!
//! The backend owns the file and its rotation. Each event opens, appends and
//! closes the file; Rust opens it with delete sharing on Windows, so the
//! backend can still rotate it while a shell write is in flight.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

const DATA_DIR_ENV_VAR: &str = "WHISPERSTREAM_DATA_DIR";
const LOG_FILE: &str = "whisperstream.log";
#[cfg(target_os = "windows")]
const LINE_ENDING: &str = "\r\n";
#[cfg(not(target_os = "windows"))]
const LINE_ENDING: &str = "\n";

static WRITE_LOCK: Mutex<()> = Mutex::new(());

/// Record one engine lifecycle event, e.g. `record("[Engine] ready elapsed_ms=812")`.
///
/// Best effort: a diagnostics failure never affects the engine lifecycle.
pub fn record(event: &str) {
    let line = format_line(&timestamp(), event);
    eprintln!("{line}");
    if let Some(dir) = log_dir() {
        let _guard = WRITE_LOCK.lock();
        let _ = append_line(&dir, &line);
    }
}

/// Match the backend's `%(asctime)s [%(levelname)s] %(name)s: %(message)s`.
fn format_line(timestamp: &str, event: &str) -> String {
    format!("{timestamp} [INFO] whisperstream.shell: {event}")
}

/// Mirror the backend's `get_log_dir()`: the data-dir override, else the
/// platform application data directory, plus `logs`.
fn log_dir() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os(DATA_DIR_ENV_VAR) {
        if !dir.to_string_lossy().trim().is_empty() {
            return Some(PathBuf::from(dir).join("logs"));
        }
    }
    default_app_dir().map(|dir| dir.join("logs"))
}

#[cfg(target_os = "windows")]
fn default_app_dir() -> Option<PathBuf> {
    std::env::var_os("LOCALAPPDATA").map(|dir| PathBuf::from(dir).join("Whisperstream"))
}

#[cfg(target_os = "macos")]
fn default_app_dir() -> Option<PathBuf> {
    std::env::var_os("HOME").map(|dir| {
        PathBuf::from(dir)
            .join("Library")
            .join("Application Support")
            .join("Whisperstream")
    })
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
fn default_app_dir() -> Option<PathBuf> {
    None
}

fn append_line(dir: &Path, line: &str) -> std::io::Result<()> {
    fs::create_dir_all(dir)?;
    let mut file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(dir.join(LOG_FILE))?;
    // One write call per line keeps each append whole.
    file.write_all(format!("{line}{LINE_ENDING}").as_bytes())
}

fn timestamp() -> String {
    let format = time::macros::format_description!(
        "[year]-[month]-[day] [hour]:[minute]:[second],[subsecond digits:3]"
    );
    let now = time::OffsetDateTime::now_local().unwrap_or_else(|_| time::OffsetDateTime::now_utc());
    now.format(&format).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "ws-engine-diag-{name}-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    #[test]
    fn appends_after_existing_backend_lines_and_creates_the_directory() {
        let dir = temp_dir("append");
        append_line(&dir, "first").unwrap();
        fs::OpenOptions::new()
            .append(true)
            .open(dir.join(LOG_FILE))
            .unwrap()
            .write_all(format!("backend{LINE_ENDING}").as_bytes())
            .unwrap();
        append_line(&dir, "second").unwrap();
        let text = fs::read_to_string(dir.join(LOG_FILE)).unwrap();
        assert_eq!(text.lines().collect::<Vec<_>>(), ["first", "backend", "second"]);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn lines_use_the_backend_format_and_shell_logger_name() {
        assert_eq!(
            format_line("2026-12-07 08:15:05,123", "[Engine] ready elapsed_ms=812"),
            "2026-12-07 08:15:05,123 [INFO] whisperstream.shell: [Engine] ready elapsed_ms=812"
        );
    }

    #[test]
    fn timestamp_matches_the_backend_log_format() {
        let stamp = timestamp();
        // e.g. 2026-12-07 08:15:05,123
        assert_eq!(stamp.len(), 23, "{stamp}");
        assert_eq!(&stamp[19..20], ",");
    }
}
