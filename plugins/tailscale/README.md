# Tailscale plugin

Reaches the assistant from your phone or laptop on your own Tailscale tailnet, over HTTPS (so
the microphone works), and trusts the tailnet logins you list as if they had opened the page
with the access key. It is off until you switch it on, and it never uses **Funnel**: nothing is
exposed to the internet.

```sh
python -m speakrail plugin run tailscale status          # on or off, the URL, how many logins
python -m speakrail plugin run tailscale serve on        # tailnet only, HTTPS
python -m speakrail plugin run tailscale serve off
```

The drawer has the same switch. `serve off` clears serve's config only while the plugin's own
handler is all there is on that host; anything you added by hand is left alone and the command
says so.

## Setup

1. **Let your account drive serve, once.** `tailscale serve` asks the daemon, which by default
   allows only root. Run, once, as yourself on the machine:

   ```sh
   sudo tailscale set --operator=$USER
   ```

   The plugin never runs sudo. Without this step it says the line above.
2. Turn the plugin on in `<home>/nova.toml`:

   ```toml
   [plugins.tailscale]
   enabled = true
   hostname = "host.tailnet.ts.net"     # what `tailscale serve status` shows for this machine
   trusted_logins = ["you@example.com"] # the logins that skip the access key
   ```

3. `python -m speakrail plugin run tailscale serve on`, restart the server, and open
   `https://<hostname>/` from a device on the tailnet.

**Not verified on a live tailnet.** Tailscale's documentation says forwarding a *Unix socket*
needs root, where forwarding a port does not, so the operator step above may not be enough and
`serve on` may be refused with the operator hint. If it is, there is no identity trust to be had:
point serve at the port instead (`tailscale serve --bg --https=443 http://127.0.0.1:8180`), leave
`trusted_logins` empty, and open the page with the access key. A TCP listener on a separate port
would look the same to this plugin as the main port, and every page in a browser on this machine
could then send the header itself, so that is the only safe fallback: the key, and no login trust.

## How trust is decided

`tailscale serve` cannot tell the assistant who is visiting: it opens a new connection from
this computer to whatever it proxies, and only the `Tailscale-User-Login` header it adds names
the visitor. Any web page in a browser on this computer can reach a loopback port and send that
header itself, so a header on the port proves nothing.

So the plugin does not proxy to the port. Core serves the same UI on a **Unix socket** in a folder of the plugin's own inside its data
folder (`<home>/plugin_data/tailscale/ingress/`, folder mode `0700`, socket mode `0600`, set
before anything can connect), and `serve` is pointed at that socket instead. A browser cannot open a Unix socket, and another account cannot
open this one, so a request that arrives there came from `tailscaled`. On that socket, and only
there, the plugin reads `Tailscale-User-Login`:

- a login in `trusted_logins` opens the page as the access key would (agent hand-offs, memory,
  trusted tools), with no key and no popup;
- any other tailnet visitor gets the keyless session, as a local page without the key does. That
  is not only talking: it can use every enabled plugin tool except the key-only ones (home
  control, calendar, memory, notes, places, timers); see "What a session without the key can do" in
  [SECURITY.md](../../SECURITY.md). It does not reach agent hand-offs or the drawer. Shared-node
  users are tailnet visitors too;
- the access key still works for everyone, on every listener, and remains the fallback when the
  plugin is off or the header is missing.

A request on the loopback port never reaches the trust check, whatever headers it carries. The
Origin check also accepts `hostname` on that socket, since `serve` may rewrite Host to its
target.

Trust follows the **device**, not the page. Anything that changes something (a POST, a
`/ws`) is trusted only when the browser says it is this page (its `Sec-Fetch-Site: same-origin`,
or an `Origin` naming `hostname`); every other client needs the access key, as it does on the
port. A browser page from another site therefore cannot drive the page, but a program running on
a trusted device can send the same signals, and the device's login is all this plugin sees: put
only devices you would hand the key to in `trusted_logins`, and only people, not a machine's own
login (see below). A trusted login has your powers: the agent hand-off runs commands on this
machine.

Two limits to know. **A connection from this machine itself**, through the tailnet name, is
expected to carry this node's own login, so someone with an account on this computer who can open
`https://<hostname>/` may be treated as that login; this is not verified on a live tailnet, so
keep the machine's own login out of `trusted_logins` and treat the tailnet URL as the owner's.
And a process running as the account Nova runs as can open the socket and send any header, but it
can also read the access key and the settings, so it is outside the boundary this plugin draws.

One assumption is serve's own: that it replaces a `Tailscale-User-Login` header a visitor sends
rather than passing it through. Tailscale's proxy sets these headers on the request it forwards,
and the forged-header curl under "Verifying it" checks what this machine does today.

## Verifying it

