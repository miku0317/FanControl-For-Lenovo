"""Linux 通知列圖示（AppIndicator／StatusNotifierItem）。

使用 python3-gi 與 AyatanaAppIndicator3（或舊的 AppIndicator3），在自己的執行緒執行 GTK 主迴圈，
透過佇列把選單事件交給 Tk 主視窗；對外提供與 Windows 的 TrayIcon 相同的介面
（start_and_wait、update、balloon、set_menu_state、stop），所以主視窗不需要區分平台。
圖示是即時繪製的溫度數字（七段顯示器字形），只用標準函式庫產生 PNG。
"""

import os
import shutil
import struct
import subprocess
import threading
import zlib

from .tray import TrayIcon, tray_text_rgb
from .version import APP_NAME

# 七段顯示器：a 上、b 右上、c 右下、d 下、e 左下、f 左上、g 中
SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc", "5": "afgcd",
            "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg", "-": "g"}


def render_digits(text, rgb, size=64, ss=4):
    """把溫度文字畫成 size×size 的 RGBA（透明背景），以 ss 倍超取樣做反鋸齒。"""
    text = "".join(c for c in str(text) if c in SEGMENTS)[:3] or "-"
    big = size * ss
    cov = bytearray(big * big)                           # 超取樣的覆蓋遮罩
    n = len(text)
    margin, gap = big * 0.04, big * 0.07
    ch = big * 0.80                                       # 字高
    cw = min((big - 2 * margin - gap * (n - 1)) / n, ch * 0.62)
    t = max(ss, cw * 0.29)                                # 筆畫粗細（通知列約 22 像素，要夠粗）
    x = (big - (cw * n + gap * (n - 1))) / 2
    y = (big - ch) / 2

    def rect(x0, y0, w, h):
        xa, xb = max(0, int(round(x0))), min(big, int(round(x0 + w)))
        ya, yb = max(0, int(round(y0))), min(big, int(round(y0 + h)))
        if xa >= xb:
            return
        row = b"\x01" * (xb - xa)
        for yy in range(ya, yb):
            cov[yy * big + xa:yy * big + xb] = row
    for c in text:
        half = ch / 2
        boxes = {"a": (x, y, cw, t), "g": (x, y + half - t / 2, cw, t), "d": (x, y + ch - t, cw, t),
                 "f": (x, y, t, half + t / 2), "b": (x + cw - t, y, t, half + t / 2),
                 "e": (x, y + half - t / 2, t, half + t / 2), "c": (x + cw - t, y + half - t / 2, t, half + t / 2)}
        for s in SEGMENTS[c]:
            rect(*boxes[s])
        x += cw + gap
    r, g, b = rgb
    out = bytearray(size * size * 4)
    area = ss * ss
    for oy in range(size):
        rows = [cov[(oy * ss + k) * big:(oy * ss + k + 1) * big] for k in range(ss)]
        for ox in range(size):
            s = sum(sum(row[ox * ss:(ox + 1) * ss]) for row in rows)
            if s:
                i = (oy * size + ox) * 4
                out[i:i + 4] = bytes((r, g, b, s * 255 // area))
    return out


def png_bytes(width, height, rgba):
    """把 RGBA 像素編碼成 PNG（標準函式庫 zlib）。"""
    raw = b"".join(b"\x00" + bytes(rgba[y * width * 4:(y + 1) * width * 4]) for y in range(height))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _sni_host_missing_on_gnome(Gio, GLib):
    """GNOME 預設沒有通知列：沒裝 AppIndicator 擴充套件時，StatusNotifierWatcher 不存在。"""
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "gnome" not in desktop:
        return False
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                            "NameHasOwner", GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
                            None, Gio.DBusCallFlags.NONE, 2000, None)
        return not res.unpack()[0]
    except Exception:  # noqa: BLE001
        return False


class LinuxTray(threading.Thread):
    """Linux 通知列圖示；介面與 Windows 的 TrayIcon 相同。"""
    MENU = TrayIcon.MENU

    def __init__(self, events):
        super().__init__(daemon=True)
        self.events = events
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.ok = False
        self.reason = ""
        self._text, self._color, self._tip = "--", "#8b93a1", APP_NAME
        self._mode, self._can, self._preset = "bios", True, "balanced"
        self._seq = 0
        self._syncing = False
        self._items = {}
        self._dir = None

    # ---- 給 Tk 執行緒呼叫 ----
    def start_and_wait(self, timeout=8.0):
        self.start()
        self.ready.wait(timeout)
        return self.ok

    def update(self, text, color, tip):
        with self.lock:
            icon_changed = (text, color) != (self._text, self._color)
            tip_changed = tip != self._tip
            self._text, self._color, self._tip = text, color, tip
        if self.ok and icon_changed:
            self.GLib.idle_add(self._apply_icon)
        elif self.ok and tip_changed:
            self.GLib.idle_add(self._apply_title)

    def balloon(self, title, msg, warn=False):
        if shutil.which("notify-send"):
            try:
                subprocess.Popen(["notify-send", "-a", APP_NAME, "-u", "critical" if warn else "normal",
                                  "-i", "dialog-warning" if warn else "utilities-system-monitor",
                                  title, msg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def set_menu_state(self, mode, can_control, preset="balanced"):
        with self.lock:
            changed = (mode, can_control, preset) != (self._mode, self._can, self._preset)
            self._mode, self._can, self._preset = mode, can_control, preset
        if self.ok and changed:
            self.GLib.idle_add(self._sync_menu)

    def stop(self):
        if self.ok:
            self.ok = False
            self.GLib.idle_add(self.Gtk.main_quit)
            self.join(2)

    # ---- GTK 執行緒 ----
    def run(self):
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            try:
                gi.require_version("AyatanaAppIndicator3", "0.1")
                from gi.repository import AyatanaAppIndicator3 as AI
            except (ValueError, ImportError):
                gi.require_version("AppIndicator3", "0.1")
                from gi.repository import AppIndicator3 as AI
            from gi.repository import Gio, GLib, Gtk
        except (ImportError, ValueError) as e:
            self.reason = f"缺少 python3-gi 或 AyatanaAppIndicator3（{e}）"
            self.ready.set()
            return
        try:
            if not Gtk.init_check(None)[0]:
                raise OSError("無法連線到桌面（沒有圖形顯示）")
            if _sni_host_missing_on_gnome(Gio, GLib):
                raise OSError("GNOME 桌面沒有通知列：請安裝「AppIndicator and KStatusNotifierItem Support」擴充套件")
            import tempfile
            self._dir = tempfile.mkdtemp(prefix="fancontrol-tray-",
                                         dir=os.environ.get("XDG_RUNTIME_DIR") or None)
            self.Gtk, self.GLib = Gtk, GLib
            path = self._write_icon()
            ind = AI.Indicator.new("fancontrol", path, AI.IndicatorCategory.HARDWARE)
            ind.set_status(AI.IndicatorStatus.ACTIVE)
            ind.set_title(APP_NAME)
            self.ind = ind
            self._build_menu()
            self.ok = True
        except Exception as e:  # noqa: BLE001
            self.reason = str(e)
            self.ready.set()
            return
        self.ready.set()
        Gtk.main()
        shutil.rmtree(self._dir, ignore_errors=True)

    def _write_icon(self):
        """寫入新的圖示檔並回傳完整路徑。每次都用新檔名：GTK 與桌面會依名稱快取圖示，
        重複使用檔名會一直顯示舊的數字。只保留最近兩個檔案。"""
        with self.lock:
            text, color = self._text, self._color
        self._seq += 1
        size = 64
        path = os.path.join(self._dir, f"temp-{self._seq}.png")
        with open(path, "wb") as f:
            f.write(png_bytes(size, size, render_digits(text, tray_text_rgb(color, False), size)))
        old = os.path.join(self._dir, f"temp-{self._seq - 2}.png")
        if os.path.exists(old):
            os.remove(old)
        return path

    def _apply_icon(self):
        path = self._write_icon()
        with self.lock:
            tip = self._tip
        self.ind.set_icon_full(path, tip.replace("\n", " · "))
        self.ind.set_title(tip)
        return False

    def _apply_title(self):
        with self.lock:
            tip = self._tip
        self.ind.set_title(tip)
        return False

    def _build_menu(self):
        Gtk = self.Gtk
        menu = Gtk.Menu()

        def plain(label, ev):
            mi = Gtk.MenuItem(label=label)
            mi.connect("activate", lambda *_: self.events.put(ev))
            menu.append(mi)
        plain("顯示主視窗", ("show",))
        menu.append(Gtk.SeparatorMenuItem())
        group = None
        for _, label, ev in self.MENU:
            mi = Gtk.RadioMenuItem.new_with_label_from_widget(group, label)
            group = group or mi
            mi.connect("toggled", self._on_toggle, ev)
            menu.append(mi)
            self._items[ev] = mi
        menu.append(Gtk.SeparatorMenuItem())
        plain("檢查更新", ("update",))
        plain("結束（風扇交回 BIOS）", ("exit",))
        menu.show_all()
        self.ind.set_menu(menu)
        self._sync_menu()

    def _on_toggle(self, item, ev):
        if self._syncing or not item.get_active():
            return
        self.events.put(menu_event_for(ev))

    def _sync_menu(self):
        with self.lock:
            mode, can, preset = self._mode, self._can, self._preset
        self._syncing = True
        try:
            for ev, mi in self._items.items():
                mi.set_visible(ev != ("preset", "custom") or preset == "custom")
                mi.set_sensitive(can)
                active = ev == ("mode", mode) if ev[0] == "mode" else (mode == "smart" and ev[1] == preset)
                if active:
                    mi.set_active(True)
        finally:
            self._syncing = False
        return False


def menu_event_for(ev):
    """選單項目對應送給主視窗的事件（「自訂曲線」等於切回智慧模式）。"""
    return ev if ev != ("preset", "custom") else ("mode", "smart")
