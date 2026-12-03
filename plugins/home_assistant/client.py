"""amd-port: the one Home Assistant REST client (URL + bearer token, timeouts, notify to the phone).

The tools, the slots and the reminder loop all talk to HA through here. Every call takes an
optional aiohttp session (`http`); without one it opens a short-lived one. Failures of `notify`
are logged, never raised. Nothing here puts the address or the token in a log line or an error text.
"""

from __future__ import annotations

import json
import re

import aiohttp

# What the old code allowed one request to take, by kind. The limits of a whole call, here in
# plugin.py and in core's house.py, are sums of these, so a slow but successful call is not cut
# short.
STATES_TIMEOUT_S = 8  # reading every state
TEMPLATE_TIMEOUT_S = 10  # rendering the area / floor template
SERVICE_TIMEOUT_S = 10  # calling a service: a to-do change, a phone push
CONTROL_TIMEOUT_S = 8  # a service call that switches a device
CONFIG_TIMEOUT_S = 4  # reading the home position; it only ever biases a search


def status_of(error: BaseException) -> str:
    """` 401` when the error's message carries an HTTP status, else empty: a log line may carry the
    kind of failure and the status number, never the message, which holds the address."""
    found = re.search(r"\bHTTP ([345]\d\d)\b", str(error)[:60])
    return f" {found[1]}" if found else ""


class Client:
    def __init__(self, url: str, token, notify_target: str, log):
        """`token` is a function giving the secret now: it is read for each request, so a corrected
        one is used without restarting"""
        self.url, self.token = url.rstrip("/"), token
        self.notify_target, self.log = notify_target, log
        self._bad_notify_logged: set = set()

    def notify_service(self) -> tuple[str, str] | None:
        """the notify setting as (domain, service), or None when it is empty (quietly) or, logged
        once per value, not of the form domain.service"""
        t = (self.notify_target or "").strip()
        if not t:
            return None
        dom, dot, svc = t.partition(".")
        if dot and re.fullmatch(r"[a-z0-9_]+", dom) and re.fullmatch(r"[a-z0-9_]+", svc):
            return dom, svc
        if t not in self._bad_notify_logged:
            self._bad_notify_logged.add(t)
            self.log.warning(
                "the notify setting is not of the form domain.service: phone pushes are skipped"
            )
        return None

    def headers(self) -> dict:
        return {"Authorization": "Bearer " + self.token(), "Content-Type": "application/json"}

    async def request(
        self,
        method: str,
        path: str,
        *,
        http=None,
        json_body=None,
        timeout: float = STATES_TIMEOUT_S,
    ):
        """-> (status, body text). Raises aiohttp errors / asyncio.TimeoutError; callers decide what
        a failure means."""
        if http is None:
            async with aiohttp.ClientSession() as h:
                return await self.request(
                    method, path, http=h, json_body=json_body, timeout=timeout
                )
        async with http.request(
            method,
            self.url + path,
            headers=self.headers(),
            json=json_body,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as r:
            return r.status, await r.text()

    async def get_json(self, path: str, *, http=None, timeout: float = STATES_TIMEOUT_S):
        status, body = await self.request("GET", path, http=http, timeout=timeout)
        if status >= 300:
            raise RuntimeError(f"GET {path} -> HTTP {status}")
        return json.loads(body)

    async def call_service(
        self,
        domain: str,
        service: str,
        data: dict,
        *,
        http=None,
        timeout: float = SERVICE_TIMEOUT_S,
        response: bool = False,
    ):
        """POST /api/services/<domain>/<service>; -> (status, parsed body or None)"""
        status, body = await self.request(
            "POST",
            f"/api/services/{domain}/{service}" + ("?return_response" if response else ""),
            http=http,
            json_body=data,
            timeout=timeout,
        )
        try:
            parsed = json.loads(body) if body else None
        except ValueError:
            parsed = None
        return status, parsed

    async def render_template(self, tpl: str, *, http=None, timeout: float = TEMPLATE_TIMEOUT_S):
        status, body = await self.request(
            "POST", "/api/template", http=http, json_body={"template": tpl}, timeout=timeout
        )
        if status >= 300:
            raise RuntimeError(f"template -> HTTP {status}")
        return json.loads(body)

    async def notify(
        self, text: str, *, title: str, http=None, timeout: float = SERVICE_TIMEOUT_S
    ) -> bool:
        """push text to the phone; False (and a log line) when the push was not made or failed"""
        target = self.notify_service()
        if target is None:
            return False
        dom, svc = target
        try:
            status, _ = await self.call_service(
                dom, svc, {"title": title, "message": text}, http=http, timeout=timeout
            )
            if status >= 300:
                self.log.warning("notify -> HTTP %s", status)
            return status < 300
        except Exception as e:  # noqa: BLE001 -- a lost push must not break the caller
            self.log.warning("notify failed: %s%s", type(e).__name__, status_of(e))
            return False

    async def home_latlon(self, http=None, timeout: float = CONFIG_TIMEOUT_S):
        """(lat, lon) of the home zone from HA's /api/config, or None"""
        j = await self.get_json("/api/config", http=http, timeout=timeout)
        if j.get("latitude") is None:
            return None
        return float(j["latitude"]), float(j["longitude"])
