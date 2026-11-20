"""Globální klávesy přes CGEventTap (jen poslech, nic nepohlcuje).

- Fn / Globe: klepnutí = přepnout, podržení = mluv, dokud držíš.
- Ctrl + Option + Shift + D: záložní přepnutí.
- Esc během nahrávání: zrušit.

macOS tap občas sám vypne (když callback chvíli neodpoví). Tady se hned znovu zapne,
a hlídač ho navíc každých pár sekund kontroluje. Dřív to byla typická příčina
"po pár dnech klávesa nereaguje".
"""

from __future__ import annotations

import logging
from typing import Callable

import Quartz

log = logging.getLogger("diktovani")

KEY_FN = 63
KEY_D = 2
KEY_ESC = 53

_FLAG_FN = Quartz.kCGEventFlagMaskSecondaryFn
_FLAG_CTRL = Quartz.kCGEventFlagMaskControl
_FLAG_ALT = Quartz.kCGEventFlagMaskAlternate
_FLAG_SHIFT = Quartz.kCGEventFlagMaskShift
_FLAG_CMD = Quartz.kCGEventFlagMaskCommand


class HotkeyTap:
    def __init__(
        self,
        on_fn_down: Callable[[], None],
        on_fn_up: Callable[[], None],
        on_other_key: Callable[[], None],
        on_fallback: Callable[[], None],
        on_escape: Callable[[], None],
    ) -> None:
        self._fn_down = on_fn_down
        self._fn_up = on_fn_up
        self._other = on_other_key
        self._fallback = on_fallback
        self._escape = on_escape
        self._fn_pressed = False
        self._tap = None
        self._source = None
        self.reenabled = 0

    def install(self) -> bool:
        mask = Quartz.CGEventMaskBit(Quartz.kCGEventFlagsChanged) | Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
        self._tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap,
            Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionListenOnly,
            mask,
            self._callback,
            None,
        )
        if self._tap is None:
            log.error("Klávesnici nejde sledovat: chybí oprávnění Sledování vstupu.")
            return False
        self._source = Quartz.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), self._source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(self._tap, True)
        log.info("Sledování kláves běží.")
        return True

    def ensure_enabled(self) -> None:
        if self._tap is not None and not Quartz.CGEventTapIsEnabled(self._tap):
            Quartz.CGEventTapEnable(self._tap, True)
            self.reenabled += 1
            log.warning("Sledování kláves bylo vypnuté systémem, znovu zapnuto.")

    def _callback(self, proxy, event_type, event, refcon):
        try:
            if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                if self._tap is not None:
                    Quartz.CGEventTapEnable(self._tap, True)
                    self.reenabled += 1
                log.warning("Sledování kláves vypnuto systémem (typ %s), znovu zapnuto.", event_type)
                return event
            keycode = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
            flags = Quartz.CGEventGetFlags(event)
            if event_type == Quartz.kCGEventFlagsChanged:
                if keycode == KEY_FN:
                    pressed = bool(flags & _FLAG_FN)
                    if pressed and not self._fn_pressed:
                        self._fn_pressed = True
                        self._fn_down()
                    elif not pressed and self._fn_pressed:
                        self._fn_pressed = False
                        self._fn_up()
                elif self._fn_pressed:
                    self._other()
            elif event_type == Quartz.kCGEventKeyDown:
                if self._fn_pressed:
                    self._other()
                if keycode == KEY_ESC:
                    self._escape()
                elif keycode == KEY_D:
                    wanted = _FLAG_CTRL | _FLAG_ALT | _FLAG_SHIFT
                    if flags & wanted == wanted and not flags & _FLAG_CMD:
                        repeat = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat)
                        if not repeat:
                            self._fallback()
        except Exception:
            log.exception("Chyba při zpracování klávesy.")
        return event
