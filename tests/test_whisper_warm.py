"""Zahřívání lokálního modelu: spustí se jen po nečinnosti a nikdy dvakrát najednou."""

import time

from diktovani import whisper_server as ws


def test_warm_only_when_idle(monkeypatch):
    calls = []
    monkeypatch.setattr(ws, "_transcribe_pcm", lambda pcm, model: calls.append(len(pcm)) or "")
    monkeypatch.setattr(ws, "_last_used", time.monotonic() - 1000)
    assert ws.request_warm("m", "test") is True
    assert ws.request_warm("m", "test") is False  # už běží nebo čeká
    ws._mlx.submit(lambda: None).result(timeout=2)
    assert len(calls) == 1
    monkeypatch.setattr(ws, "_last_used", time.monotonic())
    assert ws.request_warm("m", "test") is False  # model je teplý
