//! The webview bridge. On Linux the native view is WebKitGTK: two things the page needs are not on by default in an
//! embedded webview — the media stream/WebRTC settings (for `getUserMedia`) and a permission grant — and both are
//! installed here, scoped to the configured origin. On other platforms this module is a logged no-op for now (a macOS
//! build needs its own WKWebView path for both).

/// The JS one edge runs. It calls the page's hook if there is one, and returns a word the callback can log, which is
/// also the proof that the eval reached the page.
pub fn ptt_script(edge: &str) -> String {
    let mut js = String::with_capacity(400);
    js.push_str("(() => {\n");
    js.push_str("  const h = window.novaDesktop;\n");
    js.push_str("  if (h && typeof h.ptt === \"function\") { try { h.ptt(\"");
    js.push_str(edge);
    js.push_str("\"); return \"hook\"; } catch (e) { return \"hook-threw:\" + String(e); } }\n");
    js.push_str(
        "  console.warn(\"[nova-desktop] the page has no window.novaDesktop.ptt hook; dropped ptt ",
    );
    js.push_str(edge);
    js.push_str("\");\n  return \"no-hook\";\n})()");
    js
}

#[cfg(target_os = "linux")]
mod linux {
    use tauri::webview::PlatformWebview;
    use webkit2gtk::glib::Cast;
    use webkit2gtk::{
        PermissionRequestExt, SettingsExt, UserMediaPermissionRequestExt, WebViewExt,
    };

    /// Turns on media capture and auto-grants the microphone to the configured origin only.
    ///
    /// Runs on the GTK main thread (tauri's `with_webview` guarantees it). The permission handler is checked on every
    /// `permission-request`: it grants a `UserMediaPermissionRequest` that asks for audio and no video, and only while
    /// the view is on the configured origin. Everything else is denied explicitly (an embedded webview has no prompt
    /// UI, so a request left unhandled would just hang).
    pub fn install_media_permissions(window: &tauri::WebviewWindow, origin: String) {
        let _ = window.with_webview(move |webview| {
            let view = webview.inner();
            match view.settings() {
                Some(settings) => {
                    settings.set_enable_media_stream(true);
                    settings.set_enable_webrtc(true);
                    settings.set_enable_mediasource(true);
                    settings.set_enable_media(true);
                    eprintln!("nova-desktop: webkit settings: media_stream, webrtc, mediasource, media on");
                }
                None => eprintln!("nova-desktop: webkit settings unavailable; getUserMedia may not work"),
            }
            view.connect_permission_request(move |view, request| {
                let Some(media) = request.downcast_ref::<webkit2gtk::UserMediaPermissionRequest>() else {
                    eprintln!("nova-desktop: permission request (non-media) denied");
                    request.deny();
                    return true;
                };
                let page = view.uri().map(|u| u.to_string()).unwrap_or_default();
                let page_origin = tauri::Url::parse(&page).map(|u| crate::config::origin_of(&u)).unwrap_or_default();
                let audio_only = media.is_for_audio_device() && !media.is_for_video_device();
                if page_origin == origin && audio_only {
                    media.allow();
                    eprintln!("nova-desktop: microphone granted to {page_origin}");
                } else {
                    media.deny();
                    eprintln!(
                        "nova-desktop: microphone denied to {} (origin matches: {}, audio only: {})",
                        if page_origin.is_empty() { page.as_str() } else { page_origin.as_str() },
                        page_origin == origin,
                        audio_only
                    );
                }
                true
            });
        });
    }

    /// Evaluates the script on the GTK main thread and logs what the page answered.
    pub fn eval_ptt(webview: &PlatformWebview, script: &str, edge: &str) {
        let view = webview.inner();
        let edge = edge.to_string();
        view.evaluate_javascript(
            script,
            None,
            None,
            None::<&gtk::gio::Cancellable>,
            move |result| match result {
                Ok(value) => {
                    let answer = javascriptcore::ValueExt::to_str(&value).to_string();
                    if answer == "hook" {
                        eprintln!("nova-desktop: ptt {edge}: js ran, window.novaDesktop.ptt called");
                    } else {
                        eprintln!("nova-desktop: ptt {edge}: js ran, page answered {answer:?} (hook missing or threw)");
                    }
                }
                Err(e) => eprintln!("nova-desktop: ptt {edge}: js error: {e}"),
            },
        );
    }
}

#[cfg(target_os = "linux")]
pub use linux::{eval_ptt, install_media_permissions};

#[cfg(not(target_os = "linux"))]
pub fn install_media_permissions(_window: &tauri::WebviewWindow, _origin: String) {
    eprintln!(
        "nova-desktop: media permissions are Linux-only for now: on this platform getUserMedia needs its own \
         webview path (see docs/desktop-app.md)"
    );
}

#[cfg(not(target_os = "linux"))]
pub fn eval_ptt(_webview: &tauri::webview::PlatformWebview, _script: &str, edge: &str) {
    eprintln!("nova-desktop: ptt {edge}: no webview bridge on this platform yet");
}
