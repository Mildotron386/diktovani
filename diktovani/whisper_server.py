"""Lokální přepis přes MLX Whisper. Samostatný proces, model zůstává načtený v paměti.

Spouští ho vlastní LaunchAgent. Poslouchá jen na 127.0.0.1.
  python -m diktovani.whisper_server            # server
  python -m diktovani.whisper_server --download # jen stáhnout a zahřát model
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from diktovani.config import load_config, setup_logging

log = logging.getLogger("whisper")

PROMPT = "Dobrý den. Tohle je diktát v češtině, se správnou interpunkcí, diakritikou a velkými písmeny."
MAX_BYTES = 16000 * 2 * 600  # 10 minut

# MLX (Metal) se volá vždy z jednoho a téhož vlákna.
_mlx = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx")
_model_ready = False
_last_used = 0.0
_warm_lock = threading.Lock()
_warm_pending = False

# Po delší nečinnosti macOS odloží model z paměti a první přepis pak trvá 6 až 14 s
# (log 2026-11-25 a 26). Proto: model se zahřeje už při stisku Fn (uživatel mezitím mluví),
# drží se zahřátý i během dne a jeho paměť se zamkne proti odložení.
WARM_IF_IDLE = 45.0
KEEP_WARM_EVERY = 600.0
WIRED_LIMIT_BYTES = 3 * 1024**3


def transcribe_pcm(pcm: bytes, model: str) -> str:
    return _mlx.submit(_transcribe_pcm, pcm, model).result()


def _noise(seconds: float = 1.0) -> bytes:
    rng = np.random.default_rng(0)
    return (rng.standard_normal(int(16000 * seconds)) * 30).astype(np.int16).tobytes()


def request_warm(model: str, reason: str) -> bool:
    """Naplánuje krátký zahřívací přepis, pokud model delší dobu nepracoval. Neblokuje."""
    global _warm_pending
    with _warm_lock:
        if _warm_pending or time.monotonic() - _last_used < WARM_IF_IDLE:
            return False
        _warm_pending = True

    def job() -> None:
        global _warm_pending
        t0 = time.monotonic()
        try:
            _transcribe_pcm(_noise(0.5), model)
            log.info("Zahřátí (%s) za %.2fs.", reason, time.monotonic() - t0)
        except Exception:
            log.exception("Zahřátí selhalo.")
        finally:
            with _warm_lock:
                _warm_pending = False

    _mlx.submit(job)
    return True


def _keep_warm(model: str) -> None:
    while True:
        time.sleep(60)
        if time.monotonic() - _last_used > KEEP_WARM_EVERY:
            request_warm(model, "průběžně")


def _wire_memory() -> None:
    try:
        import mlx.core as mx

        setter = getattr(mx, "set_wired_limit", None) or mx.metal.set_wired_limit
        setter(WIRED_LIMIT_BYTES)
        log.info("Paměť modelu zamčena proti odložení (limit %d GB).", WIRED_LIMIT_BYTES // 1024**3)
    except Exception as exc:
        log.warning("Zamčení paměti modelu nejde (%s), spoléhám na zahřívání.", type(exc).__name__)


def _transcribe_pcm(pcm: bytes, model: str) -> str:
    global _last_used
    import mlx_whisper

    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=model,
        language="cs",
        task="transcribe",
        initial_prompt=PROMPT,
        condition_on_previous_text=False,
        temperature=(0.0, 0.2, 0.4),
        no_speech_threshold=0.6,
        verbose=None,
    )
    _last_used = time.monotonic()
    return (result.get("text") or "").strip()


def warm_up(model: str) -> None:
    global _model_ready
    t0 = time.monotonic()
    _mlx.submit(_wire_memory).result()
    transcribe_pcm(_noise(), model)
    _model_ready = True
    log.info("Model %s připraven za %.1fs.", model, time.monotonic() - t0)


def make_handler(model: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # bez logu požadavků
            pass

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"ok": True, "model_ready": _model_ready, "model": model})
            else:
                self._send(404, {"ok": False})

        def do_POST(self) -> None:
            if self.path.startswith("/warm"):
                reason = "probuzení" if "wake" in self.path else "stisk Fn"
                self._send(200, {"ok": True, "warming": request_warm(model, reason)})
                return
            if self.path != "/transcribe":
                self._send(404, {"ok": False})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BYTES:
                self._send(400, {"ok": False, "error": "bad length"})
                return
            pcm = self.rfile.read(length)
            t0 = time.monotonic()
            try:
                text = transcribe_pcm(pcm, model)
            except Exception as exc:
                log.exception("Přepis selhal.")
                self._send(500, {"ok": False, "error": type(exc).__name__})
                return
            log.info("Přepis: zvuk=%.1fs trvání=%.2fs znaků=%d", length / 32000, time.monotonic() - t0, len(text))
            self._send(200, {"ok": True, "text": text})

    return Handler


def main() -> None:
    setup_logging("whisper")
    cfg = load_config()
    if "--download" in sys.argv:
        logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))
        print("Stahuji a připravuji model pro lokální přepis (poprvé zhruba 1,6 GB)...", flush=True)
        warm_up(cfg.whisper_model)
        print("Model je připravený.", flush=True)
        return
    server = ThreadingHTTPServer(("127.0.0.1", cfg.whisper_port), make_handler(cfg.whisper_model))
    threading.Thread(target=warm_up, args=(cfg.whisper_model,), name="warmup", daemon=True).start()
    threading.Thread(target=_keep_warm, args=(cfg.whisper_model,), name="keepwarm", daemon=True).start()
    log.info("Whisper server běží na portu %d.", cfg.whisper_port)
    server.serve_forever()


if __name__ == "__main__":
    main()
