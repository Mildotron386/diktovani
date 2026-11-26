"""Testy čisté logiky (běží i bez macOS): python -m pytest tests"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future

import numpy as np

from diktovani import textfix
from diktovani.coordinator import Coordinator, Deps, State
from diktovani.engines.live_transcript import LiveTranscript
from diktovani.gesture import FnGesture
from diktovani.race import race


# ---------- závod ----------

def _done(value=None, exc=None) -> Future:
    f: Future = Future()
    if exc is not None:
        f.set_exception(exc)
    else:
        f.set_result(value)
    return f


def _later(delay: float, value=None, exc=None) -> Future:
    f: Future = Future()

    def run():
        time.sleep(delay)
        if exc is not None:
            f.set_exception(exc)
        else:
            f.set_result(value)

    threading.Thread(target=run, daemon=True).start()
    return f


def test_live_wins_when_first():
    r = race(_done("živě"), _later(0.5, "whisper"))
    assert (r.engine, r.text) == ("live", "živě")


def test_live_preferred_within_grace():
    r = race(_later(0.15, "živě"), _done("whisper"), grace=0.4)
    assert r.engine == "live"


def test_whisper_wins_when_live_slow():
    t0 = time.monotonic()
    r = race(_later(2.0, "živě"), _later(0.05, "whisper"), grace=0.2)
    assert r.engine == "whisper"
    assert time.monotonic() - t0 < 0.6


def test_whisper_wins_when_live_fails():
    r = race(_done(exc=RuntimeError("503")), _later(0.05, "whisper"))
    assert r.engine == "whisper"
    assert r.live_status.startswith("chyba")


def test_live_used_when_whisper_down():
    r = race(_later(0.2, "živě"), _done(exc=ConnectionRefusedError()), live_max=1.0)
    assert r.engine == "live"


def test_both_fail_fast():
    t0 = time.monotonic()
    r = race(_done(exc=RuntimeError()), _done(exc=RuntimeError()))
    assert r.engine is None and time.monotonic() - t0 < 0.2


def test_hard_limit_never_hangs():
    t0 = time.monotonic()
    r = race(Future(), Future(), hard_limit=0.3)
    assert r.engine is None and time.monotonic() - t0 < 0.6


def test_whisper_failed_live_hanging_respects_live_max():
    t0 = time.monotonic()
    r = race(Future(), _done(exc=RuntimeError()), live_max=0.3, hard_limit=5)
    assert r.engine is None and time.monotonic() - t0 < 0.6


def test_no_live_configured():
    r = race(None, _done("whisper"))
    assert r.engine == "whisper" and r.live_status == "vypnuto"


# ---------- Live přepis ----------

def test_live_not_ready_without_server_signal():
    t = LiveTranscript()
    t.add("Ahoj", True, 1.0)
    t.mark_stream_end(2.0)
    assert not t.ready(10.0)  # bez signálu po konci se nehádá


def test_live_ready_after_turn_complete():
    t = LiveTranscript()
    t.add("Ahoj ", False, 1.0)
    t.mark_stream_end(1.1)
    t.add("světe", False, 1.2)
    t.mark_turn_complete(1.3)
    assert t.ready(1.3) and t.text() == "Ahoj světe"


def test_live_ready_after_finished_settle():
    t = LiveTranscript()
    t.mark_stream_end(1.0)
    t.add("Dobrý den.", True, 1.2)
    assert not t.ready(1.21)
    assert t.ready(1.3)


def test_live_cumulative_final_replaces():
    t = LiveTranscript()
    t.add("Dobrý ", False, 1.0)
    t.add("den", False, 1.1)
    t.mark_stream_end(1.2)
    t.add("Dobrý den.", True, 1.3)
    assert t.text() == "Dobrý den."


def test_live_delta_final_appends():
    t = LiveTranscript()
    t.add("Dnes je hezky a zítra bude ", False, 1.0)
    t.mark_stream_end(1.2)
    t.add("pršet.", True, 1.3)
    assert t.text() == "Dnes je hezky a zítra bude pršet."


def test_live_turn_complete_before_end_ignored():
    t = LiveTranscript()
    t.add("První.", True, 1.0)
    t.mark_turn_complete(1.1)
    t.add("Druhá", False, 2.0)
    t.mark_stream_end(2.1)
    assert not t.ready(2.2)


# ---------- gesto Fn ----------

class _Sched:
    def __init__(self):
        self.jobs = []

    def __call__(self, delay, fn):
        self.jobs.append(fn)

    def fire(self):
        jobs, self.jobs = self.jobs, []
        for j in jobs:
            j()


def _gesture():
    ev = []
    s = _Sched()
    g = FnGesture(lambda: ev.append("tap"), lambda: ev.append("hold"), lambda: ev.append("end"), s)
    return g, s, ev


def test_tap():
    g, s, ev = _gesture()
    g.fn_down(); g.fn_up(); s.fire()
    assert ev == ["tap"]


def test_hold():
    g, s, ev = _gesture()
    g.fn_down(); s.fire(); g.fn_up()
    assert ev == ["hold", "end"]


def test_combo_ignored():
    g, s, ev = _gesture()
    g.fn_down(); g.other_key(); s.fire(); g.fn_up()
    assert ev == []


# ---------- text ----------

def test_hallucination_removed():
    assert textfix.drop_hallucinations("Ahoj. Titulky vytvořil JohnyX") == "Ahoj."
    assert textfix.drop_hallucinations("Děkuji za sledování.") == ""
    assert textfix.drop_hallucinations("Napiš na seznam.cz") == "Napiš na seznam.cz"


def test_finalize_no_dashes_and_space():
    assert textfix.finalize("a — b", True) == "a - b "
    assert textfix.finalize("", True) == ""


# ---------- koordinátor ----------

class FakeRecorder:
    def __init__(self, audio):
        self.audio = audio

    def start(self):
        pass

    def stop(self):
        return self.audio


def _coord(audio, whisper_result="text", whisper_exc=None, flash=None, paste_result="pasted"):
    pasted = []
    played = []

    def whisper(pcm, seconds):
        return _done(exc=whisper_exc) if whisper_exc else _done(whisper_result)

    deps = Deps(
        make_recorder=lambda c, l: FakeRecorder(audio),
        make_live=lambda: None,
        whisper=whisper,
        whisper_timeout=lambda s: 1.0,
        flash=flash,
        capture_target=lambda: None,
        paste=lambda text, target: (pasted.append(text), paste_result)[1],
        play=played.append,
    )
    return Coordinator(deps, trailing_space=False), pasted, played


def _wait_state(c, states, timeout=2.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if c.state in states:
            return c.state
        time.sleep(0.01)
    return c.state


def _speech(seconds=1.0):
    return (np.sin(np.arange(int(16000 * seconds)) / 5) * 3000).astype(np.int16)


def test_full_dictation_pastes():
    c, pasted, played = _coord(_speech())
    c.toggle(); assert _wait_state(c, {State.RECORDING}) == State.RECORDING
    c.toggle(); assert _wait_state(c, {State.DONE}) == State.DONE
    assert pasted == ["text"] and played == ["Tink", "Pop", "Glass"]


def test_silence_is_not_sent():
    c, pasted, _ = _coord(np.zeros(16000, dtype=np.int16))
    c.toggle(); _wait_state(c, {State.RECORDING})
    c.toggle(); assert _wait_state(c, {State.NOTICE}) == State.NOTICE
    assert pasted == []


def test_whisper_down_uses_flash():
    c, pasted, _ = _coord(_speech(), whisper_exc=ConnectionRefusedError(), flash=lambda pcm, s: "z flash")
    c.toggle(); _wait_state(c, {State.RECORDING})
    c.toggle(); _wait_state(c, {State.DONE})
    assert pasted == ["z flash"]


def test_everything_fails_returns_to_error_not_hang():
    def bad_flash(pcm, s):
        raise RuntimeError("503")

    c, pasted, played = _coord(_speech(), whisper_exc=RuntimeError(), flash=bad_flash)
    c.toggle(); _wait_state(c, {State.RECORDING})
    c.toggle(); assert _wait_state(c, {State.ERROR}) == State.ERROR
    assert pasted == [] and played[-1] == "Basso"


def test_toggle_ignored_while_processing():
    slow: Future = Future()
    deps_holder = {}

    def whisper(pcm, seconds):
        return slow

    deps = Deps(
        make_recorder=lambda c, l: FakeRecorder(_speech()),
        make_live=lambda: None,
        whisper=whisper,
        whisper_timeout=lambda s: 2.0,
        flash=None,
        capture_target=lambda: None,
        paste=lambda t, g: "pasted",
        play=lambda n: None,
    )
    c = Coordinator(deps)
    c.toggle(); _wait_state(c, {State.RECORDING})
    c.toggle(); _wait_state(c, {State.PROCESSING})
    c.toggle()  # během zpracování se ignoruje
    slow.set_result("hotovo")
    assert _wait_state(c, {State.DONE}) == State.DONE
    time.sleep(0.1)
    assert c.state == State.DONE
    deps_holder.clear()


def test_short_hold_keeps_recording():
    c, pasted, _ = _coord(_speech())
    c.hold_start(); _wait_state(c, {State.RECORDING})
    c.hold_end(); time.sleep(0.1)
    assert c.state == State.RECORDING
    c.toggle(); _wait_state(c, {State.DONE})
    assert pasted == ["text"]


def test_cancel():
    c, pasted, _ = _coord(_speech())
    c.toggle(); _wait_state(c, {State.RECORDING})
    c.cancel(); assert _wait_state(c, {State.NOTICE}) == State.NOTICE
    assert pasted == []


def test_warm_called_on_start():
    warmed = []
    deps = Deps(
        make_recorder=lambda c, l: FakeRecorder(_speech()),
        make_live=lambda: None,
        whisper=lambda pcm, s: _done("text"),
        whisper_timeout=lambda s: 1.0,
        flash=None,
        capture_target=lambda: None,
        paste=lambda t, g: "pasted",
        play=lambda n: None,
        warm=lambda: warmed.append(1),
    )
    c = Coordinator(deps)
    c.toggle(); _wait_state(c, {State.RECORDING})
    assert warmed == [1]


def test_hallucination_only_is_notice_not_error():
    def bad_flash(pcm, s):
        raise RuntimeError("503")

    c, pasted, played = _coord(_speech(), whisper_result="Titulky vytvořil JohnyX", flash=bad_flash)
    c.toggle(); _wait_state(c, {State.RECORDING})
    c.toggle(); assert _wait_state(c, {State.NOTICE}) == State.NOTICE
    assert pasted == [] and "Basso" not in played