- From this machine, a forged header on the port must be refused:

  ```sh
  curl -s -o /dev/null -w '%{http_code}\n' -H 'Tailscale-User-Login: you@example.com' \
    http://127.0.0.1:8180/api/state
  ```

  It answers `401` while the key is required: the plugin is not consulted there.
- From another tailnet device, `https://<hostname>/api/state` with a listed login opens without
  the key popup; with a login that is not listed it is `401`.

## Settings

All three live in `[plugins.tailscale]` in `nova.toml`. A `NOVA_PLUGIN_TAILSCALE_<KEY>` variable
in the environment sets the same key and wins over the file (a string is taken as it is; a list is
written as TOML, e.g. `NOVA_PLUGIN_TAILSCALE_TRUSTED_LOGINS='["you@example.com"]'`). There is no
drawer control for them: the drawer only switches serve on and off.

### `trusted_logins`

- **Name and where**: `[plugins.tailscale] trusted_logins`, or `NOVA_PLUGIN_TAILSCALE_TRUSTED_LOGINS`
  (the variable wins).
- **What it does**: lists the people, by their tailnet login, who open the page as you do: no
  access key, no popup, the agent hand-off and your memory included. Everyone else on your
  tailnet gets the keyless session: voice, plus the enabled plugins' tools that are not key-only
  (home control, calendar, memory, notes, places, timers), but no agents and no drawer. The access
  key still works for everyone.
- **Default and values**: `[]`, which trusts nobody. Each entry is one login as `tailscale status`
  shows it, `name@example.com` or a bare username, no spaces. Letters match case-insensitively,
  ASCII only: Tailscale encodes a non-ASCII login before it reaches the page, so such an entry
  would never match.
- **When to change it**: you open the page from your phone or laptop and type the access key every
  time, or you want a second device to skip it. Add that device's login; remove it when the device
  is gone.
- **Trade-off**: a trusted login has your powers, the agent hand-off (which runs commands on this
  machine) included, and it is held by a device: a program on that device, or whoever else uses
  it, can act as you. List only your own people (or your own devices), never a login shared by a
  household or a team, and not the machine's own login.
- **Example**:

  ```toml
  [plugins.tailscale]
  enabled = true
  trusted_logins = ["you@example.com"]
  ```

### `hostname`

- **Name and where**: `[plugins.tailscale] hostname`, or `NOVA_PLUGIN_TAILSCALE_HOSTNAME` (the
  variable wins).
- **What it does**: tells the page which name it may be opened under, so the browser's check that
  the page was not opened from another site keeps working when Tailscale forwards the request
  under the machine's tailnet name.
- **Default and values**: `""`, for the case where Tailscale keeps the name the address bar shows.
  Otherwise the machine's name in `tailscale serve status`, like `host.tailnet.ts.net`; anything
  else is refused at load.
- **When to change it**: the page loads over `https://<machine>.<tailnet>.ts.net/` but the browser
  console says the request was blocked, or the page says its origin is not allowed. Set this to the
  name in the address bar (the `*.ts.net` name, without `https://`).
- **Trade-off**: only that one name is accepted, so opening the page under another of the
  machine's names is blocked again, and a misspelling fails the same way instead of fixing it.
- **Example**:

  ```toml
  [plugins.tailscale]
  enabled = true
  hostname = "host.tailnet.ts.net"
  ```

### `binary` (Advanced: most people never need this)

- **Name and where**: `[plugins.tailscale] binary`, or `NOVA_PLUGIN_TAILSCALE_BINARY` (the
  variable wins).
- **What it does**: names the Tailscale program this plugin runs to read and change serve.
- **Default and values**: `"tailscale"`, looked up on the server's `PATH`. An absolute path works
  too; a name that is not on the `PATH` is refused at load, and the drawer says serve is unknown.
- **When to change it**: Tailscale is installed somewhere the server does not search (a
  non-standard prefix, or a package that keeps it outside `/usr/bin`), and the drawer shows
  "Serve: unknown" with "the tailscale program was not found".
- **Trade-off**: an absolute path breaks when the program moves (an update that changes prefix),
  where the name keeps working; and pointing it at something else would run that program at the
  server's privilege, so leave it alone unless you installed Tailscale yourself.
- **Example**:

  ```toml
  [plugins.tailscale]
  enabled = true
  binary = "/usr/local/bin/tailscale"
  ```

## What it contacts

Nothing over the network. It runs the local `tailscale` program, which talks to the local
daemon. No secrets.

## Limits

- Nova runs one session at a time: a second device waits (`session_busy`) while one is talking.
- A session a login opened is asked about again at each control message; one opened with the
  access key is not, and a session is never re-checked for its key. A tailnet login does not
  change while the connection lives, so closing the page (or restarting Nova) is what ends a
  session.
- A trusted login has the owner's powers, the agent hand-off included, so trust one person or
  your own devices only.
- Serve is a whole-node setting: turning it on here replaces the handler at `/` on port 443 for
  this machine, as `tailscale serve` itself does.
