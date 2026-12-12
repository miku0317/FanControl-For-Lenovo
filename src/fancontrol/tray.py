"""Windows 系統匣圖示（Win32 API）與圖示繪製輔助函式。"""

import ctypes
import threading

from .platform import GUID, IS_WIN, c_void_p, i32, u16, u32
from .version import APP_NAME


# ════════════════════════════════════════════════════════════════════
#  系統匣圖示（Windows，Win32 API）
# ════════════════════════════════════════════════════════════════════
class POINT(ctypes.Structure):
    _fields_ = [("x", i32), ("y", i32)]


class RECT(ctypes.Structure):
    _fields_ = [("left", i32), ("top", i32), ("right", i32), ("bottom", i32)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", c_void_p), ("message", u32), ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t), ("time", u32), ("pt", POINT), ("lPrivate", u32)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", ctypes.c_int), ("xHotspot", u32), ("yHotspot", u32),
                ("hbmMask", c_void_p), ("hbmColor", c_void_p)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", u32), ("biWidth", i32), ("biHeight", i32), ("biPlanes", u16),
                ("biBitCount", u16), ("biCompression", u32), ("biSizeImage", u32),
                ("biXPelsPerMeter", i32), ("biYPelsPerMeter", i32), ("biClrUsed", u32),
                ("biClrImportant", u32)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", u32 * 1)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", u32), ("hWnd", c_void_p), ("uID", u32), ("uFlags", u32),
                ("uCallbackMessage", u32), ("hIcon", c_void_p),
                ("szTip", ctypes.c_wchar * 128), ("dwState", u32), ("dwStateMask", u32),
                ("szInfo", ctypes.c_wchar * 256), ("uVersion", u32),
                ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", u32),
                ("guidItem", GUID), ("hBalloonIcon", c_void_p)]


if IS_WIN:
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, c_void_p, u32,
                                 ctypes.c_size_t, ctypes.c_ssize_t)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", u32), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", c_void_p),
                    ("hIcon", c_void_p), ("hCursor", c_void_p),
                    ("hbrBackground", c_void_p), ("lpszMenuName", ctypes.c_wchar_p),
                    ("lpszClassName", ctypes.c_wchar_p)]


def hex_to_colorref(h):
    return int(h[1:3], 16) | int(h[3:5], 16) << 8 | int(h[5:7], 16) << 16


def windows_light_taskbar():
    """Windows 工作列是否為淺色主題（SystemUsesLightTheme）。"""
    if not IS_WIN:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return bool(winreg.QueryValueEx(k, "SystemUsesLightTheme")[0])
    except OSError:
        return False


# 淺色工作列上，換成較深的同色系，維持對比
_LIGHT_TASKBAR_COLORS = {"#3fb950": "#1a7f37", "#d29922": "#9a6700",
                         "#f0883e": "#bc4c00", "#f85149": "#cf222e", "#8b93a1": "#57606a"}


def tray_text_rgb(color, light):
    if light:
        color = _LIGHT_TASKBAR_COLORS.get(color.lower(), color)
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def fit_reference(text):
    """決定字級用的參考字串：數字與 '-' 都換成最寬的 '8'。"""
    return "".join("8" if c.isdigit() or c == "-" else c for c in text)


def ink_bbox(mask, w):
    """灰階遮罩中有墨水的範圍 (x0, y0, x1, y1)，x1/y1 不含；全空回傳 None。"""
    h = len(mask) // w
    rows = [y for y in range(h) if any(mask[y * w:(y + 1) * w])]
    if not rows:
        return None
    cols = [x for x in range(w) if any(mask[x::w])]
    return cols[0], rows[0], cols[-1] + 1, rows[-1] + 1


def compose_icon_pixels(mask, w, size, bbox, rgb):
    """把遮罩中 bbox 範圍置中貼到 size×size 的 BGRA 圖示：顏色固定，亮度當透明度。"""
    out = bytearray(size * size * 4)
    if bbox is None:
        return out
    x0, y0, x1, y1 = bbox
    bw, bh = min(x1 - x0, size), min(y1 - y0, size)
    ox, oy = (size - bw) // 2, (size - bh) // 2
    r, g, b = rgb
    for y in range(bh):
        src = (y0 + y) * w + x0
        dst = ((oy + y) * size + ox) * 4
        for x in range(bw):
            a = mask[src + x]
            if a:
                out[dst:dst + 4] = bytes((b, g, r, a))
            dst += 4
    return out


WM_APP = 0x8000
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10


