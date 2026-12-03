# Places plugin

Before enabling places, if you used places before it was a plugin:

1. Move `google-quota.json` and `geo-cache.json`, with the assistant stopped, from the home folder
   (`~/.nova` unless `NOVA_HOME` says otherwise) into the plugin's data folder
   (`plugin_data/places/` by default). The plugin never reads, moves or deletes the old files.
   `google-quota.json` holds this month's count of Google requests: a counter left behind
   restarts at zero, and the month's free caps could be passed.
2. Enable places (see Settings below).

Finds nearby businesses ("the closest pharmacy", "is the ramen place open") and plans trips around
the home by transit, walking, driving or cycling ("how do I get to Clifton Suspension Bridge"),
with one tool, `get_around`. It is off until you switch it on.

## What it contacts

When the tool is used: the OpenStreetMap services below, and with `GOOGLE_MAPS_API_KEY` set the
two Google hosts. The manifest lists the same hosts.

| Host | For |
| --- | --- |
| `overpass-api.de`, `overpass.kumi.systems`, `overpass.private.coffee`, `maps.mail.ru` | Places near a point (Overpass mirrors, raced: the first answer wins) |
| `nominatim.openstreetmap.org`, `photon.komoot.io` | Turning a name or an address into a point |
| `router.project-osrm.org`, `routing.openstreetmap.de` | Driving, walking and cycling routes |
| the `transitous_url` server (`api.transitous.org`) | Public transport trips |
| `places.googleapis.com` | With a key: place search and destination lookup (Places API (New) Text Search) |
| `mapstools.googleapis.com` | With a key: "vibe" place search and driving with live traffic |

Google bills these. The plugin counts every Google request in `google-quota.json` in its data
folder before sending it, refunds it only when Google answers with an HTTP error, and stops at
90 % of each monthly free cap; past that, or when the counter cannot be read or written, the
OpenStreetMap services answer instead.

The home's address and point are private: neither is ever logged, returned to the model or passed
to a child process, and the drawer hides them in the tool events it shows.

## Settings

In `<home>/nova.toml` under `[plugins.places]` (the home is `~/.nova` unless `NOVA_HOME` says
otherwise); each key can also be set with `NOVA_PLUGIN_PLACES_<KEY>` (upper case), which wins over
the file. The plugin is off until you set `enabled = true`.

```toml
[plugins.places]
enabled = true
home_address = ""
```

| Setting | Default and values | What it does, when to change it, and the trade-off |
| --- | --- | --- |
| `home_address` | `""`; a street address | The home's street address, geocoded once in the background at start and cached in `geo-cache.json` in the data folder, keyed by a hash. Set it so "near me" works; it is private, never logged or shown to the model, and a wrong address puts every result in the wrong place. |
| `home_lat`, `home_lon` | `""`; decimal degrees as text, both or neither | The home's point, used when no plugin fills the `home_position` slot. Set them when you know the coordinates; the plugin is not loaded when they are not a point on the globe. A wrong point steers geocoding and every distance. |
| `transitous_url` | `https://api.transitous.org`; a URL | The Transitous server for public-transport trips. Change it for your own server; an unreachable one leaves transit trips unanswered. |
| `transit_walk_max_km` | `1.5`; kilometres | With no mode asked, a destination farther than this is a transit trip, a nearer one a walk. Raise it to walk more; too high suggests long walks, too low sends short hops by transit. |

With `home_address` set, the home is that address, geocoded; the point the `home_position` slot
gives (the `home_assistant` plugin fills it), else `home_lat` / `home_lon`, only steers the
geocoding toward the right town, and is the home while the address cannot be placed. Without
`home_address`, the home is the slot's point, else `home_lat` / `home_lon`.

These replace the variables `HOME_ADDRESS`, `HOME_LAT`, `HOME_LON`, `TRANSITOUS_URL` and
`TRANSIT_WALK_MAX_KM`; Nova names any that is still set when it starts, and any old
`google-quota.json` or `geo-cache.json` still in the home.

## Secrets

`GOOGLE_MAPS_API_KEY` in `secrets.env`: optional. Without it only the OpenStreetMap services are
used.
