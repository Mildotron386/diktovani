"""Klient lokálního Whisper serveru (běží jako samostatný proces na 127.0.0.1)."""

from __future__ import annotations

import json
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def timeout_for(seconds: float) -> float:
    """Tvrdý limit podle délky nahrávky. M4 přepisuje zhruba 20x rychleji než reálný čas."""
    return 12.0 + 0.25 * seconds


class WhisperClient:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="whisper")

    def transcribe_async(self, pcm: bytes, seconds: float) -> Future:
        return self._pool.submit(self.transcribe, pcm, seconds)

    def transcribe(self, pcm: bytes, seconds: float) -> str:
        req = urllib.request.Request(
            self.base + "/transcribe",
            data=pcm,
            method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        with _opener.open(req, timeout=timeout_for(seconds)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if not body.get("ok"):
            raise RuntimeError(body.get("error", "whisper error"))
        return body.get("text", "")

    def warm(self, reason: str = "fn") -> None:
        """Požádá server o zahřátí modelu. Nečeká na něj, chyby ignoruje."""

        def call() -> None:
            try:
                req = urllib.request.Request(self.base + f"/warm?{reason}", data=b"", method="POST")
                with _opener.open(req, timeout=1.0) as resp:
                    resp.read()
            except Exception:
                pass

        self._pool.submit(call)

    def health(self, timeout: float = 2.0) -> dict:
        with _opener.open(self.base + "/health", timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
