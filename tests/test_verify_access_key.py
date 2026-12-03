import asyncio
import wave
from pathlib import Path

import pytest
from aiohttp import web
from speakrail import config, verify

KEY = "key-from-secrets-file"
PLAYBACK_PAUSE_S = 0.01


real_sleep = asyncio.sleep


async def fast_sleep(seconds: float) -> None:
    await real_sleep(min(seconds, PLAYBACK_PAUSE_S))


async def tape_query(wav: Path) -> dict[str, str]:
    """Plays a one-frame tape to a local websocket that records the query string it was given."""
    seen: dict[str, str] = {}

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        seen.update(request.query)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "brain"})
        async for message in ws:
            if message.type == web.WSMsgType.TEXT and "stop" in message.data:
                break
        return ws

    app = web.Application()
    app.router.add_get("/ws", ws_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        await verify.play(port, wav)
    finally:
        await runner.cleanup()
    return seen


@pytest.fixture
def one_frame_tape(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "tape.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(bytes(verify.FRAME))
    monkeypatch.setattr(verify, "TAIL_S", 0)
    monkeypatch.setattr(verify.asyncio, "sleep", fast_sleep)
    return path


def test_verify_sends_the_access_key_kept_in_secrets_env(
    tmp_path: Path, monkeypatch, one_frame_tape: Path
):
    (tmp_path / "home").mkdir()
    secrets = tmp_path / "home" / "secrets.env"
    secrets.write_text(f"SPEAKRAIL_ACCESS_KEY={KEY}\n")
    secrets.chmod(0o600)
    monkeypatch.setattr(config, "CFG", config.load(env={"NOVA_HOME": str(tmp_path / "home")}))
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    monkeypatch.setenv("SPEAKRAIL_VERIFY_CK", "1")
    assert asyncio.run(tape_query(one_frame_tape)) == {"ck": KEY}
