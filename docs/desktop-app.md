# The Nova desktop app

A small Rust/Tauri 2 window around the Nova voice page. It does **not** bundle the page: it opens the server's live page
from a URL, so the look is the web page's look and never drifts from it. The access key is typed into the page as
usual and stored by the page; the app never reads, logs or writes it.

The code is in `clients/desktop/` (its own cargo workspace; not part of `scripts/check.sh`).

## Build and run

```sh
export PATH="$HOME/.cargo/bin:$PATH"
cd clients/desktop
cargo run                 # opens http://127.0.0.1:8180/
cargo run -- --url http://127.0.0.1:8180/   # or any other address, e.g. the Tailscale host
```

There is no npm step and no `cargo tauri`: `tauri-build` only needs a `frontendDist` directory to exist, and
`ui/index.html` (a placeholder, never shown) is that directory. `cargo build --release` produces one binary,
`target/release/nova-desktop`.

Checks: `cargo clippy --all-targets -- -D warnings` and `cargo test`.

Requirements on the build host: rustup stable, and the GTK/WebKit development packages for
webkit2gtk-4.1 (`pkg-config --modversion webkit2gtk-4.1`).

## Settings

`~/.config/nova-desktop/config.toml` (respects `$XDG_CONFIG_HOME`), written with the defaults on first run and
overridable with flags:

```toml
url = "http://127.0.0.1:8180/"   # --url
close_to_tray = true
ptt_shortcut = "F9"              # empty string turns the global key off
start_hidden = false
```

A key that is not in the file keeps its default; an unknown key is an error at start-up (so a typo is seen).

## Window

* Title `Nova`, 1180x820 to start; size and position are saved on quit and restored on the next start
  (`tauri-plugin-window-state`).
* One instance: a second launch focuses the running window and exits (`tauri-plugin-single-instance`).
* Closing the window hides it to the tray when `close_to_tray = true` and the tray exists. Without a tray a close
  quits, so the window can never become unreachable.

## Tray

Menu: **Show**, **Hide**, **Push-to-talk keys** (the global shortcut on/off), **Quit**.

The icon is drawn in the page's blob colour (`--brand-pink`, `#f59eb9`) by `icons/make_icons.py`; the PNGs are
committed, so a build never runs Python.

The tray is a libayatana-appindicator (or libappindicator) client, loaded at runtime with `dlopen`, so the library is
only needed at run time: `libayatana-appindicator3` on Arch/CachyOS. **If it is missing the app keeps running with its
window and logs `tray unavailable`** — the tray crate panics when the library is absent, and that panic is caught and
turned into a warning; `close_to_tray` is then ignored so closing quits. The icon only shows if the desktop has a
StatusNotifier host (Hyprland with a bar that implements it does).

## Microphone in WebKitGTK

`src/webview.rs`, applied to the native webview through tauri's `with_webview` on the GTK main thread:

1. **Settings** (on `WebKitSettings`): `set_enable_media_stream(true)`, `set_enable_webrtc(true)`,
   `set_enable_mediasource(true)`, `set_enable_media(true)`. Without the first two, `getUserMedia` rejects.
2. **Permission**: the `permission-request` signal is connected. Every request is answered — an embedded webview has
   no prompt UI, so an unhandled request would hang. A `UserMediaPermissionRequest` is allowed **only** when it asks
   for audio and no video **and** the view's current URI has the configured origin (scheme, host and port, e.g.
   `http://127.0.0.1:8180`). Everything else is denied, and each decision is logged as `microphone granted to …` or
   `microphone denied to …`.

Capture itself needs GStreamer's audio sources (gst-plugins-good: `pulsesrc`/`pipewiresrc`, plus `autoaudiosrc`). This
repo never installs system packages; if `getUserMedia` fails with `NotSupportedError`/`NotAllowedError`, check
`gst-inspect-1.0 | grep -E 'pulsesrc|pipewiresrc|autoaudiosrc'`.

## Push-to-talk

The page is unchanged in this phase; the app calls a hook **if the page defines one**:

```js
window.novaDesktop.ptt("down");   // or "up"
```

When the hook is missing the app logs `page answered "no-hook"` and does nothing else — the page keeps working as it
does today.

Two ways to produce an edge:

* **Compositor keys (works on Wayland).** `nova-desktop ptt down|up|toggle` writes one line to the running instance
  over a Unix socket at `$XDG_RUNTIME_DIR/nova-desktop.sock` (mode 0600) and prints nothing on success. Hyprland:

  ```conf
  bind  = , F9, exec, nova-desktop ptt down
  bindr = , F9, exec, nova-desktop ptt up
  ```

  `nova-desktop ptt toggle` flips the state the app remembers, for a hold-free key.

* **Global shortcut (X11 and macOS).** `ptt_shortcut` (default `F9`) is registered with
  `tauri-plugin-global-shortcut`; press sends `down`, release sends `up`. On Wayland the registration is skipped with a
  log line, because the protocol is not available there.

The tray's **Push-to-talk keys** item gates the global shortcut only; the `ptt` subcommand always delivers (the
compositor owns those keys).

`nova-desktop --help` lists the flags. `nova-desktop ptt down` exits 1 with a message when no instance is running.

## macOS

Not built or tested here. The GTK/WebKitGTK code is `#[cfg(target_os = "linux")]` (also in `Cargo.toml`), so the rest of
the app is platform-neutral and a macOS build has the pieces it needs; the webview bridge is a logged no-op until it
gets a WKWebView version. WKWebView also needs the `NSCameraUsageDescription`/`NSMicrophoneUsageDescription` bundle keys
and its own media-capture permission path — phase 2 work, see `report.md`.
