"""The phone push of the Home Assistant client, without a server."""

import asyncio

import pytest


def push(A, text="x"):
    return asyncio.run(A.module._service(A.ctx).client.notify(text, title=A.ctx.assistant_name))


def test_notify_unconfigured_is_false(ha):
    A = ha(config={"notify": ""})
    assert push(A, "hi") is False
    assert A.http.calls == []


def test_notify_target_setting(ha):
    A = ha(config={"notify": "notify.other"})
    assert A.module._service(A.ctx).client.notify_target == "notify.other"
    B = ha()
    assert B.module._service(B.ctx).client.notify_target == ""


def test_notify_posts_to_target_and_survives_errors(ha, monkeypatch):
    A = ha(config={"notify": "notify.p"})
    client = A.module._service(A.ctx).client
    calls = []

    async def ok(dom, svc, data, **k):
        calls.append((dom, svc, data))
        return 200, None

    monkeypatch.setattr(client, "call_service", ok)
    assert push(A) is True and calls == [("notify", "p", {"title": "Juno", "message": "x"})]

    async def boom(*a, **k):
        raise OSError("down")

    monkeypatch.setattr(client, "call_service", boom)
    assert push(A) is False


def test_notify_bad_target_is_skipped_and_logged_once(ha, monkeypatch, caplog):
    calls = []

    async def ok(*a, **k):
        calls.append(a)
        return 200, None

    for bad in ("phone", "notify.", ".x", "a.b.c", "no tify.x"):
        A = ha(config={"notify": bad})
        monkeypatch.setattr(A.module._service(A.ctx).client, "call_service", ok)
        assert push(A) is False  # no exception: the reminders loop survives
    assert not calls
    assert sum("not of the form" in r.getMessage() for r in caplog.records) == 5  # one per value
    caplog.clear()
    A = ha(config={"notify": "phone"})
    monkeypatch.setattr(A.module._service(A.ctx).client, "call_service", ok)
    push(A)
    push(A)
    assert (
        sum("not of the form" in r.getMessage() for r in caplog.records) == 1
    )  # same value again: silent


def test_empty_notify_target_is_skipped_without_a_log_line(ha, monkeypatch, caplog):
    A = ha(config={"notify": ""})
    calls = []

    async def ok(*a, **k):
        calls.append(a)
        return 200, None

    monkeypatch.setattr(A.module._service(A.ctx).client, "call_service", ok)
    assert push(A) is False and not calls
    assert caplog.records == []


@pytest.mark.parametrize("message", ["HTTP 500", "connect to http://ha.invalid:8123/x failed"])
def test_a_failed_push_logs_the_kind_and_the_status_only(ha, monkeypatch, caplog, message):
    A = ha(config={"notify": "notify.p"})

    async def boom(*a, **k):
        raise RuntimeError(message)

    monkeypatch.setattr(A.module._service(A.ctx).client, "call_service", boom)
    assert push(A) is False
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in text and "ha.invalid" not in text and "tok-invented" not in text
