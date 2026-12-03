"""Finding what a spoken target means: entity, area or floor, from the registry `Home` builds."""

from __future__ import annotations

import difflib
import re

CONTROL_DOMAINS = {
    "light",
    "switch",
    "fan",
    "climate",
    "media_player",
    "input_boolean",
    "scene",
    "script",
}
# Refused unless the `allow` setting lists the type. A script runs whatever it is wired to (it can
# unlock a lock or open a garage), so it is guarded like the device types it can reach.
GUARDED = {"lock", "alarm_control_panel", "cover", "valve", "script"}
DOM_PRIO = {
    "light": 0,
    "fan": 1,
    "climate": 1,
    "media_player": 1,
    "input_boolean": 2,
    "switch": 2,
    "scene": 3,
    "script": 3,
}

FLOOR_ALIASES = {
    "upstairs": "upper_floor",
    "up stairs": "upper_floor",
    "upper floor": "upper_floor",
    "upper": "upper_floor",
    "second floor": "upper_floor",
    "top floor": "upper_floor",
    "second story": "upper_floor",
    "downstairs": "main_floor",
    "down stairs": "main_floor",
    "main floor": "main_floor",
    "ground floor": "main_floor",
    "first floor": "main_floor",
    "lower floor": "main_floor",
}
DOMAIN_WORDS = {
    "light": "light",
    "lights": "light",
    "lamp": "light",
    "lamps": "light",
    "bulb": "light",
    "bulbs": "light",
    "fan": "fan",
    "fans": "fan",
    "thermostat": "climate",
    "heat": "climate",
    "heating": "climate",
    "heater": "climate",
    "temperature": "climate",
    "climate": "climate",
    "ac": "climate",
    "tv": "media_player",
    "television": "media_player",
    "music": "media_player",
    "speaker": "media_player",
    "speakers": "media_player",
    "media": "media_player",
    "player": "media_player",
    "switch": "switch",
    "switches": "switch",
}
PLURAL_WORDS = {
    "lights",
    "lamps",
    "bulbs",
    "fans",
    "speakers",
    "switches",
    "all",
    "every",
    "everything",
}
SINGULAR_NOUNS = {"light", "lamp", "bulb", "fan", "speaker", "switch", "tv", "thermostat"}
STOP = {
    "the",
    "a",
    "an",
    "my",
    "in",
    "on",
    "of",
    "please",
    "to",
    "is",
    "are",
    "off",
    "turned",
    "at",
    "for",
    "our",
    "that",
    "this",
}
NUMWORDS = {"two": "2", "three": "3", "four": "4", "five": "5", "second": "2", "third": "3"}


def _words(s):
    return [
        w
        for w in re.sub(r"[^a-z0-9 ]", " ", s.lower().replace("_", " ").replace(".", " ")).split()
        if w not in {"the", "a", "my", "in", "on", "please"}
    ]


def _stem(w):
    return w.rstrip("s") if len(w) > 3 and not w.isdigit() else w


def _tok(s):
    return re.sub(r"[^a-z0-9 ]", " ", str(s).lower().replace("_", " ")).split()