class TrayIcon(threading.Thread):
    """系統匣圖示：顯示 CPU 溫度數字；左鍵還原視窗、右鍵選單。
    在自己的執行緒跑 Win32 訊息迴圈，透過 queue 把事件交給 Tk 執行緒。"""

    WM_TRAY = WM_APP + 1
    WM_REFRESH = WM_APP + 2
    WM_BALLOON = WM_APP + 3
    # (選單 ID, 文字, 事件)
    MENU = ((2, "BIOS 自動", ("mode", "bios")),
            (5, "智慧溫控：安靜", ("preset", "quiet")),
            (6, "智慧溫控：平衡", ("preset", "balanced")),
            (7, "智慧溫控：效能", ("preset", "performance")),
            (3, "智慧溫控：自訂曲線", ("preset", "custom")),
            (4, "手動固定等級", ("mode", "manual")))

    def __init__(self, events):
        super().__init__(daemon=True)
        self.events = events
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.ok = False
        self.hwnd = None
        self.hicon = None
        self.msg_taskbar = 0
        self._text, self._color, self._tip = "--", "#8b93a1", APP_NAME
        self._balloon = None
        self._mode, self._can, self._preset = "bios", True, "balanced"

    # ---- 給 Tk 執行緒呼叫（只送訊息，不直接碰視窗） ----
    def start_and_wait(self, timeout=3.0):
        self.start()
        self.ready.wait(timeout)
        return self.ok

    def update(self, text, color, tip):
        with self.lock:
            changed = (text, color, tip) != (self._text, self._color, self._tip)
            self._text, self._color, self._tip = text, color, tip
        if changed:
            self._post(self.WM_REFRESH)

    def balloon(self, title, msg, warn=False):
        with self.lock:
            self._balloon = (title, msg, warn)
        self._post(self.WM_BALLOON)

    def set_menu_state(self, mode, can_control, preset="balanced"):
        with self.lock:
            self._mode, self._can, self._preset = mode, can_control, preset

    def stop(self):
        if self.ok and self.hwnd:
            self._post(0x0010)   # WM_CLOSE
            self.join(2)
            self.ok = False

    def _post(self, msg):
        if self.ok and self.hwnd:
            self.u.PostMessageW(self.hwnd, msg, 0, 0)

    # ---- Win32 ----
    def _bind_api(self):
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        g = self.g = ctypes.WinDLL("gdi32", use_last_error=True)
        s = self.s = ctypes.WinDLL("shell32", use_last_error=True)
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        H, P = c_void_p, ctypes.POINTER
        WP, LP = ctypes.c_size_t, ctypes.c_ssize_t
        sig = {
            (u, "RegisterClassW"): ([P(WNDCLASSW)], u16),
            (u, "CreateWindowExW"): ([u32, ctypes.c_wchar_p, ctypes.c_wchar_p, u32, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, H, H, H, H], H),
            (u, "DefWindowProcW"): ([H, u32, WP, LP], LP),
            (u, "GetMessageW"): ([P(MSG), H, u32, u32], ctypes.c_int),
            (u, "TranslateMessage"): ([P(MSG)], ctypes.c_int),
            (u, "DispatchMessageW"): ([P(MSG)], LP),
            (u, "PostMessageW"): ([H, u32, WP, LP], ctypes.c_int),
            (u, "PostQuitMessage"): ([ctypes.c_int], None),
            (u, "DestroyWindow"): ([H], ctypes.c_int),
            (u, "RegisterWindowMessageW"): ([ctypes.c_wchar_p], u32),
            (u, "CreatePopupMenu"): ([], H),
            (u, "AppendMenuW"): ([H, u32, ctypes.c_size_t, ctypes.c_wchar_p], ctypes.c_int),
            (u, "SetMenuDefaultItem"): ([H, u32, u32], ctypes.c_int),
            (u, "TrackPopupMenu"): ([H, u32, ctypes.c_int, ctypes.c_int, ctypes.c_int, H, H],
                                    ctypes.c_int),
            (u, "DestroyMenu"): ([H], ctypes.c_int),
            (u, "SetForegroundWindow"): ([H], ctypes.c_int),
            (u, "GetCursorPos"): ([P(POINT)], ctypes.c_int),
            (u, "GetSystemMetrics"): ([ctypes.c_int], ctypes.c_int),
            (u, "GetDC"): ([H], H),
            (u, "ReleaseDC"): ([H, H], ctypes.c_int),
            (u, "FillRect"): ([H, P(RECT), H], ctypes.c_int),
            (u, "DrawTextW"): ([H, ctypes.c_wchar_p, ctypes.c_int, P(RECT), u32], ctypes.c_int),
            (u, "CreateIconIndirect"): ([P(ICONINFO)], H),
            (u, "DestroyIcon"): ([H], ctypes.c_int),
            (g, "CreateCompatibleDC"): ([H], H),
            (g, "CreateDIBSection"): ([H, P(BITMAPINFO), u32, P(c_void_p), H, u32], H),
            (g, "CreateBitmap"): ([ctypes.c_int, ctypes.c_int, u32, u32, c_void_p], H),
            (g, "SelectObject"): ([H, H], H),
            (g, "DeleteObject"): ([H], ctypes.c_int),
            (g, "DeleteDC"): ([H], ctypes.c_int),
            (g, "CreateSolidBrush"): ([u32], H),
            (g, "SetBkMode"): ([H, ctypes.c_int], ctypes.c_int),
            (g, "SetTextColor"): ([H, u32], u32),
            (g, "CreateFontW"): ([ctypes.c_int] * 5 + [u32] * 8 + [ctypes.c_wchar_p], H),
            (s, "Shell_NotifyIconW"): ([u32, P(NOTIFYICONDATAW)], ctypes.c_int),
            (k, "GetModuleHandleW"): ([ctypes.c_wchar_p], H),
        }
        for (dll, name), (args, res) in sig.items():
            fn = getattr(dll, name)
            fn.argtypes, fn.restype = args, res

    def run(self):
        try:
            self._bind_api()
            self._wndproc = WNDPROC(self._proc)        # 保留參考，避免被回收
            hinst = self.k.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc
            wc.hInstance = hinst
            wc.lpszClassName = "FanControlTray"
            self.u.RegisterClassW(ctypes.byref(wc))
            self.hwnd = self.u.CreateWindowExW(0, wc.lpszClassName, APP_NAME, 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self.msg_taskbar = self.u.RegisterWindowMessageW("TaskbarCreated")
            if not self._refresh_icon(add=True):
                raise OSError("Shell_NotifyIcon 失敗")
            self.ok = True
        except Exception:  # noqa: BLE001
            self.ok = False
            self.ready.set()
            return
        self.ready.set()
        msg = MSG()
        while self.u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.u.TranslateMessage(ctypes.byref(msg))
            self.u.DispatchMessageW(ctypes.byref(msg))
        if self.hicon:
            self.u.DestroyIcon(self.hicon)

    # ---- 圖示繪製：去背、只有數字（類似 Core Temp） ----
    def _dib(self, dc_ref, w, h):
        bmi = BITMAPINFO()
        hd = bmi.bmiHeader
        hd.biSize, hd.biWidth, hd.biHeight = ctypes.sizeof(BITMAPINFOHEADER), w, -h
        hd.biPlanes, hd.biBitCount = 1, 32
        bits = c_void_p()
        bmp = self.g.CreateDIBSection(dc_ref, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        return bmp, bits.value

    def _render_glyphs(self, dc, bits, scratch, text, fh):
        """在 scratch×scratch 的黑底畫布上以白色畫字，回傳灰階遮罩（bytes，每像素 1 byte）。"""
        g = self.g
        ctypes.memset(bits, 0, scratch * scratch * 4)
        font = g.CreateFontW(-fh, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI")  # 4 = 灰階反鋸齒
        old = g.SelectObject(dc, font)
        rc = RECT(1, 1, scratch, scratch)
        self.u.DrawTextW(dc, text, -1, ctypes.byref(rc), 0x20 | 0x100)  # 單行、不裁切
        g.SelectObject(dc, old)
        g.DeleteObject(font)
        return ctypes.string_at(bits, scratch * scratch * 4)[2::4]   # 取 R 通道當亮度

    def _make_icon(self, text, color):
        u, g = self.u, self.g
        size = u.GetSystemMetrics(49) or 16          # SM_CXSMICON（已含 DPI 縮放）
        rgb = tray_text_rgb(color, windows_light_taskbar())
        scratch = size * 3
        sdc = u.GetDC(None)
        dc = g.CreateCompatibleDC(sdc)
        sbmp, sbits = self._dib(sdc, scratch, scratch)
        old_bmp = g.SelectObject(dc, sbmp)
        g.SetBkMode(dc, 1)                           # TRANSPARENT
        g.SetTextColor(dc, 0xFFFFFF)

        # 以最寬的參考字串（"88"、"888"）找出能塞進 size×size 的最大字級並快取，
        # 讓同樣位數的溫度字體大小一致，不會隨數字跳動
        ref = fit_reference(text)
        cache = self.__dict__.setdefault("_font_cache", {})
        fh = cache.get((size, ref))
        if fh is None:
            for fh in range(size * 2, 5, -1):
                bb = ink_bbox(self._render_glyphs(dc, sbits, scratch, ref, fh), scratch)
                if bb is None or (bb[2] - bb[0] <= size and bb[3] - bb[1] <= size):
                    break
            cache[(size, ref)] = fh
        mask = self._render_glyphs(dc, sbits, scratch, text, fh)
        bbox = ink_bbox(mask, scratch)

        g.SelectObject(dc, old_bmp)
        g.DeleteObject(sbmp)

        cbmp, cbits = self._dib(sdc, size, size)
        pixels = compose_icon_pixels(mask, scratch, size, bbox, rgb)
        ctypes.memmove(cbits, bytes(pixels), len(pixels))
        mask_buf = ctypes.create_string_buffer(((size + 15) // 16) * 2 * size)
        mbmp = g.CreateBitmap(size, size, 1, 1, mask_buf)
        ii = ICONINFO(1, 0, 0, mbmp, cbmp)
        hicon = u.CreateIconIndirect(ctypes.byref(ii))
        g.DeleteObject(cbmp)
        g.DeleteObject(mbmp)
        g.DeleteDC(dc)
        u.ReleaseDC(None, sdc)
        return hicon

    def _nid(self, flags):
        n = NOTIFYICONDATAW()
        n.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        n.hWnd, n.uID, n.uFlags = self.hwnd, 1, flags
        n.uCallbackMessage, n.hIcon = self.WM_TRAY, self.hicon
        with self.lock:
            n.szTip = self._tip[:127]
        return n

    def _refresh_icon(self, add=False):
        with self.lock:
            text, color = self._text, self._color
        old, self.hicon = self.hicon, self._make_icon(text, color)
        ok = self.s.Shell_NotifyIconW(NIM_ADD if add else NIM_MODIFY,
                                      ctypes.byref(self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)))
        if old:
            self.u.DestroyIcon(old)
        return ok

    def _show_balloon(self):
        with self.lock:
            b, self._balloon = self._balloon, None
        if not b:
            return
        n = self._nid(NIF_INFO)
        n.szInfoTitle, n.szInfo = b[0][:63], b[1][:255]
        n.dwInfoFlags = 2 if b[2] else 1             # NIIF_WARNING / NIIF_INFO
        self.s.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(n))

    def _menu(self):
        u = self.u
        with self.lock:
            mode, can, preset = self._mode, self._can, self._preset
        m = u.CreatePopupMenu()
        u.AppendMenuW(m, 0, 1, "顯示主視窗")
        u.SetMenuDefaultItem(m, 1, 0)
        u.AppendMenuW(m, 0x800, 0, None)             # 分隔線
        for cid, label, ev in self.MENU:
            if ev == ("preset", "custom") and preset != "custom":
                continue                             # 只有在使用自訂曲線時才顯示
            checked = (ev == ("mode", mode) if ev[0] == "mode"
                       else mode == "smart" and ev[1] == preset)
            flags = (0x8 if checked else 0) | (0x1 if not can else 0)  # 勾選 / 停用
            u.AppendMenuW(m, flags, cid, label)
        u.AppendMenuW(m, 0x800, 0, None)
        u.AppendMenuW(m, 0, 8, "檢查更新")
        u.AppendMenuW(m, 0, 9, "結束（風扇交回 BIOS）")
        pt = POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(self.hwnd)
        cmd = u.TrackPopupMenu(m, 0x100 | 0x80 | 0x2, pt.x, pt.y, 0, self.hwnd, None)
        u.PostMessageW(self.hwnd, 0, 0, 0)
        u.DestroyMenu(m)
        if cmd == 1:
            self.events.put(("show",))
        elif cmd == 8:
            self.events.put(("update",))
        elif cmd == 9:
            self.events.put(("exit",))
        else:
            for cid, _, ev in self.MENU:
                if cmd == cid:
                    self.events.put(ev if ev != ("preset", "custom") else ("mode", "smart"))

    def _proc(self, hwnd, msg, wp, lp):
        try:
            if msg == self.WM_TRAY:
                ev = lp & 0xFFFF
                if ev in (0x0202, 0x0203):           # 左鍵放開 / 雙擊
                    self.events.put(("show",))
                elif ev in (0x0205, 0x007B):         # 右鍵放開 / 內容選單
                    self._menu()
                return 0
            if msg == self.WM_REFRESH:
                self._refresh_icon()
                return 0
            if msg == self.WM_BALLOON:
                self._show_balloon()
                return 0
            if self.msg_taskbar and msg == self.msg_taskbar:   # 檔案總管重新啟動
                self._refresh_icon(add=True)
                return 0
            if msg == 0x0010:                        # WM_CLOSE
                self.s.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid(0)))
                self.u.DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:                        # WM_DESTROY
                self.u.PostQuitMessage(0)
                return 0
        except Exception:  # noqa: BLE001
            pass
        return self.u.DefWindowProcW(hwnd, msg, wp, lp)
