"""Rozpoznání gesta klávesy Fn: krátký stisk = přepnout, podržení = mluv, dokud držíš.

Čistá logika bez macOS, aby šla testovat. Čas a plánovač dodává volající.
"""

from __future__ import annotations

from typing import Callable

HOLD_SECONDS = 0.4


class FnGesture:
    def __init__(
        self,
        on_tap: Callable[[], None],
        on_hold_start: Callable[[], None],
        on_hold_end: Callable[[], None],
        schedule: Callable[[float, Callable[[], None]], None],
    ) -> None:
        self._on_tap = on_tap
        self._on_hold_start = on_hold_start
        self._on_hold_end = on_hold_end
        self._schedule = schedule
        self._down = False
        self._combo = False
        self._holding = False
        self._token = 0

    def fn_down(self) -> None:
        if self._down:
            return
        self._down = True
        self._combo = False
        self._holding = False
        self._token += 1
        token = self._token
        self._schedule(HOLD_SECONDS, lambda: self._hold_check(token))

    def other_key(self) -> None:
        """Jiná klávesa během držení Fn (Fn+šipka apod.) gesto zruší."""
        if self._down and not self._holding:
            self._combo = True

    def fn_up(self) -> None:
        if not self._down:
            return
        self._down = False
        if self._holding:
            self._holding = False
            self._on_hold_end()
        elif not self._combo:
            self._on_tap()

    def _hold_check(self, token: int) -> None:
        if self._down and token == self._token and not self._combo:
            self._holding = True
            self._on_hold_start()
