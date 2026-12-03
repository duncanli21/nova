"""Switching devices and then reading back what they ended up as."""

from __future__ import annotations

import asyncio

from .client import CONTROL_TIMEOUT_S
from .resolve import GUARDED

# Home Assistant takes a moment to show a changed state; the result must report what is on
# afterwards.
SETTLE_S = 0.7
# home_control acts on at most this many devices in one call.
MAX_CONTROLLED = 12


class ControlMixin:
    """The acting half of `Home`: needs `client`, `allow`, `registry`, `resolve` from `Home`."""

    async def control(self, http, device, action, value=None, which=""):
        action = (action or "").lower().strip()
        reg = await self.registry(http, fresh=True)
        found = self._targets(reg, device, action, which)
        if isinstance(found, dict):
            return found
        todo, unav = [], []
        for e in found:
            (unav if self._unavail(reg, e) else todo).append(e)
        if not todo:
            return self._none_reachable(unav)
        before = {e["eid"]: e["state"] for e in todo}
        sent, skipped = [], []
        for e in todo[:MAX_CONTROLLED]:
            call = self._service_for(e, action, value)
            if call is None:
                skipped.append(e["name"])
                continue
            svc, data = call
            status, _ = await self.client.call_service(
                svc[0], svc[1], data, http=http, timeout=CONTROL_TIMEOUT_S
            )
            if status < 300:
                sent.append(e)
        if not sent:
            return {"error": f"can't {action} {skipped[0] if skipped else todo[0]['name']}"}
        await asyncio.sleep(SETTLE_S)
        e2 = (await self.registry(http, fresh=True))["entities"]
        changed, same, failed, now = self._settled(sent, e2, before, action, value)
        out = {"action": action, "changed": changed, "now": now}
        extra = {
            "already": same,
            "failed": failed,
            "unavailable": [e["name"] for e in unav],
            "unsupported": skipped,
        }
        out.update({k: v for k, v in extra.items() if v})
        if value is not None:
            out["value"] = value
        return out

    @staticmethod
    def _none_reachable(unav):
        return {
            "error": f"{unav[0]['name']} is unavailable"
            if len(unav) == 1
            else "those devices are unavailable",
            "unavailable": [e["name"] for e in unav],
        }

    def _targets(self, reg, device, action, which):
        """-> the devices to switch | {ambiguous} | {error}"""
        res = self.resolve(reg, device, which)
        if "ents" not in res:
            return res
        found = res["ents"]
        bad = [e for e in found if e["dom"] in GUARDED and e["dom"] not in self.allow]
        if bad:
            return {
                "error": f"{bad[0]['name']} is guarded ({bad[0]['dom']}): not controlled by voice"
            }
        if res["one"]:  # a single real bulb
            return self._one_bulb(reg, found, action)
        return found

    def _one_bulb(self, reg, found, action):
        """-> [the bulb to switch] | {error}"""
        bulbs = {}
        for e in found:
            for b in [reg["entities"][m] for m in e["members"]] if e["members"] else [e]:
                bulbs[b["eid"]] = b
        bulbs = list(bulbs.values())
        ok = [b for b in bulbs if not self._unavail(reg, b)]
        want = {"on": "off", "off": "on"}.get(action)  # prefer a bulb that is not already there
        pick = next((b for b in ok if want and b["state"] == want), None) or (ok[0] if ok else None)
        if pick is None:
            return {
                "error": "none of those lights is reachable",
                "unavailable": [b["name"] for b in bulbs],
            }
        return [pick]

    @staticmethod
    def _service_for(e, action, value):
        """-> ((domain, service), data) for this device and action, or None if it can't do it"""
        d = e["dom"]
        svc, data = None, {"entity_id": e["eid"]}
        if action in ("on", "off", "toggle"):
            if d in ("scene", "script"):
                svc = (d, "turn_on")
            else:
                svc = (
                    "homeassistant",
                    {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[action],
                )
        elif action == "brightness" and d == "light" and value is not None:
            svc = ("light", "turn_on")
            data["brightness_pct"] = max(0, min(100, int(value)))
        elif action == "temperature" and d == "climate" and value is not None:
            svc = ("climate", "set_temperature")
            data["temperature"] = float(value)
        elif action in ("play", "pause") and d == "media_player":
            svc = ("media_player", "media_" + action)
        elif action == "volume" and d == "media_player" and value is not None:
            svc = ("media_player", "volume_set")
            data["volume_level"] = max(0, min(100, float(value))) / 100
        return None if svc is None else (svc, data)

    @staticmethod
    def _settled(sent, e2, before, action, value):
        """-> (changed, already, failed, now): each sent device against the state it ended in"""
        want = {
            "on": "on",
            "off": "off",
            "brightness": "on" if (value or 0) > 0 else "off",
            "play": "playing",
            "pause": "paused",
        }.get(action)
        changed, same, failed, now = [], [], [], {}
        for e in sent:
            cur = e2[e["eid"]]["state"]
            now[e["name"]] = cur
            if e["dom"] in ("scene", "script"):
                changed.append(e["name"])
                continue
            tgt = ("off" if before[e["eid"]] == "on" else "on") if action == "toggle" else want
            if tgt is None:
                changed.append(e["name"])  # temperature / volume: the service accepted it
            elif cur != tgt:
                failed.append(e["name"])
            elif before[e["eid"]] == cur and action != "brightness":
                same.append(e["name"])
            else:
                changed.append(e["name"])
        return changed, same, failed, now
