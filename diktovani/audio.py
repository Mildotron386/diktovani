"""Nahrávání z mikrofonu. Proud se otevírá jen na dobu diktátu (oranžová tečka svítí jen tehdy)."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import numpy as np

log = logging.getLogger("diktovani")

BLOCK = 800  # 50 ms
OPEN_TIMEOUT = 3.0
REINIT_AFTER_IDLE = 120.0

_last_use = 0.0
_force_reinit = True
_sd_lock = threading.Lock()


def request_reinit() -> None:
    """Po probuzení Macu nebo změně zařízení načíst seznam mikrofonů znovu."""
    global _force_reinit
    _force_reinit = True


def _maybe_reinit(sd) -> None:
    global _force_reinit
    if _force_reinit or time.monotonic() - _last_use > REINIT_AFTER_IDLE:
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            log.exception("Obnovení zvukového systému selhalo.")
        _force_reinit = False


class Recorder:
    def __init__(
        self,
        on_chunk: Callable[[bytes], None],
        on_level: Callable[[float], None],
        device: str | int | None = None,
        samplerate: int = 16000,
    ) -> None:
        self._on_chunk = on_chunk
        self._on_level = on_level
        self._device = device or None
        self._rate = samplerate
        self._frames: list[np.ndarray] = []
        self._stream = None

    def _callback(self, indata, frames, time_info, status) -> None:
        data = indata[:, 0].copy()
        self._frames.append(data)
        try:
            rms = float(np.sqrt(np.mean((data.astype(np.float32) / 32768.0) ** 2)))
            self._on_level(min(1.0, rms * 12.0))
            self._on_chunk(data.tobytes())
        except Exception:
            pass

    def start(self) -> None:
        import sounddevice as sd

        result: dict = {}

        def open_stream() -> None:
            try:
                with _sd_lock:
                    _maybe_reinit(sd)
                    stream = sd.InputStream(
                        samplerate=self._rate,
                        channels=1,
                        dtype="int16",
                        blocksize=BLOCK,
                        device=self._device,
                        callback=self._callback,
                    )
                    stream.start()
                result["stream"] = stream
            except Exception as exc:
                result["error"] = exc

        t0 = time.monotonic()
        th = threading.Thread(target=open_stream, name="mic-open", daemon=True)
        th.start()
        th.join(OPEN_TIMEOUT)
        if th.is_alive():
            request_reinit()
            raise TimeoutError("mikrofon neodpověděl")
        if "error" in result:
            request_reinit()
            raise result["error"]
        self._stream = result["stream"]
        log.info("Mikrofon otevřen za %.2fs.", time.monotonic() - t0)

    def stop(self) -> np.ndarray:
        global _last_use
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                log.exception("Chyba při zavírání mikrofonu.")
                request_reinit()
        _last_use = time.monotonic()
        if not self._frames:
            return np.zeros(0, dtype=np.int16)
        return np.concatenate(self._frames)
