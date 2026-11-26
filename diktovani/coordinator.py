"""Stavový automat diktování. Bez závislosti na macOS, všechny vstupy a výstupy injektované.

Stavy: připraveno -> nahrávám -> přepisuji -> (vloženo | ve schránce | chyba) -> připraveno.
Každý krok má tvrdý limit, takže se aplikace vždy vrátí do stavu připraveno.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol

import numpy as np

from diktovani import textfix
from diktovani.race import race

log = logging.getLogger("diktovani")

MIN_SECONDS = 0.35
HOLD_MIN_SECONDS = 0.8
SILENCE_PEAK = 200


class State(str, Enum):
    IDLE = "idle"
    STARTING = "starting"
    RECORDING = "recording"
    PROCESSING = "processing"
    DONE = "done"
    CLIPBOARD = "clipboard"
    NOTICE = "notice"
    ERROR = "error"


DISPLAY_SECONDS = {State.DONE: 1.2, State.CLIPBOARD: 5.0, State.NOTICE: 2.0, State.ERROR: 5.0}


@dataclass
class Snapshot:
    state: State
    message: str = ""
    since: float = 0.0
    levels: list[float] = field(default_factory=list)
    last_summary: str = ""


class Recorder(Protocol):
    def start(self) -> None: ...
    def stop(self) -> np.ndarray: ...


class LiveSession(Protocol):
    def push(self, chunk: bytes) -> None: ...
    def finish(self) -> Future: ...
    def cancel(self) -> None: ...


@dataclass
class Deps:
    make_recorder: Callable[[Callable[[bytes], None], Callable[[float], None]], Recorder]
    make_live: Callable[[], LiveSession | None]
    whisper: Callable[[bytes, float], Future]
    whisper_timeout: Callable[[float], float]
    flash: Callable[[bytes, float], str] | None
    capture_target: Callable[[], Any]
    paste: Callable[[str, Any], str]
    play: Callable[[str], None]
    on_change: Callable[[], None] = lambda: None
    warm: Callable[[], None] = lambda: None
    clock: Callable[[], float] = time.monotonic


@dataclass
class Sounds:
    start: str = "Tink"
    stop: str = "Pop"
    success: str = "Glass"
    error: str = "Basso"


class Coordinator:
    def __init__(self, deps: Deps, *, max_seconds: float = 300.0, trailing_space: bool = True, sounds: Sounds | None = None):
        self.d = deps
        self.max_seconds = max_seconds
        self.trailing_space = trailing_space
        self.sounds = sounds or Sounds()
        self._lock = threading.Lock()
        self._state = State.IDLE
        self._message = ""
        self._since = deps.clock()
        self._display_until = 0.0
        self._levels: deque[float] = deque(maxlen=48)
        self._last_summary = ""
        self._hold = False
        self._queue: queue.Queue[str] = queue.Queue()
        self._recorder: Recorder | None = None
        self._live: LiveSession | None = None
        self._target: Any = None
        self._rec_started = 0.0
        self._counter = 0
        self.last_activity = deps.clock()
        self._worker = threading.Thread(target=self._run, name="dictation", daemon=True)
        self._worker.start()

    # ---- vstupy (volají se z libovolného vlákna, nikdy neblokují) ----

    def toggle(self, source: str = "fn") -> None:
        st = self.state
        if st in (State.PROCESSING, State.STARTING):
            log.info("Stisk ignorován, ještě se zpracovává předchozí diktát (%s).", source)
            return
        self._queue.put("toggle")

    def hold_start(self) -> None:
        st = self.state
        if st in (State.PROCESSING, State.STARTING):
            return
        self._queue.put("hold_start")

    def hold_end(self) -> None:
        self._queue.put("hold_end")

    def cancel(self) -> None:
        if self.state == State.RECORDING:
            self._queue.put("cancel")

    @property
    def state(self) -> State:
        with self._lock:
            return self._effective_state()

    def snapshot(self) -> Snapshot:
        with self._lock:
            st = self._effective_state()
            return Snapshot(
                state=st,
                message=self._message if st != State.IDLE else "",
                since=self._since,
                levels=list(self._levels),
                last_summary=self._last_summary,
            )

    @property
    def current_target(self) -> Any:
        return self._target

    def processing_for(self) -> float:
        with self._lock:
            if self._state == State.PROCESSING:
                return self.d.clock() - self._since
            return 0.0

    def recording_seconds(self) -> float:
        with self._lock:
            if self._state == State.RECORDING:
                return self.d.clock() - self._rec_started
            return 0.0

    # ---- interní ----

    def _effective_state(self) -> State:
        if self._state in DISPLAY_SECONDS and self.d.clock() >= self._display_until:
            return State.IDLE
        return self._state

    def _set(self, state: State, message: str = "") -> None:
        with self._lock:
            self._state = state
            self._message = message
            self._since = self.d.clock()
            if state in DISPLAY_SECONDS:
                self._display_until = self._since + DISPLAY_SECONDS[state]
        self.last_activity = self.d.clock()
        try:
            self.d.on_change()
        except Exception:  # UI nesmí shodit diktování
            log.exception("Chyba při překreslení UI.")

    def _level(self, value: float) -> None:
        with self._lock:
            self._levels.append(value)

    def _run(self) -> None:
        while True:
            cmd = self._queue.get()
            try:
                self._handle(cmd)
            except Exception:
                log.exception("Neočekávaná chyba v diktování.")
                self._abort_recording()
                self._fail("Něco se pokazilo, zkuste to znovu.")

    def _handle(self, cmd: str) -> None:
        st = self.state
        if cmd == "toggle":
            if st == State.RECORDING:
                self._stop_and_process()
            elif st not in (State.PROCESSING, State.STARTING):
                self._hold = False
                self._start()
        elif cmd == "hold_start":
            if st == State.RECORDING:
                self._hold = True
            elif st not in (State.PROCESSING, State.STARTING):
                self._hold = True
                self._start()
        elif cmd == "hold_end":
            if self._hold and st == State.RECORDING:
                self._hold = False
                if self.d.clock() - self._rec_started >= HOLD_MIN_SECONDS:
                    self._stop_and_process()
                # Krátké podržení = běžné přepnutí, nahrávání pokračuje.
            self._hold = False
        elif cmd == "cancel":
            if st == State.RECORDING:
                self._abort_recording()
                log.info("Diktát zrušen klávesou Esc.")
                self._set(State.NOTICE, "Zrušeno")
        elif cmd == "max":
            if st == State.RECORDING:
                log.info("Dosažena maximální délka diktátu.")
                self._stop_and_process()

    def _start(self) -> None:
        self._counter += 1
        try:
            # Lokální model se zahřívá, zatímco uživatel mluví.
            self.d.warm()
        except Exception:
            log.exception("Zahřátí Whisperu se nepodařilo spustit.")
        self._target = None
        try:
            # Ještě před zobrazením pilulky, ať se ukáže rovnou u správného okna.
            self._target = self.d.capture_target()
        except Exception:
            log.exception("Nepodařilo se zjistit cílovou aplikaci.")
        with self._lock:
            self._levels.clear()
        self._set(State.STARTING, "")
        live = None
        try:
            live = self.d.make_live()
        except Exception:
            log.exception("Gemini Live se nepodařilo spustit, pojede jen Whisper.")
        self._live = live

        def on_chunk(chunk: bytes) -> None:
            if live is not None:
                live.push(chunk)

        try:
            rec = self.d.make_recorder(on_chunk, self._level)
            rec.start()
        except Exception as exc:
            log.error("Mikrofon se nepodařilo spustit: %s", type(exc).__name__)
            if live is not None:
                live.cancel()
            self._live = None
            self._fail("Mikrofon nejde spustit")
            return
        self._recorder = rec
        self._rec_started = self.d.clock()
        self._set(State.RECORDING, "")
        self.d.play(self.sounds.start)
        log.info("Nahrávání spuštěno (diktát %d).", self._counter)
        counter = self._counter

        def max_guard() -> None:
            if self._counter == counter and self._state == State.RECORDING:
                self._queue.put("max")

        t = threading.Timer(self.max_seconds, max_guard)
        t.daemon = True
        t.start()

    def _abort_recording(self) -> None:
        rec, self._recorder = self._recorder, None
        live, self._live = self._live, None
        if rec is not None:
            try:
                rec.stop()
            except Exception:
                log.exception("Chyba při zastavení mikrofonu.")
        if live is not None:
            live.cancel()

    def _fail(self, message: str) -> None:
        self.d.play(self.sounds.error)
        self._set(State.ERROR, message)

    def _stop_and_process(self) -> None:
        t_stop = self.d.clock()
        rec, self._recorder = self._recorder, None
        live, self._live = self._live, None
        self._set(State.PROCESSING, "Přepisuji")
        self.d.play(self.sounds.stop)
        audio = rec.stop() if rec is not None else np.zeros(0, dtype=np.int16)
        seconds = len(audio) / 16000.0
        peak = int(np.abs(audio).max()) if len(audio) else 0
        if seconds < MIN_SECONDS or peak < SILENCE_PEAK:
            if live is not None:
                live.cancel()
            log.info("Nahrávka %.2fs, špička %d: nic k přepisu.", seconds, peak)
            self._set(State.NOTICE, "Nic jsem neslyšel")
            return
        pcm = audio.astype(np.int16).tobytes()
        live_fut = live.finish() if live is not None else None
        whisper_fut = None
        try:
            whisper_fut = self.d.whisper(pcm, seconds)
        except Exception:
            log.exception("Whisper se nepodařilo spustit.")
        hard = self.d.whisper_timeout(seconds) + 0.5
        res = race(live_fut, whisper_fut, hard_limit=hard, clock=self.d.clock)
        if live is not None and not (live_fut and live_fut.done()):
            live.cancel()
        engine, text = res.engine, res.text
        dropped = False
        if engine == "whisper":
            text = textfix.drop_hallucinations(text)
            dropped = not text
        if not text and self.d.flash is not None:
            log.warning("Live: %s, Whisper: %s. Zkouším Gemini Flash.", res.live_status, res.whisper_status)
            try:
                text = textfix.normalize(self.d.flash(pcm, seconds) or "")
                engine = "flash" if text else None
            except Exception as exc:
                log.error("Gemini Flash selhal: %s", type(exc).__name__)
        t_text = self.d.clock()
        if not text and dropped:
            log.info("Whisper slyšel jen šum, nic se nevkládá (nahrávka=%.1fs).", seconds)
            self._set(State.NOTICE, "Nic jsem neslyšel")
            return
        if not text:
            log.error(
                "Přepis selhal: nahrávka=%.1fs live=%s whisper=%s čekání=%.2fs",
                seconds, res.live_status, res.whisper_status, t_text - t_stop,
            )
            self._fail("Přepis se nepovedl, zkuste znovu")
            return
        final = textfix.finalize(text, self.trailing_space)
        try:
            outcome = self.d.paste(final, self._target)
        except Exception as exc:
            log.error("Vložení selhalo: %s", type(exc).__name__)
            outcome = "error"
        t_end = self.d.clock()
        names = {"live": "živý přepis", "whisper": "lokální Whisper", "flash": "Gemini Flash"}
        summary = f"{t_end - t_stop:.1f} s ({names.get(engine or '', engine)})".replace(".", ",")
        with self._lock:
            self._last_summary = summary
        log.info(
            "Hotovo: vyhrál=%s nahrávka=%.1fs přepis=%.2fs vložení=%.2fs celkem=%.2fs live=%s whisper=%s znaků=%d výsledek=%s",
            engine, seconds, t_text - t_stop, t_end - t_text, t_end - t_stop,
            res.live_status, res.whisper_status, len(final), outcome,
        )
        if outcome == "pasted":
            self.d.play(self.sounds.success)
            self._set(State.DONE, f"Vloženo · {summary}")
        elif outcome == "clipboard":
            self.d.play(self.sounds.success)
            self._set(State.CLIPBOARD, "Text je ve schránce, vložte ⌘V")
        else:
            self._fail("Text je ve schránce, vložte ⌘V")
