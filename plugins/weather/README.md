# Weather plugin

Current weather and a short forecast, from [Open-Meteo](https://open-meteo.com/): free, anonymous
and with no key. One tool, `weather`, answers "what is the weather", "will it rain this afternoon",
"what about tomorrow" and "what is the week looking like". It also takes a city, so "weather in
Berlin" works even when the configured place is somewhere else.

It is off until you switch it on. Open-Meteo needs to know where you are, so set a place first (see
[Settings](#settings)); with no place set here, it uses the assistant's `home_city` (by default
`London`, see [docs/configuration.md](../../docs/configuration.md#assistant-home_city--home_city)).
With neither set, the tool asks you to set one instead of guessing.

## What it contacts

Only when the tool is used, and only these two hosts. The manifest lists the same two.

| Host | For |
| --- | --- |
| `api.open-meteo.com (forecast)` | The current weather and the forecast |
| `geocoding-api.open-meteo.com (place names)` | Turning a city name into a point, once per name |

Open-Meteo's free service is for non-commercial use and fewer than 10,000 requests a day. No key is
sent, no conversation text leaves this machine, and nothing is sent while the plugin is idle.

## Where the place comes from

1. `latitude` and `longitude`, when both are set: exact points, no lookup at all.
2. Else `location`: a city name, looked up once and kept in `geocode.json` in the plugin's data
   folder (`plugin_data/weather/` under the Nova home). The lookup runs in the background at start,
   so the first question does not wait for it.
3. Else the assistant's `home_city`: the same lookup, so the weather follows the home city until you
   set a place here.
4. Nothing (no `location` and no `home_city`): the tool says no place is set and tells the user how
   to set one.

A city named in the question is looked up the same way and cached too, so asking twice about the
same city costs one geocoding request.

## Settings

Set them in `<home>/nova.toml` under `[plugins.weather]` (the home is `~/.nova` unless `NOVA_HOME`
says otherwise). Each key can also be set with `NOVA_PLUGIN_WEATHER_<KEY>` (upper case), which wins
over the file. There is no drawer control. The plugin is off until the table has `enabled = true`.

```toml
[plugins.weather]
enabled = true
location = "Berlin"
units = "metric"
```

### `location`

**Where to set it:** `[plugins.weather] location`, or `NOVA_PLUGIN_WEATHER_LOCATION`.

**What it does:** the city the weather is for. Nova looks the name up once, remembers the point, and
speaks the city's name back.

**Default and values:** `""` (no place of its own: the assistant's `home_city` is used); a city name,
optionally followed by a comma and the country or state when there are several places with that
name, such as `Berlin, Germany` or `Springfield, Illinois`.

**When to change it:** Nova gives the weather for a different city than the one you live in, or
says no place is set. Set it to your city.

**Trade-off:** a name with several matches takes Open-Meteo's first and largest match; add the
country after a comma to be sure. A wrong name makes every answer wrong until you change it.

```toml
location = "Berlin"
```

### `latitude`, `longitude`

**Where to set them:** `[plugins.weather] latitude` and `longitude`, or
`NOVA_PLUGIN_WEATHER_LATITUDE` and `NOVA_PLUGIN_WEATHER_LONGITUDE`.

**What it does:** an exact point, in decimal degrees, used instead of `location`. Set both or
neither; with both, no place-name lookup happens. **Advanced: most people set `location` instead.**

**Default and values:** `""` for each; `latitude` from -90 to 90 and `longitude` from -180 to 180,
as text. The plugin is not loaded when only one is set or either is not a number or out of range.

**When to change them:** you know your coordinates and want no geocoding request, or your place
name is ambiguous.

**Trade-off:** the spoken report has no city name (it says "at your location" in the result), and a
point in the wrong place gives the weather for that wrong place.

```toml
latitude = "52.52"
longitude = "13.41"
```

### `units`

**Where to set it:** `[plugins.weather] units`, or `NOVA_PLUGIN_WEATHER_UNITS`.

**What it does:** picks the numbers Open-Meteo returns and Nova speaks. `metric` is degrees Celsius;
`imperial` is degrees Fahrenheit. Both are spoken as "degrees", never with a symbol.

**Default and values:** `metric`; `metric` or `imperial`. Anything else skips the plugin with
`units must be metric or imperial`.

**When to change it:** you think in Fahrenheit. Set `imperial`.

**Trade-off:** the numbers change, so an old saved habit of "5 degrees" means something else after
the switch.

```toml
units = "imperial"
```

### `days`

**Where to set it:** `[plugins.weather] days`, or `NOVA_PLUGIN_WEATHER_DAYS`.

**What it does:** how many days a "what is the week looking like" answer covers, today included.

**Default and values:** `3`; a whole number from 1 to 7. A day count above 7 is refused; a request
always asks for at least today and tomorrow so "tomorrow" can answer.

**When to change it:** you want a longer or shorter weekly summary. Raise it for more days.

**Trade-off:** each extra day adds words to a spoken answer that should stay to one or two
sentences; a long list is harder to follow aloud.

```toml
days = 5
```

### `timeout_s`

**Where to set it:** `[plugins.weather] timeout_s`, or `NOVA_PLUGIN_WEATHER_TIMEOUT_S`.

**What it does:** the longest one Open-Meteo request may take before Nova gives up and says the
weather is unavailable. **Advanced: most people never need this.**

**Default and values:** `5.0` seconds; from 1 to 10 seconds. Write it as a decimal (`5.0`).

**When to change it:** your connection is slow and Nova often says the weather is unavailable.
Raise it a little.

**Trade-off:** a higher limit makes a failing lookup keep you waiting longer before the apology.

```toml
timeout_s = 8.0
```

## What it says

Answers are one or two sentences, with rounded numbers and no symbols. For example:

- "It is 5 degrees and overcast in Berlin. Today: light rain, 2 to 7 degrees, with a 70 percent
  chance of rain."
- "It is 5 degrees and overcast in Berlin. Tomorrow: overcast, 2 to 8 degrees, with a 60 percent
  chance of rain."
- "It is 5 degrees and overcast in Berlin. This afternoon: a 70 percent chance of rain, around 6
  degrees."
- "It is 5 degrees and overcast in Berlin. Light rain today, overcast tomorrow and clear on
  Saturday, with highs 5 to 8 degrees."

If Open-Meteo does not answer, the tool returns a fixed apology instead of an error, and the
details go only to the log.

## Troubleshooting by symptom

| Symptom | What to look at |
| --- | --- |
| Nova asks for a weather location | Set [`location`](#location), or [`latitude` and `longitude`](#latitude-longitude), or the assistant's `home_city` |
| The weather is for the wrong city | [`location`](#location); add the country after a comma |
| The numbers are in the wrong units | [`units`](#units) |
| "The weather is unavailable" often | [`timeout_s`](#timeout_s) |
