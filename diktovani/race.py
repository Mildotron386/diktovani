"""Závod přepisů: Gemini Live a lokální Whisper běží zároveň, vyhraje první hotový.

Live má přednost (umí odstranit vycpávková slova), ale jen když je hotový nejpozději
krátce po Whisperu. Každé čekání má tvrdý limit.
"""

from __future__ import annotations

import time
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass


@dataclass
class RaceResult:
    engine: str | None
    text: str
    live_status: str
    whisper_status: str


def _status(fut: Future | None) -> str:
    if fut is None:
        return "vypnuto"
    if not fut.done():
        return "nestihl"
    if fut.cancelled():
        return "zrušeno"
    exc = fut.exception()
    if exc is not None:
        return f"chyba:{type(exc).__name__}"
    return "ok" if (fut.result() or "").strip() else "prázdný"


def _ok(fut: Future | None) -> str:
    if fut is None or not fut.done() or fut.cancelled() or fut.exception() is not None:
        return ""
    return (fut.result() or "").strip()


def race(
    live: Future | None,
    whisper: Future | None,
    *,
    grace: float = 0.4,
    live_max: float = 3.0,
    hard_limit: float = 20.0,
    clock=time.monotonic,
) -> RaceResult:
    t0 = clock()
    hard_deadline = t0 + hard_limit
    live_deadline = t0 + live_max
    pending = {f for f in (live, whisper) if f is not None}

    def result(engine: str | None, text: str) -> RaceResult:
        return RaceResult(engine, text, _status(live), _status(whisper))

    while True:
        if _ok(live):
            return result("live", _ok(live))
        whisper_done = whisper is None or whisper.done()
        live_done = live is None or live.done()
        now = clock()
        if whisper is not None and whisper.done() and _ok(whisper):
            if live is not None and not live.done():
                wait([live], timeout=max(0.0, min(grace, hard_deadline - now)))
                if _ok(live):
                    return result("live", _ok(live))
            return result("whisper", _ok(whisper))
        if whisper_done and live_done:
            return result(None, "")
        if now >= hard_deadline:
            return result(None, "")
        if whisper_done and now >= live_deadline:
            # Whisper selhal a Live už má dost času.
            return result(None, "")
        deadlines = [hard_deadline]
        if whisper_done:
            deadlines.append(live_deadline)
        timeout = max(0.0, min(deadlines) - now)
        pending = {f for f in pending if not f.done()}
        if not pending:
            continue
        wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
