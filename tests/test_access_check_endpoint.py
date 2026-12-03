"""POST /api/access/check: the page asks whether a key is right before it saves it.

It answers only {"ok": true|false}, compares in constant time, never says or logs the key, and
slows down for whoever keeps guessing.
"""

import asyncio
import logging
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail.harness import access, drawer

KEY = "right-key-4471"
WRONG = "wrong-key-9902"


@pytest.fixture(autouse=True)
def keyed(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    monkeypatch.setattr(access, "_failures", 0)
    monkeypatch.setattr(access, "_locked_until", 0.0)
    monkeypatch.setattr(access, "_now", lambda: clock.t)
    clock.t = 1000.0


clock = SimpleNamespace(t=1000.0)


def post(body, prefix="", headers=None, raw=None):
    async def go():
        app = web.Application()
        drawer.add_routes(app, prefix)
        async with TestClient(TestServer(app)) as client:
            reply = await client.post(
                prefix + "/api/access/check",
                json=body if raw is None else None,
                data=raw,
                headers=headers,
            )
            return reply.status, await reply.text(), dict(reply.headers)

    return asyncio.run(go())


def many(bodies):
    """the same app for a run of posts: [(status, text, headers)]"""

    async def go():
        app = web.Application()
        drawer.add_routes(app, "")
        out = []
        async with TestClient(TestServer(app)) as client:
            for body, advance in bodies:
                clock.t += advance
                reply = await client.post("/api/access/check", json=body)
                out.append((reply.status, await reply.text(), dict(reply.headers)))
        return out

    return asyncio.run(go())


def test_the_right_key_is_ok():
    status, text, _ = post({"key": KEY})
    assert (status, text) == (200, '{"ok": true}')


def test_a_wrong_key_is_not_ok():
    status, text, _ = post({"key": WRONG})
    assert (status, text) == (401, '{"ok": false}')


def test_it_is_served_under_the_live_prefix_too():
    assert post({"key": KEY}, prefix="/live")[0] == 200


def test_surrounding_whitespace_is_ignored_as_everywhere_else():
    assert post({"key": f"  {KEY}\n"})[0] == 200


@pytest.mark.parametrize(
    "body", [{}, {"key": ""}, {"key": "  "}, {"key": None}, {"key": 5}, {"key": [KEY]}]
)
def test_no_usable_key_is_not_ok(body):
    assert post(body)[:2] == (401, '{"ok": false}')


def test_a_body_that_is_not_json_is_a_bad_request_that_does_not_echo_it():
    status, text, _ = post(None, raw=f"not json {KEY}")
    assert status == 400 and KEY not in text and "not json" not in text


def test_a_browser_from_another_origin_is_refused():
    status, text, _ = post({"key": KEY}, headers={"Origin": "http://evil.example"})
    assert status == 403 and "ok" not in text


def test_the_comparison_is_constant_time_on_the_utf8_bytes(monkeypatch):
    compared = []

    def compare_digest(a, b):
        compared.append((a, b))
        return a == b

    monkeypatch.setattr(access, "hmac", SimpleNamespace(compare_digest=compare_digest))
    post({"key": f" {WRONG} "})
    assert compared == [(WRONG.encode(), KEY.encode())]


def test_no_answer_holds_the_key_a_guess_or_a_header_that_carries_either(caplog, capfd):
    caplog.set_level(logging.DEBUG)
    results = [post({"key": KEY}), post({"key": WRONG}), post(None, raw=f"{KEY}{WRONG}")]
    seen = capfd.readouterr()
    for status, text, headers in results:
        blob = text + repr(headers)
        assert KEY not in blob and WRONG not in blob, status
    assert KEY not in caplog.text + seen.out + seen.err
    assert WRONG not in caplog.text + seen.out + seen.err


def test_a_page_that_is_open_to_everyone_is_always_ok(monkeypatch, cfg):
    cfg(require_key=False)
    assert post({"key": ""})[:2] == (200, '{"ok": true}')
    assert post({})[0] == 200


def test_the_probe_does_not_call_a_rebinding_or_proxied_request_open(cfg):
    cfg(require_key=False)
    rebound = post({}, headers={"Host": "rebind.example", "Origin": "http://rebind.example"})
    proxied = post({}, headers={"X-Forwarded-For": "203.0.113.9"})
    assert rebound[0] == 401 and proxied[0] == 401


def test_nothing_is_written_to_the_home(tmp_path, cfg):
    cfg(home=str(tmp_path))
    post({"key": KEY})
    post({"key": WRONG})
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- slowing a guesser down


def wrong_tries(n):
    return many([({"key": WRONG}, 0.0)] * n)


def test_the_first_few_wrong_keys_are_answered_at_once():
    assert [s for s, _, _ in wrong_tries(access.FREE_TRIES)] == [401] * access.FREE_TRIES


def test_after_that_every_try_waits_even_the_right_key():
    out = many([({"key": WRONG}, 0.0)] * access.FREE_TRIES + [({"key": KEY}, 0.0)])
    status, text, headers = out[-1]
    assert (status, text) == (429, '{"ok": false}')
    assert int(headers["Retry-After"]) == access.BASE_DELAY_S


def test_a_locked_out_try_is_not_compared_so_the_wait_cannot_be_used_to_guess(monkeypatch):
    calls = []
    monkeypatch.setattr(
        access, "check_key", lambda given, request=None: calls.append(given) or False
    )
    many([({"key": WRONG}, 0.0)] * (access.FREE_TRIES + 3))
    assert len(calls) == access.FREE_TRIES


def test_the_wait_ends_and_doubles_with_each_further_wrong_key_up_to_a_ceiling():
    waits = []
    bodies = [({"key": WRONG}, 0.0)] * access.FREE_TRIES
    out = many(bodies)
    assert out[-1][0] == 401
    delay = access.BASE_DELAY_S
    for _ in range(12):
        locked = many([({"key": WRONG}, 0.0)])[0]
        assert locked[0] == 429 and int(locked[2]["Retry-After"]) == min(delay, access.MAX_DELAY_S)
        waits.append(min(delay, access.MAX_DELAY_S))
        clock.t += min(delay, access.MAX_DELAY_S)
        assert many([({"key": WRONG}, 0.0)])[0][0] == 401  # waited: answered, and wrong again
        delay *= 2
    assert waits[-1] == access.MAX_DELAY_S and waits == sorted(waits)


def test_the_right_key_after_the_wait_is_ok_and_clears_the_count():
    many([({"key": WRONG}, 0.0)] * access.FREE_TRIES)
    after_wait = access.BASE_DELAY_S + 1
    assert many([({"key": KEY}, after_wait)])[0][0] == 200
    again = many([({"key": WRONG}, 0.0)] * access.FREE_TRIES)
    assert [s for s, _, _ in again] == [401] * access.FREE_TRIES


def test_a_page_load_probe_with_no_key_neither_counts_nor_waits():
    out = many([({"key": ""}, 0.0)] * (access.FREE_TRIES + 3))
    assert {s for s, _, _ in out} == {401}
    assert many([({"key": KEY}, 0.0)])[0][0] == 200


def test_probes_do_not_count_toward_the_wait_a_later_wrong_key_starts_from_zero():
    many([({"key": ""}, 0.0)] * (access.FREE_TRIES + 3))
    out = many([({"key": WRONG}, 0.0)] * access.FREE_TRIES)
    assert [s for s, _, _ in out] == [401] * access.FREE_TRIES
    assert many([({"key": WRONG}, 0.0)])[0][0] == 429  # the count was five wrong keys, not more


def test_with_no_key_configured_guessing_is_slowed_too(monkeypatch):
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY")
    out = many([({"key": WRONG}, 0.0)] * (access.FREE_TRIES + 1))
    assert out[-1][0] == 429
