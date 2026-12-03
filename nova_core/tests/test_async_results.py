"""the async_results registry. The timers' tests are in plugins/timers/tests, the reminder
scheduler's in plugins/home_assistant/tests."""
import asyncio

import pytest

from speakrail.harness import async_results


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(async_results, "_subs", [])


# ---- registry
def test_publish_counts_and_survives_a_broken_subscriber():
    got = []

    async def good(kind, res): got.append(kind)
    def bad(kind, res): raise RuntimeError("boom")
    async_results.subscribe(bad); async_results.subscribe(good)
    async_results.subscribe(good)                                 # idempotent
    assert asyncio.run(async_results.publish("timer", {})) == 1 and got == ["timer"]
    async_results.unsubscribe(good)
    assert asyncio.run(async_results.publish("timer", {})) == 0
