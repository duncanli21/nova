"""amd-port: Home Assistant tools over its REST API (the url setting and the secret HA_TOKEN, a
long-lived access token).

home_status reads states, home_control calls services and then re-reads the states: the result
says what is actually on/off now, never just "sent". Devices are resolved (resolve.py) against a
cached registry (entity, name, area, floor, light-group members; 60 s, from POST /api/template):
exact friendly name / entity id first, then area or floor (filtered by the domain word:
light/lamp, fan, thermostat, tv...), then fuzzy words. Plural asks use light groups (no double
control of their members), 'just one' picks one real bulb, an ambiguous singular ask returns
{ambiguous:[...]} and does nothing (control.py). Unavailable
entities are reported, never as done. Locks, alarms, covers, valves and scripts are refused unless
the allow setting lists their domain. Floors come from HA (area -> floor) plus the area_floors
setting
['Main Bedroom=upper_floor', 'Office=upper_floor'] (overrides). Also the to-do tools: list_add /
todo_add / todo_list / todo_done on HA to-do lists; timed items also go to reminders.py when the
reminders setting is on."""

from __future__ import annotations

import difflib
import re
import time

from speakrail.plugin_api.when import parse_due, say_due, say_due_str

from .client import SERVICE_TIMEOUT_S, STATES_TIMEOUT_S, TEMPLATE_TIMEOUT_S, status_of
from .control import ControlMixin
from .resolve import (
    CONTROL_DOMAINS,
    FLOOR_ALIASES,
    GUARDED,
    STOP,
    ResolveMixin,
    _stem,
    _tok,
)

STATUS_TOOL, CONTROL_TOOL = "home_status", "home_control"
TODO_LIST_TOOL, TODO_DONE_TOOL = "todo_list", "todo_done"
STATUS_SPEC = {
    "domain": "smart_home",
    "mode": "sync",
    "args": {"device?": "string", "area?": "string"},
    "arg_descriptions": {
        "device": "what the user named, e.g. 'living room lamp', 'thermostat', 'router'; "
        "empty = a short summary of which lights are on, by room",
        "area": "a room or floor, e.g. 'kitchen', 'upstairs', 'main bedroom'",
    },
    "returns": "{on: [names], off: [names], unavailable: [names]} for a room/floor, {matches: "
    "[{name, state}]} for a device, "
    "{lights_on: {room: [names]}} for the summary, or {error}",
    "description": "Read the user's smart home (Home Assistant): whether lights and switches are "
    "on, in which room or "
    "floor, temperatures, the thermostat, media players. Use it for 'is the porch light on', 'are "
    "the "
    "lights off upstairs', 'what's on in the house', 'how warm is it inside'. Answer from the "
    "result.",
}
CONTROL_SPEC = {
    "domain": "smart_home",
    "mode": "sync",
    "args": {"device": "string", "action": "string", "value?": "number", "which?": "string"},
    "arg_descriptions": {
        "device": "what the user named: a device ('desk lamp'), a room ('kitchen lights', 'main "
        "bedroom'), "
        "or a floor ('lights upstairs')",
        "action": "one of: on, off, toggle, brightness (value 0-100 %), temperature (value in "
        "degrees), "
        "play, pause, volume (value 0-100 %)",
        "value": "the number for brightness, temperature or volume",
        "which": "'one' when the user wants just one bulb of a room or group, e.g. 'turn on just "
        "one of the "
        "bedroom lights'",
    },
    "returns": "{changed: [names], now: {name: state}, unavailable: [names]} or {ambiguous: "
    "[names]} or {error}",
    "description": "Control the user's smart home (Home Assistant): lights, fans, the thermostat "
    "and media players, by "
    "device, room or floor. Use it for 'turn off the kitchen lights', 'lights off upstairs', 'dim "
    "the lamp "
    "to 30 percent', 'set the heat to 70'. The result lists what is really on or off afterwards: "
    "say only "
    "what it says. If it returns ambiguous, ask the user which one.",
}
TODO_LIST_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {"list?": "string"},
    "arg_descriptions": {
        "list": "which list: shopping, reminders, to-do; empty = the to-do list and reminders"
    },
    "returns": "{list, items: [text], count} or {lists: {name: [text]}}",
    "description": "Read the user's open to-do, reminder or shopping-list items. Use it for "
    "'what's on my to-do list', "
    "'what's on the shopping list', 'what are my reminders'.",
}
TODO_DONE_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {"item": "string", "list?": "string"},
    "arg_descriptions": {
        "item": "the item to tick off, as the user said it",
        "list": "which list, if the user named one",
    },
    "returns": "{done: item, list} or {error}",
    "description": "Mark an open to-do, reminder or shopping-list item as done / bought / checked "
    "off.",
}
SKIP_DOMAINS = {
    "update",
    "device_tracker",
    "zone",
    "persistent_notification",
    "automation",
    "sun",
    "event",
    "tts",
    "conversation",
    "stt",
    "wake_word",
    "assist_satellite",
    "button",
    "number",
    "select",
    "image",
    "todo",
}
# todo_done reads at most this many lists to find the item, so its time limit can be worked out.
MAX_LISTS_READ = 8


