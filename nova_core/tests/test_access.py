"""The access-key check (harness/access.py): what it lets in and what it refuses.

The comparison is `hmac.compare_digest` on the stripped texts' UTF-8 bytes, so its time does not
tell how much of a guess was right; the tests pin the answers and that the comparison is that one.
"""

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from speakrail.harness import access, drawer
from speakrail.harness.access import check_key

KEY = "right-key"


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)


def test_the_configured_key_is_accepted(keyed):
    assert check_key(KEY) is True


def test_whitespace_around_either_side_is_ignored(keyed, monkeypatch):
    assert check_key(f"  {KEY}\n") is True
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", f" {KEY} ")
    assert check_key(KEY) is True


def test_a_wrong_key_is_refused(keyed):
    assert check_key("wrong-key") is False


def test_a_key_that_differs_only_in_length_is_refused(keyed):
    assert check_key(KEY[:-1]) is False
    assert check_key(KEY + "x") is False


def test_a_key_that_differs_only_in_case_is_refused(keyed):
    assert check_key(KEY.upper()) is False


def test_no_key_presented_is_refused(keyed):
    assert check_key(None) is False
    assert check_key("") is False
    assert check_key("   ") is False


def test_with_no_key_configured_everything_is_refused(monkeypatch):
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    assert check_key(KEY) is False
    assert check_key("") is False
    assert check_key(None) is False


def test_an_empty_configured_key_does_not_accept_an_empty_one(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "")
    assert check_key("") is False
    assert check_key("   ") is False
    assert check_key(None) is False


def test_a_key_with_non_ascii_characters_is_compared_like_any_other(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "clé-ünïcode")
    assert check_key("clé-ünïcode") is True
    assert check_key(" clé-ünïcode\n") is True
    assert check_key("cle-unicode") is False
    assert check_key("clé-ünïcodé") is False


def test_a_non_ascii_guess_against_an_ascii_key_is_refused(keyed):
    assert check_key("right-kéy") is False


NOT_UTF8 = ["\udcff", "\ud800", f"{KEY}\udcff", "t\udce9st", "\udcff\udcfe"]


@pytest.mark.parametrize("given", NOT_UTF8)
def test_a_guess_that_is_not_valid_utf8_is_refused_not_raised(keyed, given):
    """aiohttp decodes a header's raw bytes with surrogateescape, so `\\xff` arrives as `\\udcff`"""
    assert check_key(given) is False


def test_a_configured_key_that_is_not_valid_utf8_refuses_without_raising(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "k\udcffey")
    assert check_key(KEY) is False
    assert check_key("\udcff") is False


def raw_get(header_value: bytes) -> int:
    """GET the drawer's state with an X-Nova-Key header of raw bytes, as a client may send it"""

    async def go():
        app = web.Application()
        drawer.add_routes(app, "")
        async with TestServer(app) as srv:
            reader, writer = await asyncio.open_connection(srv.host, srv.port)
            writer.write(
                b"GET /api/state HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
                b"X-Nova-Key: " + header_value + b"\r\n\r\n"
            )
            await writer.drain()
            status = (await reader.readline()).split()[1]
            writer.close()
            return int(status)

    return asyncio.run(go())


@pytest.mark.parametrize("raw", [b"\xff", b"\xff\xfe", b"t\xe9st", KEY.encode() + b"\xff"])
def test_the_drawer_answers_401_to_a_key_header_that_is_not_valid_utf8(keyed, raw):
    assert raw_get(raw) == 401


def test_the_drawer_answers_200_to_the_right_key_header_by_the_same_road(keyed, monkeypatch):
    monkeypatch.setattr(drawer, "_sess", None)
    assert raw_get(KEY.encode()) == 200


def test_the_comparison_is_constant_time_on_the_utf8_bytes(keyed, monkeypatch):
    compared = []

    def compare_digest(a, b):
        compared.append((a, b))
        return a == b

    monkeypatch.setattr(access, "hmac", SimpleNamespace(compare_digest=compare_digest))
    assert check_key(f" {KEY} ") is True
    assert check_key("wrong-kéy") is False
    assert compared == [(KEY.encode(), KEY.encode()), ("wrong-kéy".encode(), KEY.encode())]
