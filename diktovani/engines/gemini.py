"""Gemini: živý přepis během mluvení (Live) a jednorázový záložní přepis (Flash).

Klient se vytváří pro každý diktát znovu, aby se nikdy nepoužilo spojení,
které umřelo při uspání Macu nebo změně sítě.
"""

from __future__ import annotations

import asyncio
import io
import logging
import threading
import time
import wave
from concurrent.futures import Future

from diktovani.engines.live_transcript import LiveTranscript

log = logging.getLogger("diktovani")

CONNECT_TIMEOUT = 4.0
SEND_CHUNK_BYTES = 3200  # 100 ms při 16 kHz mono int16

FLASH_PROMPT = (
    "Přepiš tuto českou nahrávku diktátu na čistý text. Oprav zjevné fonetické chyby, "
    "odstraň vycpávková slova (ehm, jako, prostě), doplň interpunkci a velká písmena. "
    "Nic nepřidávej, neodpovídej na obsah. Vrať jen samotný přepsaný text."
)


class AsyncLoop:
    """Jedna trvalá asyncio smyčka ve vlastním vlákně."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name="asyncio", daemon=True)
        self._thread.start()

    def submit(self, coro) -> Future:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


class GeminiLive:
    """Jedna Live relace na jeden diktát."""

    # Po několika neúspěšných připojeních za sebou se Live do restartu aplikace nezkouší.
    connect_failures = 0
    MAX_CONNECT_FAILURES = 3

    @classmethod
    def available(cls) -> bool:
        return cls.connect_failures < cls.MAX_CONNECT_FAILURES

    def __init__(self, loop: AsyncLoop, api_key: str, model: str) -> None:
        self._loop = loop
        self._key = api_key
        self._model = model
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._buffer = bytearray()
        self._buf_lock = threading.Lock()
        self.transcript = LiveTranscript()
        self._t_start = time.monotonic()
        self.connect_seconds: float | None = None
        self._future: Future = loop.submit(self._main())

    # volá se z vlákna mikrofonu
    def push(self, chunk: bytes) -> None:
        with self._buf_lock:
            self._buffer.extend(chunk)
            if len(self._buffer) < SEND_CHUNK_BYTES:
                return
            data = bytes(self._buffer)
            self._buffer.clear()
        self._loop.loop.call_soon_threadsafe(self._queue.put_nowait, data)

    def finish(self) -> Future:
        with self._buf_lock:
            data = bytes(self._buffer)
            self._buffer.clear()
        if data:
            self._loop.loop.call_soon_threadsafe(self._queue.put_nowait, data)
        self._loop.loop.call_soon_threadsafe(self._queue.put_nowait, None)
        return self._future

    def cancel(self) -> None:
        if not self._future.done():
            self._future.cancel()

    async def _main(self) -> str:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._key)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.TEXT],
            input_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=["cs-CZ"],
                mode=types.AudioTranscriptionConfigMode.SMART,
            ),
        )
        cm = client.aio.live.connect(model=self._model, config=config)
        try:
            session = await asyncio.wait_for(cm.__aenter__(), CONNECT_TIMEOUT)
        except Exception as exc:
            GeminiLive.connect_failures += 1
            status = getattr(getattr(exc, "response", None), "status_code", None)
            log.warning(
                "Gemini Live: připojení selhalo (%s, HTTP %s, %dx za sebou).",
                type(exc).__name__, status if status is not None else "-", GeminiLive.connect_failures,
            )
            if not GeminiLive.available():
                log.warning("Gemini Live vypnut do restartu aplikace, přepisuje lokální Whisper.")
            raise
        GeminiLive.connect_failures = 0
        self.connect_seconds = time.monotonic() - self._t_start
        sender = asyncio.create_task(self._sender(session, types))
        receiver = asyncio.create_task(self._receiver(session))
        try:
            while True:
                if self.transcript.ready(time.monotonic()):
                    return self.transcript.text()
                if receiver.done():
                    exc = receiver.exception()
                    if exc is not None:
                        raise exc
                    if self.transcript.ready(time.monotonic() + 1):
                        return self.transcript.text()
                    raise RuntimeError("live closed")
                if sender.done() and sender.exception() is not None:
                    raise sender.exception()
                await asyncio.sleep(0.02)
        finally:
            for task in (sender, receiver):
                task.cancel()
            try:
                await asyncio.wait_for(cm.__aexit__(None, None, None), 1.0)
            except BaseException:
                pass
            log.info(
                "Gemini Live: připojení=%ss %s",
                f"{self.connect_seconds:.2f}" if self.connect_seconds is not None else "-",
                self.transcript.stats(),
            )

    async def _sender(self, session, types) -> None:
        while True:
            data = await self._queue.get()
            if data is None:
                await session.send_realtime_input(audio_stream_end=True)
                self.transcript.mark_stream_end(time.monotonic())
                return
            await session.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))

    async def _receiver(self, session) -> None:
        while True:
            async for msg in session.receive():
                sc = getattr(msg, "server_content", None)
                if sc is None:
                    if getattr(msg, "go_away", None) is not None:
                        raise RuntimeError("go_away")
                    continue
                now = time.monotonic()
                tr = getattr(sc, "input_transcription", None)
                if tr is not None:
                    self.transcript.add(tr.text, bool(tr.finished), now)
                if sc.turn_complete:
                    self.transcript.mark_turn_complete(now)


def pcm_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def flash_timeout(seconds: float) -> float:
    return 10.0 + 0.1 * seconds


def flash_transcribe(api_key: str, model: str, pcm: bytes, seconds: float) -> str:
    from google import genai
    from google.genai import types

    timeout_ms = int(flash_timeout(seconds) * 1000)
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=timeout_ms, retry_options=types.HttpRetryOptions(attempts=1)),
    )
    t0 = time.monotonic()
    resp = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=pcm_to_wav(pcm), mime_type="audio/wav"), FLASH_PROMPT],
        config=types.GenerateContentConfig(
            temperature=0.0,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
        ),
    )
    log.info("Gemini Flash: odpověď za %.2fs.", time.monotonic() - t0)
    return (resp.text or "").strip()
