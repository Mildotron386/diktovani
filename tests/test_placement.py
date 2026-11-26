from diktovani.placement import ax_to_cocoa, pill_origin

SCREEN = (0.0, 80.0, 1512.0, 862.0)  # MacBook Air, Dock dole


def test_no_window_bottom_center_of_screen():
    assert pill_origin(None, SCREEN, 200, 40, 28) == (656.0, 108.0)


def test_small_window_left_side():
    win = (100.0, 400.0, 400.0, 300.0)
    assert pill_origin(win, SCREEN, 200, 40, 28) == (200.0, 352.0)  # hned pod oknem


def test_window_below_dock_is_clamped_to_visible_area():
    win = (0.0, 0.0, 1512.0, 982.0)  # okno přes celou obrazovku
    assert pill_origin(win, SCREEN, 200, 40, 28) == (656.0, 108.0)


def test_window_partly_off_screen_stays_on_screen():
    win = (1400.0, 300.0, 600.0, 300.0)
    x, _ = pill_origin(win, SCREEN, 200, 40, 28)
    assert x == 1512 - 200 - 8


def test_ax_conversion():
    assert ax_to_cocoa(100, 50, 400, 300, 982) == (100, 632, 400, 300)


def test_window_just_above_dock_pill_inside():
    win = (100.0, 90.0, 400.0, 300.0)  # pod oknem není místo
    assert pill_origin(win, SCREEN, 200, 40, 28) == (200.0, 118.0)
