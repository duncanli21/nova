use std::path::PathBuf;

/// Where the page lives by default: the live server on this machine.
pub const DEFAULT_URL: &str = "http://127.0.0.1:8180/";

/// The app's settings. The file is optional: every field has a default, and a missing file is not an error.
#[derive(Debug, Clone, serde::Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Config {
    /// The URL of the page to load: the Nova server's live page.
    pub url: String,
    /// Closing the window hides it to the tray instead of quitting.
    pub close_to_tray: bool,
    /// The push-to-talk key for X11 and macOS (Wayland uses the `ptt` CLI instead). Empty disables it.
    pub ptt_shortcut: String,
    /// Start with the window hidden (the tray shows it).
    pub start_hidden: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            url: DEFAULT_URL.to_string(),
            close_to_tray: true,
            ptt_shortcut: "F9".to_string(),
            start_hidden: false,
        }
    }
}

impl Config {
    /// `--config`, else `$XDG_CONFIG_HOME/nova-desktop/config.toml`, else `~/.config/nova-desktop/config.toml`.
    pub fn path(explicit: Option<&PathBuf>) -> PathBuf {
        if let Some(p) = explicit {
            return p.clone();
        }
        let base = std::env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .filter(|p| p.is_absolute())
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))
            .unwrap_or_else(|| PathBuf::from(".config"));
        base.join("nova-desktop").join("config.toml")
    }

    /// Reads the file, or returns the defaults when it does not exist. A file that exists but does not parse is an
    /// error: a typo in a setting should be seen, not silently ignored.
    pub fn load(
        explicit: Option<&PathBuf>,
        url_flag: Option<&str>,
    ) -> Result<(Self, PathBuf), String> {
        let path = Self::path(explicit);
        let mut config = match std::fs::read_to_string(&path) {
            Ok(text) => {
                toml::from_str::<Self>(&text).map_err(|e| format!("{}: {e}", path.display()))?
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                Self::write_default(&path)?;
                Self::default()
            }
            Err(e) => return Err(format!("{}: {e}", path.display())),
        };
        if let Some(url) = url_flag {
            config.url = url.to_string();
        }
        Ok((config, path))
    }

    /// Writes the defaults on first run so the settings are discoverable (`cp` it to change them).
    fn write_default(path: &std::path::Path) -> Result<(), String> {
        if let Some(dir) = path.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let text = format!(
            "# Nova desktop app settings. Every key is optional; these are the defaults.\n\
             # The page to load: the Nova server's live page.\n\
             url = \"{}\"\n\
             # Closing the window hides it to the tray instead of quitting.\n\
             close_to_tray = true\n\
             # Push-to-talk key for X11 and macOS. Wayland ignores it: bind the key in the compositor to\n\
             # `nova-desktop ptt down` / `nova-desktop ptt up` instead (docs/desktop-app.md).\n\
             ptt_shortcut = \"F9\"\n\
             # Start with the window hidden; the tray icon shows it.\n\
             start_hidden = false\n",
            DEFAULT_URL
        );
        std::fs::write(path, text).map_err(|e| format!("{}: {e}", path.display()))
    }

    pub fn parsed_url(&self) -> Result<tauri::Url, String> {
        let url =
            tauri::Url::parse(&self.url).map_err(|e| format!("url = \"{}\": {e}", self.url))?;
        match url.scheme() {
            "http" | "https" => {}
            other => {
                return Err(format!(
                    "url = \"{}\": unsupported scheme {other}",
                    self.url
                ))
            }
        }
        if url.host_str().is_none() {
            return Err(format!("url = \"{}\": no host", self.url));
        }
        Ok(url)
    }
}

/// `scheme://host[:port]` of a URL, the unit the media permission is granted for.
pub fn origin_of(url: &tauri::Url) -> String {
    let host = url.host_str().unwrap_or("");
    let host = if host.contains(':') {
        format!("[{host}]")
    } else {
        host.to_string()
    };
    match url.port() {
        Some(port) => format!("{}://{}:{}", url.scheme(), host, port),
        None => format!("{}://{}", url.scheme(), host),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_are_the_local_server() {
        let c = Config::default();
        assert_eq!(c.url, "http://127.0.0.1:8180/");
        assert!(c.close_to_tray);
        assert_eq!(c.ptt_shortcut, "F9");
        assert!(!c.start_hidden);
    }

    #[test]
    fn partial_file_keeps_other_defaults() {
        let c: Config = toml::from_str("close_to_tray = false\n").unwrap();
        assert_eq!(c.url, DEFAULT_URL);
        assert!(!c.close_to_tray);
        assert_eq!(c.ptt_shortcut, "F9");
    }

    #[test]
    fn unknown_key_is_an_error() {
        assert!(toml::from_str::<Config>("clos_to_tray = false\n").is_err());
    }

    #[test]
    fn origin_keeps_an_explicit_port_and_drops_a_default_one() {
        assert_eq!(
            origin_of(&tauri::Url::parse("http://127.0.0.1:8180/").unwrap()),
            "http://127.0.0.1:8180"
        );
        assert_eq!(
            origin_of(&tauri::Url::parse("http://127.0.0.1/").unwrap()),
            "http://127.0.0.1"
        );
        assert_eq!(
            origin_of(&tauri::Url::parse("https://box.tail1234.ts.net/x").unwrap()),
            "https://box.tail1234.ts.net"
        );
    }

    #[test]
    fn url_must_be_http_and_have_a_host() {
        assert!(Config {
            url: "file:///etc/passwd".into(),
            ..Config::default()
        }
        .parsed_url()
        .is_err());
        assert!(Config {
            url: "http://".into(),
            ..Config::default()
        }
        .parsed_url()
        .is_err());
        assert!(Config::default().parsed_url().is_ok());
    }

    #[test]
    fn path_honours_the_flag() {
        let p = PathBuf::from("/tmp/x.toml");
        assert_eq!(Config::path(Some(&p)), p);
    }
}
