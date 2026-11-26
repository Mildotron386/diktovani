"""Spojení všech částí a běh aplikace v liště."""

from __future__ import annotations

import fcntl
import logging
import os
import subprocess
import sys
import threading
import time

from diktovani import __version__
from diktovani.config import APP_DIR, LOCK_FILE, LOG_DIR, WHISPER_LABEL, load_config, setup_logging

log = logging.getLogger("diktovani")

RESTART_AFTER_HOURS = 24.0
RESTART_IDLE_MINUTES = 10.0
WATCHDOG_PROCESSING_LIMIT = 60.0
HEALTH_INTERVAL = 60.0


def _single_instance():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_FILE, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.info("Diktování už běží, druhá instance končí.")
        time.sleep(30)  # launchd ji jinak hned spouští znovu
        sys.exit(0)
    return fh


def _open_settings(pane: str) -> None:
    subprocess.Popen(["/usr/bin/open", f"x-apple.systempreferences:com.apple.preference.security?{pane}"])


def _restart_whisper() -> None:
    uid = os.getuid()
    subprocess.run(["/bin/launchctl", "kickstart", "-k", f"gui/{uid}/{WHISPER_LABEL}"], timeout=10, check=False)


def main() -> None:
    setup_logging("diktovani")
    lock = _single_instance()  # noqa: F841  (drží zámek po celý běh)
    cfg = load_config()
    log.info("Diktování %s startuje (Live=%s).", __version__, "ano" if cfg.has_gemini and cfg.use_live else "ne")

    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory, NSWorkspace
    from Foundation import NSActivityUserInitiatedAllowingIdleSystemSleep, NSObject, NSProcessInfo
    from PyObjCTools import AppHelper

    import ApplicationServices
    import Quartz

    from diktovani import audio
    from diktovani.coordinator import Coordinator, Deps, Sounds, State
    from diktovani.engines import gemini
    from diktovani.engines.whisper_client import WhisperClient, timeout_for
    from diktovani.gesture import FnGesture
    from diktovani.mac import paste
    from diktovani.mac.hotkeys import HotkeyTap
    from diktovani.mac.ui import Overlay, play_sound

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)

    # Bez App Nap: macOS jinak aplikaci na pozadí brzdí a reakce se zpožďuje.
    activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        NSActivityUserInitiatedAllowingIdleSystemSleep, "Diktování čeká na klávesu Fn"
    )

    whisper = WhisperClient(cfg.whisper_port)
    loop = gemini.AsyncLoop() if cfg.has_gemini and cfg.use_live else None

    def make_live():
        if loop is None or not gemini.GeminiLive.available():
            return None
        return gemini.GeminiLive(loop, cfg.gemini_api_key, cfg.live_model)

    flash = None
    if cfg.has_gemini and cfg.use_flash_fallback:
        def flash(pcm: bytes, seconds: float) -> str:
            return gemini.flash_transcribe(cfg.gemini_api_key, cfg.flash_model, pcm, seconds)

    overlay_ref: dict = {}

    def on_change() -> None:
        ov = overlay_ref.get("overlay")
        if ov is not None:
            AppHelper.callAfter(ov.wake)

    def play(name: str) -> None:
        if cfg.sounds:
            play_sound(name)

    deps = Deps(
        make_recorder=lambda on_chunk, on_level: audio.Recorder(on_chunk, on_level, device=cfg.input_device or None),
        make_live=make_live,
        whisper=whisper.transcribe_async,
        whisper_timeout=timeout_for,
        flash=flash,
        capture_target=paste.capture_target,
        paste=paste.paste,
        play=play,
        on_change=on_change,
        warm=lambda: whisper.warm("fn"),
    )
    coord = Coordinator(deps, max_seconds=cfg.max_seconds, trailing_space=cfg.trailing_space, sounds=Sounds())

    health = {"text": "Lokální Whisper: zjišťuji", "fails": 0}

    def health_text() -> str:
        return health["text"]

    def check_whisper() -> None:
        try:
            info = whisper.health(timeout=3.0)
            health["text"] = "Lokální Whisper: připraven" if info.get("model_ready") else "Lokální Whisper: načítá model"
            health["fails"] = 0
        except Exception:
            health["fails"] += 1
            health["text"] = "Lokální Whisper: neodpovídá"
            if health["fails"] in (2, 10) or health["fails"] % 30 == 0:
                log.warning("Whisper server neodpovídá (%dx), restartuji ho.", health["fails"])
                try:
                    _restart_whisper()
                except Exception:
                    log.exception("Restart Whisper serveru selhal.")

    def background() -> None:
        started = time.monotonic()
        last_health = 0.0
        while True:
            time.sleep(2.0)
            now = time.monotonic()
            # Hlídač: zpracování nesmí viset. Kdyby přesto viselo, restart procesu.
            if coord.processing_for() > WATCHDOG_PROCESSING_LIMIT:
                log.critical("Zpracování visí přes %ds, restartuji aplikaci.", WATCHDOG_PROCESSING_LIMIT)
                logging.shutdown()
                os._exit(3)
            tap = overlay_ref.get("tap")
            if tap is not None:
                AppHelper.callAfter(tap.ensure_enabled)
            if now - last_health > HEALTH_INTERVAL:
                last_health = now
                check_whisper()
            # Čistý restart jednou denně, když se nediktuje (launchd ji hned spustí znovu).
            if (
                now - started > RESTART_AFTER_HOURS * 3600
                and coord.state == State.IDLE
                and now - coord.last_activity > RESTART_IDLE_MINUTES * 60
            ):
                log.info("Plánovaný denní restart.")
                logging.shutdown()
                os._exit(0)

    def schedule(delay: float, fn) -> None:
        AppHelper.callLater(delay, fn)

    gesture = FnGesture(on_tap=coord.toggle, on_hold_start=coord.hold_start, on_hold_end=coord.hold_end, schedule=schedule)
    tap = HotkeyTap(
        on_fn_down=gesture.fn_down,
        on_fn_up=gesture.fn_up,
        on_other_key=gesture.other_key,
        on_fallback=lambda: coord.toggle("zkratka"),
        on_escape=coord.cancel,
    )

    def open_permissions() -> None:
        _open_settings("Privacy_ListenEvent")
        _open_settings("Privacy_Accessibility")

    def restart() -> None:
        log.info("Restart z menu.")
        logging.shutdown()
        os._exit(0)

    def quit_app() -> None:
        log.info("Ukončeno z menu.")
        uid = os.getuid()
        # Bez bootout by ji launchd (KeepAlive) hned spustil znovu.
        subprocess.Popen(["/bin/launchctl", "bootout", f"gui/{uid}/cz.diktovani.app"])

    overlay = Overlay(
        get_snapshot=coord.snapshot,
        get_rec_seconds=coord.recording_seconds,
        get_anchor=lambda: getattr(coord.current_target, "frame", None),
        get_health=health_text,
        actions={
            "open_log": lambda: subprocess.Popen(["/usr/bin/open", "-a", "Console", str(LOG_DIR / "diktovani.log")]),
            "restart": restart,
            "quit": quit_app,
            "permissions": open_permissions,
        },
    )
    overlay_ref["overlay"] = overlay

    # Oprávnění: Sledování vstupu (klávesy) a Zpřístupnění (vložení Cmd+V).
    if not Quartz.CGPreflightListenEventAccess():
        Quartz.CGRequestListenEventAccess()
    trusted = ApplicationServices.AXIsProcessTrustedWithOptions(
        {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
    )
    if tap.install():
        overlay_ref["tap"] = tap
    else:
        coord._set(State.ERROR, "Povolte Sledování vstupu a restartujte")
        _open_settings("Privacy_ListenEvent")
    if not trusted:
        log.warning("Chybí oprávnění Zpřístupnění, text půjde jen do schránky.")

    class WakeObserver(NSObject):
        def didWake_(self, note):
            log.info("Mac se probudil: obnovuji mikrofon a kontroluji Whisper.")
            audio.request_reinit()
            whisper.warm("wake")
            threading.Thread(target=check_whisper, daemon=True).start()

    observer = WakeObserver.alloc().init()
    nc = NSWorkspace.sharedWorkspace().notificationCenter()
    nc.addObserver_selector_name_object_(observer, "didWake:", "NSWorkspaceDidWakeNotification", None)

    threading.Thread(target=background, name="watchdog", daemon=True).start()
    threading.Thread(target=check_whisper, daemon=True).start()
    log.info("Diktování připraveno. Fn = start/stop, Ctrl+Option+Shift+D = záloha.")
    _keep = (activity, observer, overlay, tap, gesture)  # noqa: F841
    AppHelper.runEventLoop(installInterrupt=True)


if __name__ == "__main__":
    main()
