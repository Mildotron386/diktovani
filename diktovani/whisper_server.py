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


def transcribe_pcm(pcm: bytes, model: str) -> str:
    return _mlx.submit(_transcribe_pcm, pcm, model).result()


def _transcribe_pcm(pcm: bytes, model: str) -> str:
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
    return (result.get("text") or "").strip()


def warm_up(model: str) -> None:
    global _model_ready
    t0 = time.monotonic()
    rng = np.random.default_rng(0)
    noise = (rng.standard_normal(16000) * 30).astype(np.int16).tobytes()
    transcribe_pcm(noise, model)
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
    log.info("Whisper server běží na portu %d.", cfg.whisper_port)
    server.serve_forever()


if __name__ == "__main__":
    main()
