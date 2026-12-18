import os
import queue
import struct
import sys
import time
import zlib

import pytest

from fancontrol.tray_linux import LinuxTray, menu_event_for, png_bytes, render_digits


def ink(px):
    return sum(1 for i in range(3, len(px), 4) if px[i])


def test_render_digits_is_transparent_and_colored():
    px = render_digits("67", (210, 153, 34), size=32)
    assert len(px) == 32 * 32 * 4
    alphas = px[3::4]
    assert 0 < ink(px) < 32 * 32 and min(alphas) == 0 and max(alphas) == 255
    i = next(i for i in range(3, len(px), 4) if px[i] == 255) - 3
    assert tuple(px[i:i + 3]) == (210, 153, 34)


def test_different_values_give_different_icons():
    a, b = render_digits("67", (255, 255, 255), 32), render_digits("91", (255, 255, 255), 32)
    assert a != b
    assert ink(render_digits("--", (255, 255, 255), 32)) < ink(render_digits("88", (255, 255, 255), 32))


def test_png_roundtrip():
    w, h = 4, 3
    rgba = bytes(range(w * h * 4))
    data = png_bytes(w, h, rgba)
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (w, h)
    idat_len = struct.unpack(">I", data[33:37])[0]
    raw = zlib.decompress(data[41:41 + idat_len])
    rows = [raw[y * (w * 4 + 1) + 1:(y + 1) * (w * 4 + 1)] for y in range(h)]
    assert b"".join(rows) == rgba


def test_menu_events():
    assert menu_event_for(("preset", "quiet")) == ("preset", "quiet")
    assert menu_event_for(("preset", "custom")) == ("mode", "smart")
    assert menu_event_for(("mode", "bios")) == ("mode", "bios")


def _appindicator_available():
    if sys.platform != "linux" or not os.environ.get("DISPLAY") or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return False
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("AyatanaAppIndicator3", "0.1")
        return True
    except (ImportError, ValueError):
        return False


@pytest.mark.skipif(not _appindicator_available(), reason="需要 Linux 桌面、D-Bus 與 AyatanaAppIndicator3")
def test_real_indicator_menu_and_icon_updates():
    q = queue.Queue()
    t = LinuxTray(q)
    assert t.start_and_wait(), t.reason
    try:
        first = t.ind.get_icon()
        t.update("77", "#f0883e", "FanControl\nCPU 77°C")
        time.sleep(0.5)
        assert t.ind.get_icon() != first and os.path.exists(t.ind.get_icon())
        t.set_menu_state("smart", True, "performance")       # 同步狀態不應送出事件
        time.sleep(0.3)
        assert q.empty()
        t.GLib.idle_add(lambda: t._items[("preset", "quiet")].activate() and False)
        time.sleep(0.3)
        assert q.get_nowait() == ("preset", "quiet")
    finally:
        t.stop()
    assert not t.is_alive()
