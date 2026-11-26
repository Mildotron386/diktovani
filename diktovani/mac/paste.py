"""Vložení textu pod kurzor: schránka + Cmd+V, pak obnova původní schránky."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import Quartz
from AppKit import NSPasteboard, NSPasteboardTypeString, NSWorkspace

log = logging.getLogger("diktovani")

KEY_V = 9
RESTORE_AFTER = 1.5


@dataclass
class Target:
    pid: int
    name: str
    frame: tuple[float, float, float, float] | None = None  # okno v souřadnicích Cocoa


AX_TIMEOUT = 0.2


def _ax_point(value, kind):
    import ApplicationServices as AS

    ok, point = AS.AXValueGetValue(value, kind, None)
    return point if ok else None


def focused_window_frame(pid: int):
    """Rámeček okna, do kterého se píše. None, když ho aplikace neprozradí (pak dole na obrazovce)."""
    try:
        import ApplicationServices as AS
        from AppKit import NSScreen

        from diktovani.placement import ax_to_cocoa

        app = AS.AXUIElementCreateApplication(pid)
        AS.AXUIElementSetMessagingTimeout(app, AX_TIMEOUT)
        err, window = AS.AXUIElementCopyAttributeValue(app, AS.kAXFocusedWindowAttribute, None)
        if err != 0 or window is None:
            return None
        err, pos = AS.AXUIElementCopyAttributeValue(window, AS.kAXPositionAttribute, None)
        err2, size = AS.AXUIElementCopyAttributeValue(window, AS.kAXSizeAttribute, None)
        if err != 0 or err2 != 0 or pos is None or size is None:
            return None
        point_type = getattr(AS, "kAXValueTypeCGPoint", None) or AS.kAXValueCGPointType
        size_type = getattr(AS, "kAXValueTypeCGSize", None) or AS.kAXValueCGSizeType
        p = _ax_point(pos, point_type)
        s = _ax_point(size, size_type)
        if p is None or s is None:
            return None
        primary_h = NSScreen.screens()[0].frame().size.height
        return ax_to_cocoa(float(p.x), float(p.y), float(s.width), float(s.height), float(primary_h))
    except Exception as exc:
        log.info("Okno pro pilulku nezjištěno (%s), pilulka bude dole na obrazovce.", type(exc).__name__)
        return None


def capture_target() -> Target | None:
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    pid = int(app.processIdentifier())
    return Target(pid=pid, name=str(app.localizedName() or ""), frame=focused_window_frame(pid))


def _snapshot_clipboard(pb) -> list[tuple[str, bytes]]:
    """Uloží všechny typy první položky (text, obrázek, soubor), aby šlo vrátit vše."""
    saved: list[tuple[str, bytes]] = []
    items = pb.pasteboardItems() or []
    if not items:
        return saved
    item = items[0]
    for t in item.types() or []:
        data = item.dataForType_(t)
        if data is not None:
            saved.append((str(t), bytes(data)))
    return saved


def _restore_clipboard(pb, saved: list[tuple[str, bytes]]) -> None:
    from AppKit import NSPasteboardItem
    from Foundation import NSData

    pb.clearContents()
    if not saved:
        return
    item = NSPasteboardItem.alloc().init()
    for t, data in saved:
        item.setData_forType_(NSData.dataWithBytes_length_(data, len(data)), t)
    pb.writeObjects_([item])


def _cmd_v() -> None:
    src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
    down = Quartz.CGEventCreateKeyboardEvent(src, KEY_V, True)
    up = Quartz.CGEventCreateKeyboardEvent(src, KEY_V, False)
    Quartz.CGEventSetFlags(down, Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventSetFlags(up, Quartz.kCGEventFlagMaskCommand)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
    time.sleep(0.01)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)


def paste(text: str, target: Target | None) -> str:
    """Vrací 'pasted' (vloženo) nebo 'clipboard' (cíl se změnil, text zůstal ve schránce)."""
    pb = NSPasteboard.generalPasteboard()
    current = capture_target()
    same_target = target is None or (current is not None and current.pid == target.pid)
    saved = _snapshot_clipboard(pb) if same_target else []
    pb.clearContents()
    pb.setString_forType_(text, NSPasteboardTypeString)
    our_change = pb.changeCount()
    if not same_target:
        log.info("Aktivní aplikace se změnila, text zůstává ve schránce.")
        return "clipboard"
    time.sleep(0.03)
    _cmd_v()

    def restore() -> None:
        try:
            if pb.changeCount() == our_change:
                _restore_clipboard(pb, saved)
        except Exception:
            log.exception("Obnova schránky selhala.")

    t = threading.Timer(RESTORE_AFTER, restore)
    t.daemon = True
    t.start()
    return "pasted"
