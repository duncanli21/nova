//! The tray icon: Show, Hide, Push-to-talk keys, Quit. It needs libayatana-appindicator3 at runtime; when that library
//! is missing the tray build panics inside the underlying crate, which is caught here so the app keeps its window.

use std::panic::AssertUnwindSafe;
use std::sync::atomic::Ordering;
use std::sync::Arc;

use tauri::menu::{CheckMenuItemBuilder, MenuBuilder, MenuItemBuilder};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Manager};

use crate::ptt::Ptt;

const TRAY_ICON: &[u8] = include_bytes!("../icons/tray.png");

/// Returns whether the tray exists, so closing the window can fall back to quitting.
pub fn build(app: &AppHandle, ptt: Arc<Ptt>) -> bool {
    // The tray crate panics when the appindicator library is absent; report that as a warning, not a crash.
    let previous = std::panic::take_hook();
    std::panic::set_hook(Box::new(|info| eprintln!("nova-desktop: tray: {info}")));
    let outcome = std::panic::catch_unwind(AssertUnwindSafe(|| create(app, ptt)));
    std::panic::set_hook(previous);
    match outcome {
        Ok(Ok(())) => {
            eprintln!("nova-desktop: tray icon up");
            true
        }
        Ok(Err(e)) => {
            eprintln!(
                "nova-desktop: tray unavailable ({e}); the window stays and closing it quits"
            );
            false
        }
        Err(_) => {
            eprintln!(
                "nova-desktop: tray unavailable (libayatana-appindicator3 not installed?); \
                 the window stays and closing it quits"
            );
            false
        }
    }
}

fn create(app: &AppHandle, ptt: Arc<Ptt>) -> tauri::Result<()> {
    let show = MenuItemBuilder::with_id("show", "Show").build(app)?;
    let hide = MenuItemBuilder::with_id("hide", "Hide").build(app)?;
    let keys = CheckMenuItemBuilder::with_id("ptt", "Push-to-talk keys")
        .checked(ptt.keys.load(Ordering::Relaxed))
        .build(app)?;
    let quit = MenuItemBuilder::with_id("quit", "Quit").build(app)?;
    let menu = MenuBuilder::new(app)
        .items(&[&show, &hide, &keys, &quit])
        .build()?;

    let ptt_for_menu = ptt.clone();
    TrayIconBuilder::with_id("nova")
        .icon(tauri::image::Image::from_bytes(TRAY_ICON)?)
        .tooltip("Nova")
        .menu(&menu)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "show" => show_main(app),
            "hide" => hide_main(app),
            "ptt" => {
                let on = !ptt_for_menu.keys.load(Ordering::Relaxed);
                ptt_for_menu.keys.store(on, Ordering::Relaxed);
                eprintln!(
                    "nova-desktop: push-to-talk keys {}",
                    if on {
                        "on (the global shortcut is honoured)"
                    } else {
                        "off"
                    }
                );
            }
            "quit" => {
                eprintln!("nova-desktop: quit from the tray");
                app.exit(0);
            }
            other => eprintln!("nova-desktop: tray: unknown item {other}"),
        })
        .build(app)?;
    Ok(())
}

pub fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

pub fn hide_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.hide();
    }
}

/// Windows are labelled "main"; a second launch focuses the running one.
pub fn focus_main(app: &AppHandle) {
    eprintln!("nova-desktop: second launch, focusing the running window");
    show_main(app);
}