def area_floor_problem(items) -> str:
    """the first `area_floors` item that is not `Room=floor`, as the user wrote it; "" if all are"""
    return next((str(i) for i in items if "=" not in str(i)), "")


class Home(ResolveMixin, ControlMixin):
    def __init__(self, client, allow=(), area_floors=(), reminders=None):
        """`reminders` is the store a timed to-do is also kept in, or None when reminders are off"""
        self.client, self.reminders = client, reminders
        self.allow = {d.strip() for d in allow if d.strip()}
        self.env_floors = {}
        for part in area_floors:
            if "=" in part:
                a, f = part.split("=", 1)
                f = f.strip().lower()
                self.env_floors[a.strip().lower()] = FLOOR_ALIASES.get(f, f.replace(" ", "_"))
        self._states, self._t = [], 0.0
        self._reg, self._reg_t = None, 0.0

    # ---- data
    async def states(self, http, fresh=False, raw=False):
        if fresh or time.monotonic() - self._t > 5:
            self._states = await self.client.get_json(
                "/api/states", http=http, timeout=STATES_TIMEOUT_S
            )
            self._t = time.monotonic()
        return (
            self._states
            if raw
            else [s for s in self._states if s["entity_id"].split(".")[0] not in SKIP_DOMAINS]
        )

    _TPL = (
        "{% set ns=namespace(e=[]) %}{% for s in states if s.domain in "
        + repr(sorted(CONTROL_DOMAINS | GUARDED))
        + " %}{% set ns.e = ns.e + [[s.entity_id, area_id(s.entity_id)]] %}{% endfor %}"
        "{% set ar=namespace(a=[]) %}{% for a in areas() %}{% set ar.a = ar.a + [[a, "
        "area_name(a), floor_id(a)]] %}{% endfor %}"
        "{% set fl=namespace(f=[]) %}{% for f in floors() %}{% set fl.f = fl.f + [[f, "
        "floor_name(f)]] %}{% endfor %}"
        "{{ {'e': ns.e, 'areas': ar.a, 'floors': fl.f}|tojson }}"
    )

    async def registry(self, http, fresh=False):
        """{entities: {eid: dict}, areas: {id: {name, floor}}, floors: {id: name}}; areas cached
        60 s, states 5 s (fresh: now)"""
        sts = {s["entity_id"]: s for s in await self.states(http, fresh=fresh, raw=True)}
        if self._reg is None or time.monotonic() - self._reg_t > 60:
            d = await self.client.render_template(self._TPL, http=http, timeout=TEMPLATE_TIMEOUT_S)
            areas = {a: {"name": n, "floor": f} for a, n, f in d["areas"]}
            for a in areas.values():  # the area_floors setting overrides / fills floors
                if a["name"].lower() in self.env_floors:
                    a["floor"] = self.env_floors[a["name"].lower()]
            self._reg = {
                "areas": areas,
                "floors": {f: n for f, n in d["floors"]},
                "ent_area": dict(d["e"]),
            }
            self._reg_t = time.monotonic()
        R = self._reg
        ents = {}
        for eid, aid in R["ent_area"].items():
            s = sts.get(eid)
            if not s:
                continue
            a = R["areas"].get(aid) if aid else None
            ents[eid] = {
                "eid": eid,
                "dom": eid.split(".")[0],
                "name": self.name(s),
                "state": s["state"],
                "attrs": s.get("attributes", {}),
                "area": a["name"] if a else None,
                "floor": a["floor"] if a else None,
                "members": [],
                "group": None,
            }
        for e in list(ents.values()):  # light groups: members inherit the group's area
            mem = (
                [
                    m
                    for m in (e["attrs"].get("entity_id") or [])
                    if isinstance(m, str) and m.startswith("light.")
                ]
                if e["dom"] == "light"
                else []
            )
            e["members"] = [m for m in mem if m in ents]
            for m in e["members"]:
                ents[m]["group"] = e["eid"]
                if ents[m]["area"] is None:
                    ents[m]["area"], ents[m]["floor"] = e["area"], e["floor"]
        return {"entities": ents, "areas": R["areas"], "floors": R["floors"]}

    # ---- tools
    async def status(self, http, device="", area=""):
        reg = await self.registry(http, fresh=True)
        query = f"{device or ''} {area or ''}".strip()
        ents = reg["entities"]
        if not query:  # lights on, by room (groups stand for their members)
            by_area, unav = {}, 0
            for e in ents.values():
                if e["dom"] != "light":
                    continue
                if e["state"] == "on" and (e["members"] or not e["group"]):
                    by_area.setdefault(e["area"] or "no room", []).append(e["name"])
                elif e["state"] == "unavailable" and not e["group"]:
                    unav += 1
            other = [
                e["name"]
                for e in ents.values()
                if e["dom"] in ("fan", "media_player") and e["state"] in ("on", "playing")
            ]
            return {
                "lights_on": by_area,
                "rooms_with_lights_on": len(by_area),
                **({"also_on": other} if other else {}),
                **({"unavailable_lights": unav} if unav else {}),
            }
        res = self.resolve(reg, query)
        if "ents" not in res:
            if res.get("error", "").startswith("floors aren't") or "ambiguous" in res:
                return res
            m = self.legacy_match(await self.states(http), query)  # sensors, temperatures...
            return {"matches": [self.say(s) for s in m]} if m else res
        found = res["ents"]
        if res["one"]:
            ids = {x["eid"] for x in found}
            found = [e for e in found if not (e["group"] and e["group"] in ids)]
        if len(found) > 1 or res["label"].split(" ")[0] in ("area", "floor", "all"):
            un = [e["name"] for e in found if self._unavail(reg, e)]
            on = [
                e["name"] for e in found if e["state"] in ("on", "playing") and e["name"] not in un
            ]
            off = [
                e["name"]
                for e in found
                if e["state"] not in ("on", "playing") and e["name"] not in un
            ]
            return {
                "scope": res["label"],
                "on": on,
                "off": off,
                **({"unavailable": un} if un else {}),
            }
        out = [
            self.say({"entity_id": e["eid"], "state": e["state"], "attributes": e["attrs"]})
            for e in found
        ]
        for o, e in zip(out, found, strict=True):
            if self._unavail(reg, e):
                o["state"] = "unavailable"
        return {"matches": out}

    # ---- to-do lists
    LIST_ALIASES = {
        "shopping": "Shopping list",
        "shop": "Shopping list",
        "grocery": "Shopping list",
        "groceries": "Shopping list",
        "reminders": "Reminders",
        "reminder": "Reminders",
        "todo": "To-do",
        "to do": "To-do",
        "tasks": "To-do",
        "task": "To-do",
        "chores": "To-do",
    }

    async def todo_lists(self, http):
        return {
            s["entity_id"]: self.name(s)
            for s in await self.states(http, raw=True)
            if s["entity_id"].startswith("todo.")
        }

    def pick_list(self, lists, name):
        """-> (entity_id, matched); an unknown list name falls back to To-do with matched False"""
        by = {v.lower(): k for k, v in lists.items()}
        todo = by.get("to-do") or next(iter(lists), None)
        n = re.sub(r"\b(list|my|the)\b", "", " ".join(_tok(name or ""))).strip()
        if not n:
            return todo, True
        for v, k in by.items():
            if n in (" ".join(_tok(v)), " ".join(_tok(v)).removesuffix(" list")):
                return k, True
        for al, target in self.LIST_ALIASES.items():
            if al in n and target.lower() in by and (al == n or al in n.split()):
                return by[target.lower()], True
        return todo, False

    async def _svc(self, http, domain, svc, data, response=False):
        status, body = await self.client.call_service(
            domain, svc, data, http=http, timeout=SERVICE_TIMEOUT_S, response=response
        )
        if status >= 300:
            raise RuntimeError(f"{domain}.{svc} -> HTTP {status}")
        return body

    async def open_items(self, http, entity):
        r = await self._svc(
            http,
            "todo",
            "get_items",
            {"entity_id": entity, "status": ["needs_action"]},
            response=True,
        )
        return ((r or {}).get("service_response") or {}).get(entity, {}).get("items", [])

    async def _count_into(self, out, http, entity):
        """Add the open count after an add that went through. The add is done, so a read that
        fails or times out only leaves the count out: reporting it as a failure would make core
        save the item again in its own list."""
        try:
            out["count"] = len(await self.open_items(http, entity))
        except Exception as e:  # noqa: BLE001
            self.client.log.warning(
                "count after an add failed: %s%s", type(e).__name__, status_of(e)
            )

    async def list_add(self, http, list_name, item):
        item = str(item).strip()
        if not item:
            return {"error": "nothing to add"}
        lists = await self.todo_lists(http)
        if not lists:
            return {"error": "no to-do lists in Home Assistant"}
        ent, matched = self.pick_list(lists, list_name)
        text = item if matched else f"{str(list_name).strip()}: {item}"
        await self._svc(http, "todo", "add_item", {"entity_id": ent, "item": text})
        out = {"list": lists[ent], "added": text}
        await self._count_into(out, http, ent)
        return out

    async def todo_add(self, http, text, due="", list_name=""):
        text = str(text).strip()
        if not text:
            return {"error": "nothing to add"}
        lists = await self.todo_lists(http)
        if not lists:
            return {"error": "no to-do lists in Home Assistant"}
        by = {v.lower(): k for k, v in lists.items()}
        due = str(due or "").strip()
        dt, has_time, err = parse_due(due) if due else (None, False, None)
        if err == "past":
            return {"error": f"that time has already passed ({due})"}
        data = {"item": text}
        if dt is not None and has_time:
            ent = by.get("reminders") or by.get("to-do") or next(iter(lists))
            data["due_datetime"] = dt.strftime("%Y-%m-%d %H:%M:%S")
        else:
            ent = by.get("to-do") or next(iter(lists))
            if dt is not None:
                data["due_date"] = dt.strftime("%Y-%m-%d")
            elif due:
                data["description"] = f"due: {due}"
        if list_name:  # amd-port: an explicit list wins (fuzzy on list names)
            m = difflib.get_close_matches(str(list_name).lower().strip(), list(by), n=1, cutoff=0.5)
            if m:
                ent = by[m[0]]
        data["entity_id"] = ent
        await self._svc(http, "todo", "add_item", data)
        out = {"ok": True, "list": lists[ent], "added": text}
        await self._count_into(out, http, ent)
        if dt is not None:
            out["due"] = say_due(dt, has_time)
        elif due:
            out["due_note"] = f"couldn't read '{due}' as a date; saved it in the notes"
        if dt is not None and has_time and self.reminders is not None:
            self.reminders.add(text, dt, ent)
            out["reminder"] = "will notify your phone and tell you aloud"
        return out

    async def add_todo(self, http, text, due="", list_name=""):
        """the built-in todo_add tool's choice: a named list that is not the to-do list gets a
        plain item (or a timed one)"""
        if list_name and "todo" not in str(list_name).lower().replace("-", "").replace(" ", ""):
            if not due:
                return await self.list_add(http, str(list_name), str(text))
            return await self.todo_add(http, str(text), due, str(list_name))
        return await self.todo_add(http, str(text), due)

    async def todo_list(self, http, list_name=""):
        lists = await self.todo_lists(http)
        if not lists:
            return {"error": "no to-do lists in Home Assistant"}

        def fmt(i):
            return i["summary"] + (f" (due {say_due_str(i['due'])})" if i.get("due") else "")

        if str(list_name or "").strip():
            ent, matched = self.pick_list(lists, list_name)
            if not matched:
                return {"error": f"no list called {list_name}", "lists": list(lists.values())}
            items = await self.open_items(http, ent)
            return {"list": lists[ent], "items": [fmt(i) for i in items[:12]], "count": len(items)}
        by = {v.lower(): k for k, v in lists.items()}
        out, n = {}, 0
        for nm in ("to-do", "reminders"):
            if nm in by:
                items = await self.open_items(http, by[nm])
                out[lists[by[nm]]] = [fmt(i) for i in items[: max(0, 12 - n)]]
                n += len(items)
        return {"lists": out, "count": n}

    async def _matching_items(self, http, ents, item):
        """-> [(score, list entity, open item)] for the items on those lists like `item`"""
        q = [_stem(w) for w in _tok(item) if w not in STOP]
        best = []
        for ent in ents:
            for it in await self.open_items(http, ent):
                hay = [_stem(w) for w in _tok(it["summary"])]
                if _tok(it["summary"]) == _tok(item):
                    sc = 2.0
                else:
                    sc = sum(1 for w in q if w in hay) / max(len(q), 1) if q else 0
                if sc >= 0.6:
                    best.append((sc, ent, it))
        return best

    async def todo_done(self, http, item, list_name=""):
        lists = await self.todo_lists(http)
        if not lists:
            return {"error": "no to-do lists in Home Assistant"}
        ents = list(lists)[:MAX_LISTS_READ]
        named = False
        if str(list_name or "").strip():
            ent, matched = self.pick_list(lists, list_name)
            if matched:
                ents, named = [ent], True
        best = await self._matching_items(http, ents, item)
        if not best:
            if len(ents) < len(lists) and not named:
                # Not finding it is not saying it is not there: it may be on a list not read.
                return {
                    "error": f"no open item like '{item}' in the first {len(ents)} of "
                    f"{len(lists)} lists; say which list it is on"
                }
            return {"error": f"no open item like '{item}'"}
        best.sort(key=lambda x: -x[0])
        top = [b for b in best if b[0] == best[0][0]]
        if len(top) > 1:
            return {"ambiguous": [f"{lists[e]}: {i['summary']}" for _, e, i in top[:5]]}
        _, ent, it = top[0]
        await self._svc(
            http,
            "todo",
            "update_item",
            {"entity_id": ent, "item": it.get("uid") or it["summary"], "status": "completed"},
        )
        try:
            still_open = any(
                i.get("uid") == it.get("uid") for i in await self.open_items(http, ent)
            )
        except Exception as e:  # noqa: BLE001 -- the update went through; this read only checks it
            self.client.log.warning(
                "check after a tick-off failed: %s%s", type(e).__name__, status_of(e)
            )
            still_open = False
        if still_open:
            return {"error": f"couldn't tick off {it['summary']}"}
        if self.reminders is not None:
            try:
                self.reminders.cancel(it["summary"])
            except Exception as e:  # noqa: BLE001 -- the item is done in HA either way
                self.client.log.warning(
                    "could not cancel the local reminder for an item: %s", type(e).__name__
                )
        return {"done": it["summary"], "list": lists[ent]}
