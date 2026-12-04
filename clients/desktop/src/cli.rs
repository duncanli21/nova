use std::path::PathBuf;

/// What the process was asked to do.
pub enum Invocation {
    /// Open the window (the default).
    Run(Options),
    /// Send one push-to-talk edge to a running instance and exit.
    Ptt(Action),
    /// Print help or version and exit 0.
    Print(String),
}

pub struct Options {
    pub url: Option<String>,
    pub config: Option<PathBuf>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Down,
    Up,
    Toggle,
}

impl Action {
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "down" => Some(Self::Down),
            "up" => Some(Self::Up),
            "toggle" => Some(Self::Toggle),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Down => "down",
            Self::Up => "up",
            Self::Toggle => "toggle",
        }
    }
}

pub const HELP: &str = "\
nova-desktop: a window for the Nova voice page, with a tray icon and push-to-talk plumbing.

usage: nova-desktop [--url URL] [--config FILE]
       nova-desktop ptt down|up|toggle

  --url URL      load this page instead of the config's url (default http://127.0.0.1:8180/)
  --config FILE  read settings from FILE (default ~/.config/nova-desktop/config.toml)
  -h, --help     this text
  -V, --version  the version

ptt sends a push-to-talk edge over $XDG_RUNTIME_DIR/nova-desktop.sock to the running instance,
which calls window.novaDesktop.ptt(\"down\"|\"up\") in the page. Bind it in the compositor:

  bind  = , F9, exec, nova-desktop ptt down
  bindr = , F9, exec, nova-desktop ptt up
";

/// Hand-rolled on purpose: three flags and one subcommand do not need a parser crate.
pub fn parse(args: &[String]) -> Result<Invocation, String> {
    let mut url = None;
    let mut config: Option<PathBuf> = None;
    let mut rest: Vec<&str> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_str();
        match arg {
            "-h" | "--help" => return Ok(Invocation::Print(HELP.to_string())),
            "-V" | "--version" => {
                return Ok(Invocation::Print(format!(
                    "nova-desktop {}\n",
                    env!("CARGO_PKG_VERSION")
                )))
            }
            "--url" | "--config" => {
                let value = args
                    .get(i + 1)
                    .ok_or_else(|| format!("{arg} needs a value"))?;
                if arg == "--url" {
                    url = Some(value.clone());
                } else {
                    config = Some(PathBuf::from(value));
                }
                i += 2;
                continue;
            }
            _ => {}
        }
        if let Some(value) = arg.strip_prefix("--url=") {
            url = Some(value.to_string());
        } else if let Some(value) = arg.strip_prefix("--config=") {
            config = Some(PathBuf::from(value));
        } else {
            rest.push(arg);
        }
        i += 1;
    }
    match rest.as_slice() {
        [] => Ok(Invocation::Run(Options { url, config })),
        ["ptt", action] => Action::parse(action)
            .map(Invocation::Ptt)
            .ok_or_else(|| format!("unknown push-to-talk edge {action:?} (down, up or toggle)")),
        ["ptt"] => Err("ptt needs an edge: down, up or toggle".to_string()),
        [other, ..] => Err(format!("unknown command {other:?}\n\n{HELP}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn v(args: &[&str]) -> Vec<String> {
        args.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn no_args_opens_the_window() {
        match parse(&v(&[])).ok().unwrap() {
            Invocation::Run(o) => assert!(o.url.is_none() && o.config.is_none()),
            _ => panic!("expected a run"),
        }
    }

    #[test]
    fn url_flag_in_both_forms() {
        for args in [v(&["--url", "http://h:1/"]), v(&["--url=http://h:1/"])] {
            match parse(&args).ok().unwrap() {
                Invocation::Run(o) => assert_eq!(o.url.as_deref(), Some("http://h:1/")),
                _ => panic!("expected a run"),
            }
        }
    }

    #[test]
    fn ptt_edges() {
        for (word, want) in [
            ("down", Action::Down),
            ("up", Action::Up),
            ("toggle", Action::Toggle),
        ] {
            match parse(&v(&["ptt", word])).ok().unwrap() {
                Invocation::Ptt(a) => assert_eq!(a, want),
                _ => panic!("expected a ptt edge"),
            }
        }
    }

    #[test]
    fn ptt_needs_a_known_edge() {
        assert!(parse(&v(&["ptt"])).is_err());
        assert!(parse(&v(&["ptt", "sideways"])).is_err());
        assert!(parse(&v(&["pressed"])).is_err());
        assert!(parse(&v(&["--url"])).is_err());
    }

    #[test]
    fn help_and_version() {
        assert!(matches!(
            parse(&v(&["--help"])).ok().unwrap(),
            Invocation::Print(_)
        ));
        assert!(matches!(
            parse(&v(&["-V"])).ok().unwrap(),
            Invocation::Print(_)
        ));
    }
}
