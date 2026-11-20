"""Skládání přepisu z Gemini Live zpráv. Čistá logika, testovatelná bez sítě.

Pravidlo bezpečnosti: přepis z Live se prohlásí za hotový jen po pozitivním signálu
ze serveru po konci zvuku (segment `finished` nebo `turn_complete`). Bez signálu se
nikdy nehádá podle ticha, aby se neztratila poslední slova; místo toho vyhraje Whisper.
"""

from __future__ import annotations

from dataclasses import dataclass, field

FINISH_SETTLE_SECONDS = 0.08


@dataclass
class LiveTranscript:
    segments: list[str] = field(default_factory=list)
    current: str = ""
    stream_end_at: float | None = None
    finished_after_end_at: float | None = None
    turn_complete_after_end: bool = False
    last_message_at: float = 0.0
    messages: int = 0
    finished_count: int = 0
    replaced_count: int = 0

    def add(self, text: str | None, finished: bool, now: float) -> None:
        self.messages += 1
        self.last_message_at = now
        if text:
            if finished and self.current and len(text.strip()) >= 0.8 * len(self.current.strip()):
                # Finální zpráva nese celý segment, ne jen přírůstek.
                self.current = text
                self.replaced_count += 1
            else:
                self.current += text
        if finished:
            self.finished_count += 1
            if self.current.strip():
                self.segments.append(self.current.strip())
            self.current = ""
            if self.stream_end_at is not None:
                self.finished_after_end_at = now

    def mark_stream_end(self, now: float) -> None:
        if self.stream_end_at is None:
            self.stream_end_at = now

    def mark_turn_complete(self, now: float) -> None:
        self.last_message_at = now
        if self.stream_end_at is not None:
            self.turn_complete_after_end = True
            if self.current.strip():
                self.segments.append(self.current.strip())
                self.current = ""

    def ready(self, now: float) -> bool:
        if self.stream_end_at is None or not self.segments:
            return False
        if self.turn_complete_after_end:
            return True
        if self.finished_after_end_at is not None and not self.current.strip():
            return now - self.last_message_at >= FINISH_SETTLE_SECONDS
        return False

    def text(self) -> str:
        return " ".join(s for s in self.segments if s)

    def stats(self) -> str:
        return (
            f"zprávy={self.messages} segmenty={len(self.segments)} finished={self.finished_count} "
            f"nahrazeno={self.replaced_count} rozpracováno={'ano' if self.current.strip() else 'ne'} "
            f"turn_complete={'ano' if self.turn_complete_after_end else 'ne'}"
        )
