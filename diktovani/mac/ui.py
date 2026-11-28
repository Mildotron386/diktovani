"""Viditelný stav: plovoucí pilulka dole uprostřed obrazovky a ikona v liště."""

from __future__ import annotations

import logging
import math
import subprocess
import time
from typing import Callable

import objc
from AppKit import (
    NSAttributedString,
    NSBackingStoreBuffered,
    NSBezierPath,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSImage,
    NSMakeRect,
    NSMenu,
    NSMenuItem,
    NSPanel,
    NSScreen,
    NSStatusBar,
    NSVariableStatusItemLength,
    NSView,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowCollectionBehaviorStationary,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from Foundation import NSEvent, NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer
from PyObjCTools import AppHelper

log = logging.getLogger("diktovani")

from diktovani.coordinator import Snapshot, State
from diktovani.placement import contains_point, pill_origin

PILL_H = 40.0
BOTTOM_MARGIN = 28.0
# Úrovně oken: nad běžnými okny, panely i lištou. Když pilulka přesto není vidět,
# zkusí se nejvyšší běžná úroveň (spořič obrazovky).
LEVEL_NORMAL = 101  # NSPopUpMenuWindowLevel
LEVEL_HIGH = 1000  # NSScreenSaverWindowLevel
OCCLUSION_VISIBLE = 1 << 1  # NSWindowOcclusionStateVisible
VERIFY_AFTER = 0.35
BAR_COUNT = 18

STATUS_TEXT = {
    State.IDLE: "Připraveno",
    State.STARTING: "Zapínám mikrofon",
    State.RECORDING: "Nahrávám",
    State.PROCESSING: "Přepisuji",
    State.DONE: "Vloženo",
    State.CLIPBOARD: "Ve schránce",
    State.NOTICE: "Připraveno",
    State.ERROR: "Chyba",
}

ICONS = {
    State.IDLE: "mic",
    State.STARTING: "mic",
    State.RECORDING: "mic.fill",
    State.PROCESSING: "ellipsis.circle",
    State.DONE: "checkmark.circle",
    State.CLIPBOARD: "doc.on.clipboard",
    State.NOTICE: "mic",
    State.ERROR: "exclamationmark.triangle",
}


def _attr(text: str, size: float = 13.0, color=None):
    font = NSFont.systemFontOfSize_weight_(size, 0.3)
    return NSAttributedString.alloc().initWithString_attributes_(
        text, {NSFontAttributeName: font, NSForegroundColorAttributeName: color or NSColor.whiteColor()}
    )


class PillView(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(PillView, self).initWithFrame_(frame)
        if self is None:
            return None
        self.snap = None
        self.rec_seconds = 0.0
        return self

    def isOpaque(self):
        return False

    def drawRect_(self, rect):
        snap = self.snap
        if snap is None:
            return
        b = self.bounds()
        w, h = b.size.width, b.size.height
        NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.9).set()
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(b, h / 2, h / 2).fill()
        st = snap.state
        now = time.monotonic()
        if st in (State.RECORDING, State.STARTING):
            # červená tečka
            NSColor.systemRedColor().set()
            pulse = 0.75 + 0.25 * math.sin(now * 6) if st == State.STARTING else 1.0
            NSColor.systemRedColor().colorWithAlphaComponent_(pulse).set()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(16, h / 2 - 5, 10, 10)).fill()
            # vlnka hlasu
            levels = snap.levels[-BAR_COUNT:]
            levels = [0.0] * (BAR_COUNT - len(levels)) + levels
            x = 36.0
            NSColor.whiteColor().set()
            for lv in levels:
                bh = max(3.0, min(h - 14, 3 + lv * (h - 14)))
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(x, (h - bh) / 2, 3, bh), 1.5, 1.5
                ).fill()
                x += 6
            secs = int(self.rec_seconds)
            label = _attr(f"{secs // 60}:{secs % 60:02d}", 12, NSColor.colorWithCalibratedWhite_alpha_(1, 0.7))
            label.drawAtPoint_((w - 16 - label.size().width, (h - label.size().height) / 2))
        elif st == State.PROCESSING:
            for i in range(3):
                a = 0.35 + 0.65 * max(0.0, math.sin(now * 7 - i * 0.9))
                NSColor.colorWithCalibratedWhite_alpha_(1, a).set()
                NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(18 + i * 12, h / 2 - 4, 8, 8)).fill()
            label = _attr(snap.message or "Přepisuji")
            label.drawAtPoint_((62, (h - label.size().height) / 2))
        else:
            colors = {
                State.DONE: NSColor.systemGreenColor(),
                State.CLIPBOARD: NSColor.systemBlueColor(),
                State.NOTICE: NSColor.colorWithCalibratedWhite_alpha_(1, 0.6),
                State.ERROR: NSColor.systemOrangeColor(),
            }
            colors.get(st, NSColor.whiteColor()).set()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(16, h / 2 - 5, 10, 10)).fill()
            label = _attr(snap.message)
            label.drawAtPoint_((36, (h - label.size().height) / 2))


