"""GeminiLive proti falešné Live relaci (bez sítě)."""

from __future__ import annotations

import asyncio
import types as pytypes

import pytest
from google import genai
from google.genai import types

from diktovani.engines import gemini


class FakeSession:
    def __init__(self, script):
        self.script = script  # seznam zpráv, které přijdou po konci zvuku
        self.audio_bytes = 0
        self.ended = asyncio.Event()

    async def send_realtime_input(self, audio=None, audio_stream_end=None):
        if audio is not None:
            self.audio_bytes += len(audio.data)
        if audio_stream_end:
            self.ended.set()

    async def receive(self):
        await self.ended.wait()
        for msg in self.script:
            await asyncio.sleep(0.01)
            yield msg
        await asyncio.sleep(10)


class FakeCM:
    def __init__(self, session, fail=False):
        self.session, self.fail = session, fail

    async def __aenter__(self):
        if self.fail:
            raise ConnectionError("nope")
        return self.session

    async def __aexit__(self, *a):
        return False


def _msg(text=None, finished=False, turn_complete=None):
    return types.LiveServerMessage(
        server_content=types.LiveServerContent(
            input_transcription=types.Transcription(text=text, finished=finished) if text is not None or finished else None,
            turn_complete=turn_complete,
        )
    )


@pytest.fixture
def fake(monkeypatch):
    holder = {}

    class FakeClient:
        def __init__(self, api_key=None, **kw):
            live = pytypes.SimpleNamespace(connect=lambda model, config: FakeCM(holder["session"], holder.get("fail", False)))
            self.aio = pytypes.SimpleNamespace(live=live)

    monkeypatch.setattr(genai, "Client", FakeClient)
    return holder


def test_live_returns_final_text(fake):
    fake["session"] = FakeSession([_msg("Dobrý den, ", False), _msg("světe.", True), _msg(turn_complete=True)])
    loop = gemini.AsyncLoop()
    live = gemini.GeminiLive(loop, "k", "m")
    live.push(b"\x00\x01" * 4000)
    assert live.finish().result(timeout=3) == "Dobrý den, světe."
    assert fake["session"].audio_bytes == 8000


def test_live_connect_failure_raises(fake):
    fake["session"] = FakeSession([])
    fake["fail"] = True
    live = gemini.GeminiLive(gemini.AsyncLoop(), "k", "m")
    with pytest.raises(ConnectionError):
        live.finish().result(timeout=3)


def test_live_without_signal_does_not_finish(fake):
    fake["session"] = FakeSession([_msg("něco", False)])
    live = gemini.GeminiLive(gemini.AsyncLoop(), "k", "m")
    fut = live.finish()
    with pytest.raises(Exception):
        fut.result(timeout=0.5)
    live.cancel()
