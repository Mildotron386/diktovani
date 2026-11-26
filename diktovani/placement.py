"""Kam umístit pilulku. Čistá geometrie (souřadnice Cocoa: počátek vlevo dole)."""

from __future__ import annotations

Rect = tuple[float, float, float, float]  # x, y, šířka, výška

EDGE = 8.0


def ax_to_cocoa(x: float, y: float, w: float, h: float, primary_height: float) -> Rect:
    """Zpřístupnění (AX) počítá od levého horního rohu hlavní obrazovky, Cocoa od levého dolního."""
    return (x, primary_height - y - h, w, h)


def contains_point(rect: Rect, px: float, py: float) -> bool:
    x, y, w, h = rect
    return x <= px < x + w and y <= py < y + h


def pill_origin(window: Rect | None, visible: Rect, width: float, height: float, margin: float) -> tuple[float, float]:
    """U spodního okraje okna, do kterého se diktuje. Bez okna dole uprostřed obrazovky.

    Pilulka nikdy nevyleze z viditelné plochy obrazovky (mimo lištu a Dock).
    """
    vx, vy, vw, vh = visible
    if window is None or window[2] < 60 or window[3] < 60:
        return (vx + (vw - width) / 2, vy + margin)
    wx, wy, ww, wh = window
    x = wx + (ww - width) / 2
    if wy - vy >= height + 2 * EDGE:
        # Pod oknem je místo: pilulka hned pod ním, nezakrývá text.
        y = wy - height - EDGE
    else:
        # Okno sahá ke spodku obrazovky: pilulka uvnitř u jeho spodního okraje.
        y = max(wy, vy) + margin
    x = min(max(x, vx + EDGE), vx + vw - width - EDGE)
    y = min(max(y, vy + EDGE), vy + vh - height - EDGE)
    return (x, y)