def pill_width(snap: Snapshot) -> float:
    if snap.state in (State.RECORDING, State.STARTING):
        return 36 + BAR_COUNT * 6 + 56
    if snap.state == State.PROCESSING:
        return 62 + _attr(snap.message or "Přepisuji").size().width + 20
    return 36 + _attr(snap.message).size().width + 20


class MenuTarget(NSObject):
    def initWithActions_(self, actions):
        self = objc.super(MenuTarget, self).init()
        if self is None:
            return None
        self.actions = actions
        return self

    def openLog_(self, sender):
        self.actions["open_log"]()

    def restartApp_(self, sender):
        self.actions["restart"]()

    def quitApp_(self, sender):
        self.actions["quit"]()

    def openPermissions_(self, sender):
        self.actions["permissions"]()

    def tick_(self, timer):
        self.actions["tick"]()


class Overlay:
    def __init__(
        self,
        get_snapshot: Callable[[], Snapshot],
        get_rec_seconds: Callable[[], float],
        get_target: Callable[[], object],
        get_health: Callable[[], str],
        actions: dict[str, Callable[[], None]],
    ) -> None:
        self._get = get_snapshot
        self._rec = get_rec_seconds
        self._target_fn = get_target
        self._last_anchor = None
        self._level = LEVEL_NORMAL
        self._show_token = 0
        self._health = get_health
        actions = dict(actions)
        actions["tick"] = self._tick
        self._target = MenuTarget.alloc().initWithActions_(actions)
        self._visible = False
        self._last_state: State | None = None
        self._last_width = 0.0
        self._timer = None
        self._fast = False

        self._old_panels: list = []
        self._make_panel()

        self.status = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        self.menu = NSMenu.alloc().init()
        self.menu.setAutoenablesItems_(False)
        self.item_state = self._info_item("Připraveno")
        self.item_last = self._info_item("Zatím žádný diktát")
        self.item_health = self._info_item("Lokální Whisper: zjišťuji")
        self.menu.addItem_(self.item_state)
        self.menu.addItem_(self.item_last)
        self.menu.addItem_(self.item_health)
        self.menu.addItem_(NSMenuItem.separatorItem())
        self.menu.addItem_(self._info_item("Fn: klepnout = start/stop, podržet = mluvit"))
        self.menu.addItem_(self._info_item("Esc při nahrávání = zrušit"))
        self.menu.addItem_(NSMenuItem.separatorItem())
        self._action_item("Oprávnění v Nastavení", "openPermissions:")
        self._action_item("Otevřít log", "openLog:")
        self._action_item("Restartovat Diktování", "restartApp:")
        self._action_item("Ukončit", "quitApp:")
        self.status.setMenu_(self.menu)
        self._set_icon(State.IDLE)
        self._schedule(0.25)

    def _make_panel(self) -> None:
        """Nové okénko pilulky. Vytváří se při každém diktátu: po dnech běhu, uspání
        a přepínání ploch se staré okénko v macOS občas přestalo ukazovat (2026-11-26 až 28)."""
        old = getattr(self, "panel", None)
        if old is not None:
            old.orderOut_(None)
            # Starší okénka držet chvíli naživu, ať je macOS neuvolní uprostřed překreslení.
            self._old_panels.append(old)
            del self._old_panels[:-2]
        self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 200, PILL_H),
            NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
            NSBackingStoreBuffered,
            False,
        )
        self.panel.setReleasedWhenClosed_(False)
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(NSColor.clearColor())
        self.panel.setHasShadow_(True)
        self.panel.setIgnoresMouseEvents_(True)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setCanHide_(False)
        self._apply_window_flags()
        self.view = PillView.alloc().initWithFrame_(NSMakeRect(0, 0, 200, PILL_H))
        self.panel.setContentView_(self.view)

    def _apply_window_flags(self) -> None:
        self.panel.setLevel_(self._level)
        self.panel.setFloatingPanel_(True)
        self.panel.setCollectionBehavior_(
            NSWindowCollectionBehaviorCanJoinAllSpaces
            | NSWindowCollectionBehaviorStationary
            | NSWindowCollectionBehaviorFullScreenAuxiliary
        )

    def _verify(self, token: int, retry: bool) -> None:
        """Ověří, že pilulku opravdu vidíte. Když ne, zkusí vyšší úroveň a zapíše diagnostiku."""
        if token != self._show_token or not self._visible:
            return
        try:
            occ = int(self.panel.occlusionState())
            on_space = bool(self.panel.isOnActiveSpace())
        except Exception:
            return
        seen = bool(self.panel.isVisible()) and bool(occ & OCCLUSION_VISIBLE) and on_space
        target = self._target_fn()
        f = self.panel.frame()
        log.info(
            "Pilulka ověřena: vidět=%s aplikace=%s plocha=%s úroveň=%d pilulka=(%d,%d) okno=%s",
            "ano" if seen else "NE",
            getattr(target, "name", "?") or "?",
            "aktivní" if on_space else "jiná",
            self._level,
            f.origin.x, f.origin.y,
            tuple(int(v) for v in target.frame) if getattr(target, "frame", None) else "-",
        )
        if not seen and retry and self._level < LEVEL_HIGH:
            self._level = LEVEL_HIGH
            self._apply_window_flags()
            self.panel.orderFrontRegardless()
            AppHelper.callLater(VERIFY_AFTER, self._verify, token, False)

    def _info_item(self, title: str):
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        item.setEnabled_(False)
        return item

    def _action_item(self, title: str, selector: str) -> None:
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, "")
        item.setTarget_(self._target)
        item.setEnabled_(True)
        self.menu.addItem_(item)

    def _set_icon(self, st: State) -> None:
        button = self.status.button()
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(ICONS.get(st, "mic"), "Diktování")
        if img is not None:
            img.setTemplate_(st not in (State.RECORDING, State.ERROR))
            button.setImage_(img)
            button.setTitle_("")
        else:
            button.setTitle_("●" if st == State.RECORDING else "◦")
        tint = {State.RECORDING: NSColor.systemRedColor(), State.ERROR: NSColor.systemOrangeColor()}.get(st)
        try:
            button.setContentTintColor_(tint)
        except Exception:
            pass

    def _schedule(self, interval: float) -> None:
        if self._timer is not None:
            self._timer.invalidate()
        # Společné režimy běhové smyčky: časovač běží i když systém zrovna sleduje menu nebo tah myší.
        self._timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            interval, self._target, "tick:", None, True
        )
        NSRunLoop.mainRunLoop().addTimer_forMode_(self._timer, NSRunLoopCommonModes)
        self._fast = interval < 0.1

    def wake(self) -> None:
        """Volá se z hlavního vlákna, když se změní stav: přepne na plynulé překreslování."""
        if not self._fast:
            self._schedule(1 / 30)
        self._tick()

    def _position(self, width: float, window) -> None:
        # Obrazovka s oknem, do kterého se diktuje; bez okna ta s kurzorem myši.
        if window is not None:
            point = (window[0] + window[2] / 2, window[1] + window[3] / 2)
        else:
            mouse = NSEvent.mouseLocation()
            point = (mouse.x, mouse.y)
        screen = None
        for candidate in NSScreen.screens() or []:
            f = candidate.frame()
            if contains_point((f.origin.x, f.origin.y, f.size.width, f.size.height), *point):
                screen = candidate
                break
        screen = screen or NSScreen.mainScreen() or NSScreen.screens()[0]
        vf = screen.visibleFrame()
        visible = (vf.origin.x, vf.origin.y, vf.size.width, vf.size.height)
        x, y = pill_origin(window, visible, width, PILL_H, BOTTOM_MARGIN)
        self.panel.setFrame_display_(NSMakeRect(x, y, width, PILL_H), True)

    def _tick(self) -> None:
        snap = self._get()
        st = snap.state
        if st != self._last_state:
            self._set_icon(st)
            self.item_state.setTitle_(f"Stav: {STATUS_TEXT.get(st, st.value)}")
            if snap.last_summary:
                self.item_last.setTitle_(f"Poslední diktát: {snap.last_summary}")
            self.item_health.setTitle_(self._health())
            self._last_state = st
        if st == State.IDLE:
            if self._visible or self.panel.isVisible():
                self.panel.orderOut_(None)
            self._visible = False
            if self._fast:
                self._schedule(0.25)
            return
        if not self._visible:
            self._make_panel()
            self._last_width = 0.0
        self.view.snap = snap
        self.view.rec_seconds = self._rec()
        width = pill_width(snap)
        showing = self._visible and self.panel.isVisible()
        anchor = getattr(self._target_fn(), "frame", None)
        if not showing or abs(width - self._last_width) > 1 or anchor != self._last_anchor:
            self._last_anchor = anchor
            self._position(width, anchor)
            self.view.setFrame_(NSMakeRect(0, 0, width, PILL_H))
            self._last_width = width
        if not showing:
            # Kdyby pilulku schoval systém (přepnutí plochy, monitor), ukáže se znovu.
            first = not self._visible
            self._apply_window_flags()
            self.panel.orderFrontRegardless()
            self._visible = True
            if first:
                log.info("Pilulka zobrazena (stav %s, %s).", st.value, "u okna" if anchor else "dole na obrazovce")
                self._show_token += 1
                AppHelper.callLater(VERIFY_AFTER, self._verify, self._show_token, True)
        self.view.setNeedsDisplay_(True)


def play_sound(name: str) -> None:
    if not name:
        return
    path = f"/System/Library/Sounds/{name}.aiff"
    try:
        subprocess.Popen(["/usr/bin/afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