class ResolveMixin:
    """The matching half of `Home`; it only reads the registry it is given."""

    @staticmethod
    def name(s):
        return s.get("attributes", {}).get("friendly_name") or s["entity_id"]

    def legacy_match(self, states, query):
        """fuzzy word match over raw states (sensors etc.; home_status fallback)"""
        q = [_stem(w) for w in _words(query) if w not in ("all", "everything")]

        def score(s):
            hay = [_stem(w) for w in _words(self.name(s) + " " + s["entity_id"])]
            hit = sum(
                1
                for w in q
                if w in hay
                or (
                    not w.isdigit()
                    and any(difflib.SequenceMatcher(None, w, h).ratio() > 0.85 for h in hay)
                )
            )
            return hit / max(len(q), 1)

        scored = sorted(((score(s), s) for s in states), key=lambda x: -x[0])
        if not scored or scored[0][0] < 0.6:
            return []
        return [s for sc, s in scored if sc == scored[0][0]][:3]

    # ---- resolving a spoken target
    @staticmethod
    def parse_query(query, which=""):
        q = " " + " ".join(_tok(query)) + " "
        pat = r" (?:just|only|any) one | one of | a single | single "
        one = bool(re.search(pat, q)) or str(which or "").lower().strip() in ("one", "single", "1")
        q = re.sub(pat, " ", q)
        floor = None
        for alias in sorted(FLOOR_ALIASES, key=len, reverse=True):
            if f" {alias} " in q:
                floor = FLOOR_ALIASES[alias]
                q = q.replace(f" {alias} ", " ")
                break
        toks = [NUMWORDS.get(t, t) for t in q.split()]
        domain = next((DOMAIN_WORDS[t] for t in toks if t in DOMAIN_WORDS), None)
        plural = any(t in PLURAL_WORDS for t in toks)
        full = [t for t in toks if t not in STOP]
        words = [t for t in full if t not in DOMAIN_WORDS and t not in PLURAL_WORDS]
        return {
            "words": words,
            "full": full,
            "domain": domain,
            "plural": plural,
            "singular": any(t in SINGULAR_NOUNS for t in toks) and not plural,
            "one": one,
            "floor": floor,
            "digits": [t for t in words if t.isdigit()],
        }

    @staticmethod
    def _pool(reg, domains, q):
        """'X Power Switch' mirrors of lights only when the user said switch/power"""
        asked = "switch" in q["full"] or "power" in q["full"]
        return [
            e
            for e in reg["entities"].values()
            if e["dom"] in domains
            and not (
                e["dom"] == "switch" and e["name"].lower().endswith("power switch") and not asked
            )
        ]

    def resolve(self, reg, query, which="", domains=None):
        """-> {ents, label, one} | {ambiguous: [names]} | {error}"""
        q = self.parse_query(query, which)
        allowed = set(domains or CONTROL_DOMAINS | GUARDED)
        dom = {q["domain"]} & allowed if q["domain"] else None
        if q["domain"] and not dom:
            return {"error": f"can't control {q['domain']} devices"}
        area_domains = dom or ({"light"} & allowed)
        found, label, area_empty = self._match_exact(reg, q, allowed, dom), None, None
        if found:
            label = "exact"
        # 2. area / floor (not for a numbered device: that is a specific one)
        if not found and not q["digits"] and (q["floor"] or q["words"] or q["domain"]):
            pool = self._pool(reg, area_domains, q)
            if q["floor"]:
                out = self._match_floor(reg, q, pool)
            elif not q["words"]:  # 'all the lights', 'thermostat'
                out = (pool, "all", None)
            else:
                out = self._match_room(reg, q, pool)
            if isinstance(out, dict):
                return out
            found, label, area_empty = out
        if not found and q["words"]:
            found, label = self._match_fuzzy(reg, q, dom or allowed)
        if not found:
            return self._not_found(q, query, area_empty, area_domains)
        return self._settle(found, label, q)

    @staticmethod
    def _match_exact(reg, q, allowed, dom):
        """1. exact friendly name / entity id (the name may or may not include 'light')"""
        if not q["full"] or q["floor"]:
            return []
        key = " ".join(q["words"])
        fullkey = " ".join(q["full"])
        found = []
        for e in reg["entities"].values():
            if e["dom"] not in allowed or (dom and e["dom"] not in dom):
                continue
            nm = " ".join(t for t in _tok(e["name"]) if t not in STOP)
            if (
                fullkey == nm
                or q["full"] == _tok(e["eid"])
                or (key and key == nm and q["domain"] == e["dom"])
                or fullkey == " ".join(_tok(e["eid"].split(".", 1)[1]))
            ):
                found.append(e)
        return found

    @staticmethod
    def _match_floor(reg, q, pool):
        """-> (found, label, area_empty) | {error}"""
        fl = q["floor"]
        fname = reg["floors"].get(fl, fl.replace("_", " "))
        fareas = {a["name"] for a in reg["areas"].values() if a["floor"] == fl}
        if not fareas:
            return {
                "error": "floors aren't set up in Home Assistant yet: "
                f"no rooms are assigned to the {fname}"
            }
        found = [e for e in pool if e["area"] in fareas]
        if q["words"]:
            found = [e for e in found if all(w in _tok(e["area"]) for w in q["words"])] or found
        if found:
            return found, f"floor {fname} (rooms: {', '.join(sorted(fareas))})", None
        return found, None, f"the {fname}"

    @staticmethod
    def _match_room(reg, q, pool):
        """-> (found, label, area_empty) | {ambiguous}"""
        words, key = q["words"], " ".join(q["words"])

        def inroom(names):
            return [e for e in pool if e["area"] in names]

        aexact = [a["name"] for a in reg["areas"].values() if " ".join(_tok(a["name"])) == key]
        if aexact and inroom(aexact):
            return inroom(aexact), "area " + aexact[0], None
        apart = list(
            dict.fromkeys(
                a["name"] for a in reg["areas"].values() if all(w in _tok(a["name"]) for w in words)
            )
        )
        live = [n for n in apart if inroom([n])]
        if len(live) > 1:
            return {"ambiguous": live, "kind": "rooms"}
        if live:
            return inroom(live), "area " + live[0], None
        return [], None, (aexact or apart)[0] if aexact or apart else None

    def _match_fuzzy(self, reg, q, domains):
        """3. fuzzy words -> (found, label)"""
        words = q["words"]
        pool = self._pool(reg, domains, q)

        def score(e):
            hay = {_stem(t) for t in _tok(e["name"])}
            if q["digits"] and not all(d in hay for d in q["digits"]):
                return 0.0
            hit = sum(
                1
                for w in words
                if _stem(w) in hay
                or (
                    not w.isdigit()
                    and len(w) > 3
                    and any(difflib.SequenceMatcher(None, _stem(w), h).ratio() > 0.85 for h in hay)
                )
            )
            return hit / len(words)

        scored = sorted(
            ((score(e), e) for e in pool), key=lambda x: (-x[0], DOM_PRIO.get(x[1]["dom"], 9))
        )
        if scored and scored[0][0] >= 0.6:
            return [e for sc, e in scored if sc == scored[0][0]], "fuzzy"
        return [], None

    @staticmethod
    def _not_found(q, query, area_empty, area_domains):
        if area_empty:
            kind = "lights" if area_domains == {"light"} else "devices"
            return {"error": f"no {kind} found in {area_empty}"}
        return {
            "error": f"no {q['domain'].replace('_', ' ')} matching {query}"
            if q["domain"]
            else f"no device called {query}"
        }

    @staticmethod
    def _settle(found, label, q):
        """what the match means for the caller: one bulb, a clash to ask about, or the targets"""
        if q["one"]:
            return {"ents": found, "label": label, "one": True}
        ids = {e["eid"] for e in found}
        found = [
            e for e in found if not (e["group"] and e["group"] in ids)
        ]  # never double-control a group's members
        if len(found) > 1 and (q["singular"] or label == "fuzzy") and not q["plural"]:
            return {"ambiguous": [e["name"] for e in found], "kind": "devices"}
        return {"ents": found, "label": label, "one": False}

    @staticmethod
    def _unavail(reg, e):
        """unavailable itself, or a light group whose members are all unavailable"""
        if e["state"] in ("unavailable", "unknown") and e["dom"] not in ("scene", "script"):
            return True
        return bool(e["members"]) and all(
            reg["entities"][m]["state"] == "unavailable" for m in e["members"]
        )

    @staticmethod
    def say(s):
        a, st = s.get("attributes", {}), s["state"]
        d = s["entity_id"].split(".")[0]
        det = {}
        if d == "light" and st == "on" and a.get("brightness") is not None:
            det["brightness_pct"] = round(a["brightness"] / 2.55)
        if d == "climate":
            det.update(
                {
                    k: a[k]
                    for k in ("current_temperature", "temperature", "hvac_action")
                    if a.get(k) is not None
                }
            )
        if d == "media_player" and a.get("media_title"):
            det["playing"] = a["media_title"]
        if a.get("unit_of_measurement"):
            st = f"{st} {a['unit_of_measurement']}"
        return {"name": ResolveMixin.name(s), "state": st, **({"details": det} if det else {})}
