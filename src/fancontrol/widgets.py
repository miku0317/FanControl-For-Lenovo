"""介面共用元件：配色、資訊卡片、歷史圖表與字型。"""

import tkinter as tk
from collections import deque
from tkinter import font as tkfont


# ════════════════════════════════════════════════════════════════════
#  圖形介面
# ════════════════════════════════════════════════════════════════════
BG = "#14161b"
CARD = "#1e222a"
CARD2 = "#262b35"
LINE = "#323846"
FG = "#e6e8eb"
MUTED = "#8b93a1"
RED = "#e2231a"        # ThinkPad 紅
GREEN = "#3fb950"
YELLOW = "#d29922"
ORANGE = "#f0883e"
HOT = "#f85149"
BLUE = "#58a6ff"
TEAL = "#39c5bb"


def temp_color(t):
    if t is None:
        return MUTED
    if t < 60:
        return GREEN
    if t < 75:
        return YELLOW
    if t < 85:
        return ORANGE
    return HOT


def fmt_hours(h):
    if h is None or h <= 0 or h > 99:
        return None
    m = int(round(h * 60))
    return f"{m // 60} 小時 {m % 60:02d} 分" if m >= 60 else f"{m} 分"


def pick_font(root):
    fams = set(tkfont.families(root))
    for f in ("Microsoft JhengHei UI", "Microsoft JhengHei", "Noto Sans CJK TC",
              "Noto Sans TC", "PingFang TC", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei",
              "Segoe UI"):
        if f in fams:
            return f
    return "TkDefaultFont"


def pick_mono(root):
    fams = set(tkfont.families(root))
    for f in ("Cascadia Mono", "Consolas", "DejaVu Sans Mono", "WenQuanYi Zen Hei Mono"):
        if f in fams:
            return f
    return "TkFixedFont"


class Card(tk.Frame):
    def __init__(self, parent, title, ui, mono=False):
        super().__init__(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        self.ui = ui
        tk.Label(self, text=title, bg=CARD, fg=MUTED, font=(ui.font, 9),
                 anchor="w").pack(fill="x", padx=12, pady=(9, 0))
        if mono:
            self.value = tk.Label(self, text="--", bg=CARD, fg=FG, font=(ui.mono, 10),
                                  anchor="w", justify="left")
            self.value.pack(fill="x", padx=12, pady=(4, 0))
        else:
            self.value = tk.Label(self, text="--", bg=CARD, fg=FG,
                                  font=(ui.font, 22, "bold"), anchor="w")
            self.value.pack(fill="x", padx=10)
        self.sub = tk.Label(self, text="", bg=CARD, fg=MUTED, font=(ui.font, 9),
                            anchor="w", justify="left")
        self.sub.pack(fill="x", padx=12)
        self.bar = tk.Canvas(self, height=ui.px(5), bg=CARD2, highlightthickness=0)
        self.bar.pack(fill="x", padx=12, pady=(6, 10), side="bottom")
        self._frac = None
        self._color = FG
        self.bar.bind("<Configure>", lambda e: self._draw_bar())

    def on_click(self, callback):
        for w in [self] + list(self.winfo_children()):
            w.bind("<Button-1>", lambda e: callback())
            w.config(cursor="hand2")

    def set(self, value, sub="", color=FG, frac=None):
        self.value.config(text=value, fg=color)
        self.sub.config(text=sub)
        self._frac, self._color = frac, color
        self._draw_bar()

    def _draw_bar(self):
        self.bar.delete("all")
        if self._frac is None:
            return
        w = self.bar.winfo_width()
        f = max(0.0, min(1.0, self._frac))
        if f > 0:
            self.bar.create_rectangle(0, 0, int(w * f), self.ui.px(5), fill=self._color, width=0)


class Chart(tk.Canvas):
    SERIES = (("cpu_temp", "CPU 溫度 °C", ORANGE, 100),
              ("cpu_usage", "CPU 使用率 %", BLUE, 100),
              ("fan_rpm", "風扇 RPM", TEAL, None))

    def __init__(self, parent, ui, length=180):
        super().__init__(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE,
                         height=ui.px(130))
        self.ui = ui
        self.data = deque(maxlen=length)
        self.rpm_max = 5000
        self.bind("<Configure>", lambda e: self.redraw())

    def push(self, snap, draw=True):
        self.data.append(snap)
        rpms = [s.get("fan_rpm") or 0 for s in self.data]
        self.rpm_max = max(5000, max(rpms) * 1.1)
        if draw:
            self.redraw()

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        px = self.ui.px
        left, right, top, bottom = px(10), px(10), px(26), px(10)
        cw, ch = w - left - right, h - top - bottom
        if cw <= 10 or ch <= 10:
            return
        for i in range(5):
            y = top + ch * i / 4
            self.create_line(left, y, left + cw, y, fill=LINE, dash=(2, 4))
        x = left
        for key, label, color, _ in self.SERIES:
            self.create_rectangle(x, px(10), x + px(10), px(16), fill=color, width=0)
            t = self.create_text(x + px(14), px(13), text=label, anchor="w", fill=MUTED,
                                 font=(self.ui.font, 8))
            x = self.bbox(t)[2] + px(16)
        self.create_text(w - px(10), px(13), anchor="e", fill=MUTED,
                         font=(self.ui.font, 8),
                         text=f"最近 {self.data.maxlen} 筆 · RPM 刻度 0–{int(self.rpm_max)}")
        n = self.data.maxlen
        for key, _, color, scale in self.SERIES:
            scale = scale or self.rpm_max
            pts = []
            for i, s in enumerate(self.data):
                v = s.get(key)
                if v is None:
                    continue
                xx = left + cw * (i + n - len(self.data)) / (n - 1)
                yy = top + ch * (1 - max(0, min(1, v / scale)))
                pts.extend((xx, yy))
            if len(pts) >= 4:
                self.create_line(*pts, fill=color, width=max(1, px(2)), smooth=True)
