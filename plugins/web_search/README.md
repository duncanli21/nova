# Web search plugin

Before enabling web search, if you searched before it was a plugin:

1. Add `[plugins.web_search]` with `enabled = true` to `nova.toml`, and move every old search
   setting you set into that table (see Settings below). The assistant names each old setting it
   still finds at start-up, never with its value, and no longer reads any of them.
2. Restart the assistant.

Gives the model the `web_search` tool, first in the tool block, and the fact "You can search the
web." A search reads the top result pages through a self-hosted Firecrawl when one runs. In a
session that may hand tasks off, a thin result or a research question also starts one hand-off
to dig deeper. It is off until you switch it on.

## What it contacts

When the tool is used, depending on `backend`. The manifest lists the same hosts.

| Host | For |
| --- | --- |
| `search.parallel.ai`, `mcp.exa.ai`, `api.keenable.ai` | `backend = "keyless"`: free anonymous search, tried in `keyless_vendors` order |
| the `searxng_url` server (`127.0.0.1:8888`) | The last fallback of every backend, never a backend of its own |
| the `firecrawl_url` server (`127.0.0.1:3002`) | Reading the top result pages (it fetches them) |
| `google.serper.dev` | `backend = "serper"` with `SERPER_API_KEY` set (paid) |
| `api.search.brave.com` | `backend = "brave"` with `BRAVE_API_KEY` set (paid) |

Serper and Brave bill per search. They run only when `backend` names them and their key is set,
and at most `paid_monthly_max` times a calendar month (UTC), both together: the plugin counts each
request before it is sent in `paid-quota.json` in its data folder. Past the cap, without the key,
or with a counter that cannot be read or written, the search uses the free ring (the keyless
endpoints) and then the SearXNG server. The log says once a month that the cap was reached, and
once at start-up which secret is missing, never a key's value. To start a month's count again,
delete the file; to fix a counter the log calls unreadable, delete it too.

The count holds for one server process: two servers sharing one home can overshoot the cap, so
run one server per home.

## Settings

In `<home>/nova.toml` under `[plugins.web_search]`; each key can also be set with
`NOVA_PLUGIN_WEB_SEARCH_<KEY>` (upper case), which wins over the file. The plugin is off until you
set `enabled = true`. The table also names the old setting each key replaces, as its variable and
its key in the JSON config file, so an old file can be translated.

```toml
[plugins.web_search]
enabled = true
backend = "keyless"
```

| Setting | Default and values | What it does, when to change it, and the trade-off (and what it was) |
| --- | --- | --- |
| `enabled` | `false` | Turns search on. Was `SEARCH` / `search` (any value but `off`). |
| `backend` | `keyless`; `keyless`, `serper` or `brave` (an old `searxng` runs `keyless`, and the start-up notice says so) | Where results come from: the free keyless endpoints, or a paid Serper or Brave account. Use a paid backend for steadier results; it needs its key and spends your quota, and past `paid_monthly_max` searches fall back to the free ring. Was `SEARCH` / `search`. |
| `searxng_url` | `http://127.0.0.1:8888/search`; a URL | The SearXNG server, the last fallback of every backend. Point it at your own server; a wrong or absent one simply removes that fallback. Was `SEARXNG_URL` / `searxng_url`. |
| `searxng_engines` | `google,brave,duckduckgo,google cse` (empty: this); comma-separated names | The upstream engines SearXNG is asked for. Change them to match engines your server enables; a name your server lacks answers nothing. Was `SPEAKRAIL_SEARCH_ENGINES` / `search_engines`. |
| `firecrawl_url` | `http://127.0.0.1:3002` (empty: snippets only); a URL | A self-hosted Firecrawl that reads the top result pages. Set it for page excerpts; empty (or unreachable) returns the snippets alone. Was `SPEAKRAIL_FIRECRAWL_URL` / `firecrawl_url`. |
| `firecrawl_deadline_s` | `2.5`; seconds | The most the page reading may take before the snippets go back. Raise it for slow pages; it delays every search that reads pages. Was `SPEAKRAIL_FIRECRAWL_DEADLINE_S` / `firecrawl_deadline_s`. |
| `budget_s` | `4.0`; seconds (the tool's own 30 s limit is a backstop) | One time budget for the whole search — every pass, the retry and the page reading. Raise it on a slow connection; the reply waits longer. Was `SPEAKRAIL_SEARCH_BUDGET_S` / `search_budget_s`. |
| `demote_min` | `10.0`; minutes | An engine or endpoint that failed is tried last for this long. Raise it to sideline a flaky service longer; a service that has recovered stays demoted until the time is up. Was `SPEAKRAIL_SEARCH_DEMOTE_MIN` / `search_demote_min`. |
| `keyless_vendors` | `parallel,exa,keenable` (empty: this); an order | The keyless endpoints, in the order they are tried (failover, never round-robin). Remove one to skip it; fewer vendors mean fewer fallbacks. Was `SPEAKRAIL_KEYLESS_VENDORS` / `keyless_vendors`. |
| `keyless_timeout_s` | `1.5`; seconds | Each keyless endpoint's own time limit. Raise it for a slow network; one slow vendor can then use the whole budget. Was `SPEAKRAIL_KEYLESS_TIMEOUT_S` / `keyless_timeout_s`. |
| `paid_monthly_max` | `1000`; paid requests a calendar month (UTC), counted in `paid-quota.json` in the plugin's data folder; `0` means never | The most paid requests (Serper and Brave together). Raise it for more paid searches; past it, or with the counter unreadable, the free ring answers. Was none (new: the paid backends' monthly cap). |
| `dig` | `false` | A thin result or a research question also starts one hand-off to dig deeper, in a session that may hand off (at most one a turn, and one per question). With an agent plugin such as `claude_code` enabled, that hand-off is an agent that can read files and run commands, started by a search rather than by you asking for an agent, and fed text that came from web pages. Turn it on only when you want that; research answers are shallower with it off, and it costs time and tokens when on. Was `SPEAKRAIL_SEARCH_DIG` / `search_dig`. |
| `results` | `5`; whole number | How many results the model and the page get. Raise it for broader coverage; more results spend context. Was none (core's fixed `search_results`). |
| `timeout_s` | `2.5`; seconds | Each SearXNG request's time limit. Raise it for a slow SearXNG; a slow server delays the fallback. Was none (core's fixed `search_timeout`). |

The server's `--search` still turns search off for every session (`--search off`), and the page's
search switch still turns it off for its own; a backend name given to `--search` is no longer
read (set `backend` instead).

## Secrets

`SERPER_API_KEY` and `BRAVE_API_KEY`, in `secrets.env` or the environment, used only with
`backend = "serper"` or `"brave"`. The plugin never logs or returns them.

## Privacy

The query goes to the hosts above and into the session log, nowhere else. A dig deeper hands the
question to the session's hand-off, which only a page with the access key has.

The search cache and the questions already dug are kept for the conversation, so a chat reset
starts both anew (Nova's core kept them for the whole session). Engine health is shared by the
whole server.
