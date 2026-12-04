//! Nova desktop app: a Tauri window for the Nova server's live page, with a tray and push-to-talk plumbing.
//!
//! The page is not bundled; it is loaded from `url` (default http://127.0.0.1:8180/) so the look stays identical to the
//! web page. The access key is typed into the page and stored by the page; this app never sees it.

mod cli;
mod config;
mod ptt;
mod tray;
mod webview;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use tauri::{Manager, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

/// Settings plus the pieces the event handlers share.
pub struct Runtime {
    pub config: config::Config,
    pub ptt: Arc<ptt::Ptt>,
    /// Whether the tray icon came up. Without it, a close must quit or the window would be unreachable.
    pub tray: AtomicBool,
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match cli::parse(&args) {
        Ok(cli::Invocation::Print(text)) => print!("{text}"),
        Ok(cli::Invocation::Ptt(action)) => std::process::exit(ptt::send(action)),
        Ok(cli::Invocation::Run(options)) => run(options),
        Err(e) => {
            eprintln!("nova-desktop: {e}");
            std::process::exit(2);
        }
    }
}

fn run(options: cli::Options) {
    let (config, config_path) =
        match config::Config::load(options.config.as_ref(), options.url.as_deref()) {
            Ok(v) => v,
            Err(e) => {
                eprintln!("nova-desktop: {e}");
                std::process::exit(1)
            }
        };
    let url = match config.parsed_url() {
        Ok(u) => u,
        Err(e) => {
            eprintln!("nova-desktop: {e}");
            std::process::exit(1)
        }
    };
    let origin = config::origin_of(&url);
    eprintln!(
        "nova-desktop {}: config {}, page {}, origin {origin}",
        env!("CARGO_PKG_VERSION"),
        config_path.display(),
        url
    );

    let ptt = Arc::new(ptt::Ptt::default());
    ptt.keys.store(true, Ordering::Relaxed);

    let shortcut = match config.ptt_shortcut.trim() {
        "" => None,
        text => match text.parse::<Shortcut>() {
            Ok(s) => Some(s),
            Err(e) => {
                eprintln!("nova-desktop: ptt_shortcut = {text:?} is not a key: {e}; the global shortcut is off");
                None
            }
        },
    };

    let ptt_for_shortcut = ptt.clone();
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| tray::focus_main(app)))
        .plugin(tauri_plugin_window_state::Builder::default().build())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, _shortcut, event| {
                    if !ptt_for_shortcut.keys.load(Ordering::Relaxed) {
                        return;
                    }
                    match event.state() {
                        ShortcutState::Pressed => ptt::dispatch(app, "down"),
                        ShortcutState::Released => ptt::dispatch(app, "up"),
                    }
                })
                .build(),
        )
        .manage(Runtime { config: config.clone(), ptt: ptt.clone(), tray: AtomicBool::new(false) })
        .setup(move |app| {
            let handle = app.handle().clone();
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url.clone()))
                .title("Nova")
                .inner_size(1180.0, 820.0)
                .min_inner_size(420.0, 360.0)
                .visible(!config.start_hidden)
                .build()?;

            webview::install_media_permissions(&window, origin.clone());

            let tray_up = tray::build(&handle, ptt.clone());
            handle.state::<Runtime>().tray.store(tray_up, Ordering::Relaxed);
            if config.start_hidden && !tray_up {
                eprintln!("nova-desktop: start_hidden without a tray would hide the app for good; showing the window");
                let _ = window.show();
            }

            match ptt::serve(handle.clone(), ptt.clone()) {
                Ok(socket) => eprintln!("nova-desktop: ptt socket {}", socket.display()),
                Err(e) => eprintln!("nova-desktop: ptt socket off ({e}); the `ptt` subcommand will not reach this instance"),
            }

            match shortcut {
                Some(shortcut) => {
                    if std::env::var_os("WAYLAND_DISPLAY").is_some() {
                        eprintln!(
                            "nova-desktop: Wayland session: the global shortcut {shortcut:?} is not registered \
                             (compositor keys run `nova-desktop ptt`); see docs/desktop-app.md"
                        );
                    } else {
                        match app.global_shortcut().register(shortcut) {
                            Ok(()) => eprintln!("nova-desktop: global push-to-talk key {shortcut:?} registered"),
                            Err(e) => eprintln!("nova-desktop: global shortcut {shortcut:?} not registered: {e}"),
                        }
                    }
                }
                None => eprintln!("nova-desktop: no global push-to-talk key configured"),
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let runtime = window.state::<Runtime>();
                if runtime.config.close_to_tray && runtime.tray.load(Ordering::Relaxed) {
                    api.prevent_close();
                    let _ = window.hide();
                    eprintln!("nova-desktop: window closed to the tray (close_to_tray = true)");
                }
            }
        });

    builder
        .run(tauri::generate_context!())
        .expect("nova-desktop: the event loop failed");
}
