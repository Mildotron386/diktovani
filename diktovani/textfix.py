"""Úprava hotového přepisu před vložením."""

from __future__ import annotations

import re

# Známé halucinace Whisperu na tichu nebo šumu (česká titulková data).
_TITULKY = re.compile(r"titulky\s+(vytvořil|vytvořila|připravil|připravila|přeložil|přeložila)\b[^.!?\n]*[.!?]?", re.I)
# Celý výstup jen z jedné z těchto frází je téměř jistě halucinace.
_WHOLE = {
    "děkuji za pozornost",
    "děkujeme za pozornost",
    "děkuji za sledování",
    "děkujeme za sledování",
    "konec",
}


def drop_hallucinations(text: str) -> str:
    out = normalize(_TITULKY.sub("", text))
    if re.sub(r"[^\w ]", "", out).strip().lower() in _WHOLE:
        return ""
    return out


def normalize(text: str) -> str:
    text = text.replace("—", "-").replace("–", "-")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.strip().splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def finalize(text: str, trailing_space: bool) -> str:
    text = normalize(text)
    if text and trailing_space:
        text += " "
    return text
