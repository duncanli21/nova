//! Push-to-talk plumbing: a Unix socket in the runtime dir so the compositor (Hyprland) can send `down`/`up` edges,
//! and the small client the `ptt` subcommand uses.

use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use tauri::{AppHandle, Manager};

use crate::cli::Action;

/// Shared with the tray (the checkbox gates the global shortcut) and the socket thread.
#[derive(Default)]
pub struct Ptt {
    /// The tray's "Push-to-talk keys" checkbox: whether the global shortcut is honoured.
    pub keys: AtomicBool,
    /// The last edge sent, so `toggle` knows which way to go.
    pub held: AtomicBool,
}

/// `$XDG_RUNTIME_DIR/nova-desktop.sock`, else a per-user file under the temp dir.
pub fn socket_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("XDG_RUNTIME_DIR") {
        let dir = PathBuf::from(dir);
        if dir.is_absolute() {
            return dir.join("nova-desktop.sock");
        }
    }
    let user = std::env::var("UID")
        .or_else(|_| std::env::var("USER"))
        .unwrap_or_else(|_| "user".into());
    std::env::temp_dir().join(format!("nova-desktop-{user}.sock"))
}

/// What one received line means: the edge to send and the state to remember. `None` is a bad request.
fn decide(line: &str, held: bool) -> Option<(&'static str, bool)> {
    match Action::parse(line.trim())? {
        Action::Down => Some(("down", true)),
        Action::Up => Some(("up", false)),
        Action::Toggle => Some(if held { ("up", false) } else { ("down", true) }),
    }
}

/// Binds the socket and answers in a thread of its own.
pub fn serve(app: AppHandle, ptt: Arc<Ptt>) -> Result<PathBuf, String> {
    let path = socket_path();
    if path.exists() && UnixStream::connect(&path).is_err() {
        // Left behind by a crash: nobody is listening, so the name is free.
        let _ = std::fs::remove_file(&path);
    }
    let listener = UnixListener::bind(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
    let bound = path.clone();
    std::thread::Builder::new()
        .name("ptt-socket".into())
        .spawn(move || {
            for stream in listener.incoming() {
                match stream {
                    Ok(stream) => answer(stream, &app, &ptt),
                    Err(e) => eprintln!("nova-desktop: ptt socket: {e}"),
                }
            }
        })
        .map_err(|e| format!("ptt socket thread: {e}"))?;
    Ok(bound)
}

fn answer(stream: UnixStream, app: &AppHandle, ptt: &Ptt) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let mut line = String::new();
    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(e) => {
            eprintln!("nova-desktop: ptt socket: {e}");
            return;
        }
    });
    let mut stream = stream;
    if reader.read_line(&mut line).is_err() {
        return;
    }
    let held = ptt.held.load(Ordering::Relaxed);
    let reply = match decide(&line, held) {
        Some((edge, now_held)) => {
            ptt.held.store(now_held, Ordering::Relaxed);
            dispatch(app, edge);
            format!("ok {edge}\n")
        }
        None => format!("err: expected down, up or toggle, got {:?}\n", line.trim()),
    };
    let _ = stream.write_all(reply.as_bytes());
}

/// The one place an edge reaches the page: on the main thread, through the native webview.
pub fn dispatch(app: &AppHandle, edge: &'static str) {
    let Some(window) = app.get_webview_window("main") else {
        eprintln!("nova-desktop: ptt {edge}: no window to send it to");
        return;
    };
    let script = crate::webview::ptt_script(edge);
    let app = app.clone();
    let sent = app.run_on_main_thread(move || {
        if let Err(e) =
            window.with_webview(move |webview| crate::webview::eval_ptt(&webview, &script, edge))
        {
            eprintln!("nova-desktop: ptt {edge}: {e}");
        }
    });
    if let Err(e) = sent {
        eprintln!("nova-desktop: ptt {edge}: main thread unavailable: {e}");
    }
}

/// The `ptt` subcommand: one edge to the running instance. Returns the exit code.
pub fn send(action: Action) -> i32 {
    let path = socket_path();
    let mut stream = match UnixStream::connect(&path) {
        Ok(s) => s,
        Err(e) => {
            eprintln!(
                "nova-desktop: no running instance at {} ({e})",
                path.display()
            );
            return 1;
        }
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    if let Err(e) = writeln!(stream, "{}", action.as_str()) {
        eprintln!("nova-desktop: {}: {e}", path.display());
        return 1;
    }
    let mut reply = String::new();
    match BufReader::new(stream).read_line(&mut reply) {
        Ok(0) => {
            eprintln!("nova-desktop: the app closed the connection without answering");
            1
        }
        Ok(_) if reply.starts_with("ok") => 0,
        Ok(_) => {
            eprintln!("nova-desktop: {}", reply.trim());
            1
        }
        Err(e) => {
            eprintln!("nova-desktop: no answer: {e}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn edges_map_to_state() {
        assert_eq!(decide("down", false), Some(("down", true)));
        assert_eq!(decide("up", true), Some(("up", false)));
        assert_eq!(decide("  down \n", false), Some(("down", true)));
    }

    #[test]
    fn toggle_flips_the_held_state() {
        assert_eq!(decide("toggle", false), Some(("down", true)));
        assert_eq!(decide("toggle", true), Some(("up", false)));
    }

    #[test]
    fn junk_is_refused() {
        assert_eq!(decide("", false), None);
        assert_eq!(decide("sideways", false), None);
        assert_eq!(decide("down up", false), None);
    }

    #[test]
    fn socket_path_is_absolute() {
        let path = socket_path();
        assert!(path.is_absolute(), "{path:?}");
        assert_eq!(path.file_name().unwrap(), "nova-desktop.sock");
    }
}
