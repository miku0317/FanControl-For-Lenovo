"""主視窗（Tkinter）：版面、卡片更新、控制項、系統匣互動與結束流程。"""

import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox

from .config import PRESETS, preset_label, preset_of, save_config, validate_curve
from .ec import TEMP_REGS, describe_fan_reg, level_text
from .gui_cpu import CpuWindowMixin
from .gui_diag import BatteryDiagMixin
from .gui_update import UpdateMixin
from .platform import IS_LINUX, IS_WIN, is_admin
from .system import autostart_enabled, set_autostart
from .version import APP_NAME, VERSION
from .widgets import BG, BLUE, CARD, CARD2, Card, Chart, FG, GREEN, HOT, LINE, MUTED, ORANGE, RED, TEAL, YELLOW, fmt_hours, pick_font, pick_mono, temp_color
from .winsys import BATTERY_CHARGING, BATTERY_DISCHARGING, BATTERY_POWER_ON_LINE


class App(CpuWindowMixin, BatteryDiagMixin, UpdateMixin):
    def __init__(self, root, hw, monitor, controller, cfg, warn=None,
                 tray=None, tray_events=None, start_minimized=False, model="ThinkPad",
                 tray_hint=None):
        self.root, self.hw, self.monitor = root, hw, monitor
        self.model = model
        self.controller, self.cfg = controller, cfg
        self.tray, self.tray_events = tray, tray_events
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self.font = pick_font(root)
        self.mono = pick_mono(root)
        self._closing = False
        self._hidden = False
        self._tray_hint_shown = False
        self._last_emergency = False

        root.title(f"{APP_NAME} v{VERSION}")
        root.configure(bg=BG)
        root.geometry(f"{self.px(1160)}x{self.px(700)}")
        root.minsize(self.px(980), self.px(640))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.protocol("WM_SAVE_YOURSELF", self.quit_app)   # 登出 / 關機
        root.bind("<Unmap>", self.on_unmap)

        self.build()
        self.load_controls()
        self.root.after(200, self.refresh)
        if self.tray_events is not None:
            self.root.after(150, self.poll_tray)
        if start_minimized:
            self.root.after(100, lambda: self.minimize(quiet=True))
        if self.cfg["check_updates"] and time.time() - float(self.cfg["last_update_check"] or 0) > 20 * 3600:
            self.root.after(8000, lambda: self.check_updates(manual=False))
        if warn:
            self.root.after(500, lambda: messagebox.showwarning(APP_NAME, warn))
        elif tray_hint and not self.cfg["linux_tray_hint_shown"]:
            self.root.after(1500, lambda: self.show_linux_tray_hint(tray_hint))

    def px(self, v):
        return int(round(v * getattr(self, "scale", 1.0)))

    # ---------------- 版面 ----------------
    def build(self):
        r = self.root
        hdr = tk.Frame(r, bg=BG)
        hdr.pack(fill="x", padx=self.px(14), pady=(self.px(10), self.px(6)))
        tk.Frame(hdr, bg=RED, width=self.px(6), height=self.px(22)).pack(side="left")
        tk.Label(hdr, text=f" {APP_NAME}", bg=BG, fg=FG,
                 font=(self.font, 14, "bold")).pack(side="left")
        tk.Label(hdr, text=f"v{VERSION} · {self.model}", bg=BG, fg=MUTED,
                 font=(self.font, 9)).pack(side="left", padx=(self.px(8), 0), pady=(self.px(4), 0))
        ok = self.hw.can_control
        self._button(hdr, "最小化到系統匣" if self.tray else "最小化",
                     self.minimize).pack(side="right")
        self._button(hdr, "CPU 效能", self.open_cpu_window).pack(side="right", padx=(0, self.px(6)))
        self._button(hdr, "檢查更新", lambda: self.check_updates(manual=True)).pack(
            side="right", padx=(0, self.px(6)))
        self.badge = tk.Label(hdr, text=("● " if ok else "○ ") + self.hw.name, bg=BG,
                              fg=GREEN if ok else YELLOW, font=(self.font, 9))
        self.badge.pack(side="right", padx=(0, self.px(12)))

        grid = tk.Frame(r, bg=BG)
        grid.pack(fill="x", padx=self.px(10))
        specs = [("cpu", "CPU 使用率", False), ("temp", "CPU 溫度", False),
                 ("fan", "風扇", False), ("ec", "EC 溫度感測器 (°C)", True),
                 ("bat", "電池電量", False), ("health", "電池健康度", False),
                 ("btemp", "電池溫度", False), ("rate", "充放電速度", False)]
        self.cards = {}
        for i, (key, title, mono) in enumerate(specs):
            c = Card(grid, title, self, mono=mono)
            c.grid(row=i // 4, column=i % 4, sticky="nsew", padx=self.px(4), pady=self.px(4))
            self.cards[key] = c
        self.cards["btemp"].on_click(self.open_battery_diag)
        for col in range(4):
            grid.columnconfigure(col, weight=1, uniform="c")

        self.chart = Chart(r, self)
        self.chart.pack(fill="x", padx=self.px(14), pady=(self.px(4), self.px(8)))

        ctl = tk.Frame(r, bg=BG)
        ctl.pack(fill="both", expand=True, padx=self.px(10))
        self.build_mode_panel(ctl)
        self.build_curve_panel(ctl)
        self.build_safety_panel(ctl)
        ctl.columnconfigure(0, weight=3, uniform="p")
        ctl.columnconfigure(1, weight=4, uniform="p")
        ctl.columnconfigure(2, weight=3, uniform="p")

        self.statusbar = tk.Label(r, text="", bg=CARD2, fg=MUTED, anchor="w",
                                  font=(self.font, 9), padx=self.px(12), pady=self.px(4))
        self.statusbar.pack(fill="x", side="bottom")

    def panel(self, parent, col, title):
        f = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        f.grid(row=0, column=col, sticky="nsew", padx=self.px(4), pady=(0, self.px(8)))
        tk.Label(f, text=title, bg=CARD, fg=FG, font=(self.font, 10, "bold"),
                 anchor="w").pack(fill="x", padx=self.px(12), pady=(self.px(8), self.px(4)))
        return f

    def _radio(self, parent, text, value):
        return tk.Radiobutton(parent, text=text, value=value, variable=self.mode_var,
                              command=self.on_mode, bg=CARD, fg=FG, selectcolor=CARD2,
                              activebackground=CARD, activeforeground=FG,
                              font=(self.font, 10), anchor="w", highlightthickness=0,
                              disabledforeground=MUTED)

    def _button(self, parent, text, cmd, accent=False):
        return tk.Button(parent, text=text, command=cmd, bg=RED if accent else CARD2,
                         fg=FG, activebackground="#ff3b30" if accent else LINE,
                         activeforeground=FG, relief="flat", bd=0,
                         font=(self.font, 9), padx=self.px(10), pady=self.px(3),
                         disabledforeground=MUTED, cursor="hand2")

    def _spin(self, parent, lo, hi, width=4, cmd=None):
        return tk.Spinbox(parent, from_=lo, to=hi, width=width, command=cmd,
                          bg=CARD2, fg=FG, buttonbackground=CARD2, insertbackground=FG,
                          relief="flat", highlightthickness=1, highlightbackground=LINE,
                          highlightcolor=BLUE, font=(self.mono, 10), justify="center",
                          disabledbackground=CARD, disabledforeground=MUTED)

    def build_mode_panel(self, parent):
        f = self.panel(parent, 0, "風扇模式")
        self.mode_var = tk.StringVar()
        self.mode_widgets = []
        for text, val in (("BIOS 自動（原廠）", "bios"), ("智慧溫控曲線", "smart"),
                          ("手動固定等級", "manual")):
            rb = self._radio(f, text, val)
            rb.pack(fill="x", padx=self.px(10))
            self.mode_widgets.append(rb)
            if val == "smart":
                self.smart_radio = rb
        row = tk.Frame(f, bg=CARD)
        row.pack(fill="x", padx=self.px(12), pady=(self.px(6), 0))
        tk.Label(row, text="手動等級", bg=CARD, fg=MUTED, font=(self.font, 9)).pack(side="left")
        self.manual_label = tk.Label(row, text="", bg=CARD, fg=FG, font=(self.font, 9, "bold"))
        self.manual_label.pack(side="right")
        self.manual_scale = tk.Scale(f, from_=0, to=8, orient="horizontal", showvalue=False,
                                     resolution=1, command=self.on_manual, bg="#aab3c0",
                                     troughcolor=CARD2, highlightthickness=0, bd=0,
                                     activebackground=RED, sliderrelief="flat",
                                     sliderlength=self.px(22), width=self.px(12))
        self.manual_scale.pack(fill="x", padx=self.px(10))
        ticks = tk.Frame(f, bg=CARD)
        ticks.pack(fill="x", padx=self.px(12))
        tk.Label(ticks, text="0 停止", bg=CARD, fg=MUTED, font=(self.font, 8)).pack(side="left")
        tk.Label(ticks, text="8 全速", bg=CARD, fg=MUTED, font=(self.font, 8)).pack(side="right")
        self.mode_widgets.append(self.manual_scale)

    def build_curve_panel(self, parent):
        f = self.panel(parent, 1, "智慧溫控曲線（溫度 ≥ 門檻 → 等級；8 = 全速）")
        g = tk.Frame(f, bg=CARD)
        g.pack(fill="x", padx=self.px(10))
        tk.Label(g, text="溫度°C", bg=CARD, fg=MUTED, font=(self.font, 9)).grid(row=0, column=0, sticky="w")
        tk.Label(g, text="等級", bg=CARD, fg=MUTED, font=(self.font, 9)).grid(row=1, column=0, sticky="w")
        self.curve_t, self.curve_l = [], []
        for i in range(8):
            t = self._spin(g, 0, 110, width=3)
            l = self._spin(g, 0, 8, width=3)
            t.grid(row=0, column=i + 1, padx=self.px(2), pady=self.px(2))
            l.grid(row=1, column=i + 1, padx=self.px(2), pady=self.px(2))
            self.curve_t.append(t)
            self.curve_l.append(l)
        g.columnconfigure(0, weight=1)
        btns = tk.Frame(f, bg=CARD)
        btns.pack(fill="x", padx=self.px(10), pady=self.px(8))
        self.apply_btn = self._button(btns, "套用曲線", self.on_apply_curve)
        self.apply_btn.pack(side="left")
        self.preset_btns = {}
        for i, (key, (label, _)) in enumerate(PRESETS.items()):
            b = self._button(btns, label, lambda k=key: self.apply_preset(k))
            b.pack(side="left", padx=(self.px(10) if i == 0 else self.px(3), 0))
            self.preset_btns[key] = b
        sp = self._spin(btns, 0, 30, width=3, cmd=lambda: self.on_option("smoothing"))
        sp.bind("<Return>", lambda e: self.on_option("smoothing"))
        sp.bind("<FocusOut>", lambda e: self.on_option("smoothing"))
        tk.Label(btns, text="秒", bg=CARD, fg=FG, font=(self.font, 9)).pack(side="right")
        sp.pack(side="right", padx=self.px(4))
        tk.Label(btns, text="溫度平滑", bg=CARD, fg=FG, font=(self.font, 9)).pack(side="right")
        self.smooth_spin = sp
        hint = tk.Label(f, text="安靜／平衡／效能為預設曲線，也可自行修改後按「套用曲線」。"
                                "留空的欄位會被忽略；等級 0 = 風扇停止。",
                        bg=CARD, fg=MUTED, font=(self.font, 8), anchor="w", justify="left")
        hint.pack(fill="x", padx=self.px(12))
        hint.bind("<Configure>", lambda e: hint.config(wraplength=max(100, e.width - 4)))
        self.mode_widgets += (self.curve_t + self.curve_l + [self.apply_btn, self.smooth_spin]
                              + list(self.preset_btns.values()))

    def build_safety_panel(self, parent):
        f = self.panel(parent, 2, "安全與設定")
        rows = (("過熱保護（強制全速）°C", "critical_temp", 60, 100),
                ("降速遲滯 °C", "hysteresis", 0, 15))
        self.opt_spins = {"smoothing": self.smooth_spin}
        for text, key, lo, hi in rows:
            row = tk.Frame(f, bg=CARD)
            row.pack(fill="x", padx=self.px(12), pady=self.px(2))
            tk.Label(row, text=text, bg=CARD, fg=FG, font=(self.font, 9)).pack(side="left")
            sp = self._spin(row, lo, hi, cmd=lambda k=key: self.on_option(k))
            sp.bind("<Return>", lambda e, k=key: self.on_option(k))
            sp.bind("<FocusOut>", lambda e, k=key: self.on_option(k))
            sp.pack(side="right")
            self.opt_spins[key] = sp
            self.mode_widgets.append(sp)
        self.tray_vars = {}
        for text, key in (("最小化時縮到系統匣", "minimize_to_tray"),
                          ("按 X 關閉時縮到系統匣（不結束）", "close_to_tray"),
                          ("啟動時最小化", "start_minimized")):
            var = tk.BooleanVar(value=self.cfg[key])
            cb = tk.Checkbutton(f, text=text, variable=var,
                                command=lambda k=key, v=var: self.on_tray_option(k, v),
                                bg=CARD, fg=FG, selectcolor=CARD2, activebackground=CARD,
                                activeforeground=FG, font=(self.font, 9), anchor="w",
                                highlightthickness=0, disabledforeground=MUTED, pady=0)
            cb.pack(fill="x", padx=self.px(8))
            if not self.tray and key != "start_minimized":
                cb.config(state="disabled")
            self.tray_vars[key] = var
        self.autostart_var = tk.BooleanVar(value=False)
        self.autostart_cb = tk.Checkbutton(
            f, text="登入時自動啟動" if IS_LINUX else "登入 Windows 時自動啟動", variable=self.autostart_var,
            command=self.on_autostart, bg=CARD, fg=FG, selectcolor=CARD2, activebackground=CARD,
            activeforeground=FG, font=(self.font, 9), anchor="w", highlightthickness=0,
            disabledforeground=MUTED, pady=0)
        self.autostart_cb.pack(fill="x", padx=self.px(8))
        if not (IS_LINUX or (IS_WIN and is_admin())):
            self.autostart_cb.config(state="disabled")
        else:   # 查詢排程工作需要一點時間，放到背景
            def check():
                on = autostart_enabled()
                self.root.after(0, lambda: self.autostart_var.set(on))
            threading.Thread(target=check, daemon=True).start()
        b = self._button(f, "立即交回 BIOS 控制", lambda: self.set_mode("bios"))
        b.pack(anchor="w", padx=self.px(12), pady=self.px(8))
        self.mode_widgets.append(b)

    # ---------------- 控制項 ----------------
    def load_controls(self):
        self.mode_var.set(self.cfg["mode"])
        self.manual_scale.set(self.cfg["manual_level"])
        self.manual_label.config(text=level_text(self.cfg["manual_level"]))
        self.fill_curve(self.cfg["curve"])
        self.update_preset_ui()
        for key, sp in self.opt_spins.items():
            sp.delete(0, "end")
            sp.insert(0, str(self.cfg[key]))
        if not self.hw.can_control:
            for w in self.mode_widgets:
                w.config(state="disabled")

    def fill_curve(self, curve):
        for i in range(8):
            for box, val in ((self.curve_t[i], curve[i][0] if i < len(curve) else ""),
                             (self.curve_l[i], curve[i][1] if i < len(curve) else "")):
                box.delete(0, "end")
                box.insert(0, str(val))

    def set_mode(self, mode):
        self.mode_var.set(mode)
        self.on_mode()

    def on_mode(self):
        mode = self.mode_var.get()
        if mode == "manual" and self.cfg["manual_level"] == 0:
            if not messagebox.askyesno(APP_NAME, "手動等級目前為 0（風扇停止），確定嗎？\n"
                                                  "（過熱保護仍會生效）"):
                self.mode_var.set(self.cfg["mode"])
                return
        self.controller.set_mode(mode)
        save_config(self.cfg)

    def on_manual(self, val):
        level = int(float(val))
        self.manual_label.config(text=level_text(level))
        if level == self.cfg["manual_level"]:
            return   # 值未改變（含啟動時初始化）不切換模式
        self.controller.set_manual(level)
        if self.mode_var.get() != "manual":
            self.mode_var.set("manual")
            self.controller.set_mode("manual")
        save_config(self.cfg)

    def on_apply_curve(self):
        pts = []
        for t, l in zip(self.curve_t, self.curve_l):
            ts, ls = t.get().strip(), l.get().strip()
            if not ts and not ls:
                continue
            try:
                pts.append([int(ts), int(ls)])
            except ValueError:
                messagebox.showerror(APP_NAME, f"無效的數值：{ts!r}, {ls!r}")
                return
        try:
            curve = validate_curve(pts)
        except ValueError as e:
            messagebox.showerror(APP_NAME, f"曲線設定錯誤：{e}")
            return
        self.controller.set_curve(curve)
        self.fill_curve(curve)
        self.set_mode("smart")
        self.update_preset_ui()
        self.flash(f"已套用智慧曲線（{preset_label(preset_of(curve))}）")

    def apply_preset(self, key):
        if key not in PRESETS:
            return
        curve = [list(p) for p in PRESETS[key][1]]
        self.controller.set_curve(curve)
        self.fill_curve(curve)
        self.set_mode("smart")
        self.update_preset_ui()
        msg = f"已切換為「{PRESETS[key][0]}」模式"
        if self.cfg["turbo_link_presets"] and self.monitor.psettings:
            on = key != "quiet"
            if self.set_turbo(on, quiet=True):
                msg += f"，Turbo {'開啟' if on else '關閉'}"
        self.flash(msg)

    def update_preset_ui(self):
        cur = preset_of(self.cfg["curve"])
        smart = self.cfg["mode"] == "smart"
        for key, b in self.preset_btns.items():
            on = smart and key == cur
            b.config(bg=RED if on else CARD2, activebackground="#ff3b30" if on else LINE)
        self.smart_radio.config(text=f"智慧溫控曲線（{preset_label(cur)}）")

    def on_option(self, key):
        sp = self.opt_spins[key]
        lo, hi = {"critical_temp": (60, 100), "hysteresis": (0, 15), "smoothing": (0, 30)}[key]
        try:
            v = int(sp.get())
        except ValueError:
            v = self.cfg[key]
        v = max(lo, min(hi, v))
        sp.delete(0, "end")
        sp.insert(0, str(v))
        if v != self.cfg[key]:
            self.controller.set_option(key, v)
            save_config(self.cfg)

    def on_autostart(self):
        want = bool(self.autostart_var.get())
        ok, msg = set_autostart(want)
        if not ok:
            self.autostart_var.set(not want)
            messagebox.showerror(APP_NAME, f"無法{'建立' if want else '移除'}開機自動啟動：\n{msg}")
        else:
            self.flash("已設定登入時自動啟動（縮到系統匣）" if want else "已取消開機自動啟動")

    def on_tray_option(self, key, var):
        self.cfg[key] = bool(var.get())
        save_config(self.cfg)

    def flash(self, text):
        self._flash = (text, time.monotonic() + 3)

    # ---------------- 最小化 / 系統匣 ----------------
    def show_linux_tray_hint(self, reason):
        """Linux 第一次無法顯示通知列圖示時，說明原因與安裝方式（只顯示一次）。"""
        self.cfg["linux_tray_hint_shown"] = True
        save_config(self.cfg)
        messagebox.showinfo(
            APP_NAME,
            "無法在通知列顯示 FanControl 的圖示，最小化時會縮到工作列。\n\n"
            f"原因：{reason}\n\n"
            "安裝通知列需要的套件後重新開啟即可：\n"
            "  Ubuntu／Debian／Mint：sudo apt install python3-gi gir1.2-ayatanaappindicator3-0.1\n"
            "  Fedora：sudo dnf install python3-gobject libayatana-appindicator-gtk3\n"
            "  Arch：sudo pacman -S python-gobject libayatana-appindicator\n"
            "GNOME（非 Ubuntu）另外需要「AppIndicator and KStatusNotifierItem Support」擴充套件。\n\n"
            "（重新執行新版的 sudo ./install.sh 也會自動安裝這些套件。）")

    def minimize(self, quiet=False):
        if self.tray:
            self.hide_to_tray(quiet)
        else:
            self.root.iconify()

    def hide_to_tray(self, quiet=False):
        self.root.withdraw()
        self._hidden = True
        if not quiet and not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.balloon(APP_NAME, "程式仍在背景執行並控制風扇。\n"
                                        "點一下系統匣圖示可還原，右鍵可切換模式或結束。")

    def show_window(self):
        self._hidden = False
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(50, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        if self.monitor.get():
            self.refresh_view(self.monitor.get())
        pending = getattr(self, "_pending_update", None)
        if pending:
            self._pending_update = None
            self.root.after(300, lambda: self.show_update_dialog(pending))

    def on_unmap(self, event):
        # 使用者按了視窗的「最小化」→ 改成縮到系統匣
        if event.widget is self.root and self.tray and self.cfg["minimize_to_tray"]:
            self.root.after(10, self._check_iconic)

    def _check_iconic(self):
        if not self._closing and self.root.state() == "iconic":
            self.hide_to_tray()

    def poll_tray(self):
        if self._closing:
            return
        try:
            while True:
                ev = self.tray_events.get_nowait()
                if ev[0] == "show":
                    self.show_window()
                elif ev[0] == "mode":
                    self.set_mode(ev[1])
                    self.update_preset_ui()
                elif ev[0] == "preset":
                    self.apply_preset(ev[1])
                elif ev[0] == "update":
                    self.show_window()
                    self.check_updates(manual=True)
                elif ev[0] == "exit":
                    self.quit_app()
                    return
        except queue.Empty:
            pass
        self.root.after(150, self.poll_tray)

    def update_tray(self, s):
        if not self.tray:
            return
        t = s.get("cpu_temp")
        u, rpm = s.get("cpu_usage"), s.get("fan_rpm")
        preset = preset_of(self.cfg["curve"])
        mode = {"bios": "BIOS 自動", "smart": f"智慧曲線（{preset_label(preset)}）",
                "manual": "手動"}[self.cfg["mode"]]
        if s.get("fan_fault"):
            mode = "⚠ 風扇可能故障，已交回 BIOS"
        tip = [APP_NAME,
               f"CPU {'--' if t is None else t}°C · {'--' if u is None else f'{u:.0f}'}%",
               f"風扇 {'--' if rpm is None else rpm} RPM · {mode}"]
        bats = s.get("batteries") or []
        if bats and bats[0]["capacity"] is not None and bats[0]["full"]:
            b = bats[0]
            line = f"電池 {min(100, b['capacity'] * 100 / b['full']):.0f}%"
            if b["rate"] is not None:
                line += f" · {b['rate'] / 1000:+.1f} W"
            bt = b.get("temp") or (s.get("bat_ec") or {}).get("temp")
            if bt is not None:
                line += f" · {bt:.1f}°C"
            tip.append(line)
        self.tray.update("--" if t is None else str(t), temp_color(t), "\n".join(tip))
        self.tray.set_menu_state(self.cfg["mode"], self.hw.can_control, preset)
        fault = bool(s.get("fan_fault"))
        if fault and not getattr(self, "_last_fault", False):
            self.tray.balloon("⚠ 風扇可能故障",
                              "已指定風扇轉速，但轉速持續為 0。已交回 BIOS 控制，請檢查風扇。",
                              warn=True)
        self._last_fault = fault
        emerg = bool(s.get("emergency"))
        if emerg and not self._last_emergency:
            self.tray.balloon("⚠ 過熱保護", f"CPU 溫度 {t}°C，風扇已強制全速。", warn=True)
        self._last_emergency = emerg

    # ---------------- 更新畫面 ----------------
    def refresh(self):
        if self._closing:
            return
        s = self.monitor.get()
        if s and s.get("time") != getattr(self, "_last_time", None):
            self._last_time = s.get("time")
            self.chart.push(s, draw=False)   # 由 refresh_view 重繪；縮到系統匣時不重繪
            if not self._hidden:
                self.refresh_view(s)
            self.update_tray(s)
        self.root.after(int(self.cfg["poll_interval"] * 1000), self.refresh)

    def refresh_view(self, s):
        self.update_cards(s)
        self.update_preset_ui()
        self.chart.redraw()
        msg = s.get("error") or s.get("status") or ""
        fl = getattr(self, "_flash", None)
        if fl and time.monotonic() < fl[1]:
            msg = fl[0]
        if not self.hw.can_control:
            msg = getattr(self.hw, "reason", "") or msg
        self.statusbar.config(text=msg, fg=HOT if msg.startswith("⚠") else MUTED)

    def update_cards(self, s):
        c = self.cards
        u = s.get("cpu_usage")
        parts = []
        if s.get("cpu_mhz"):
            parts.append(f"{s['cpu_mhz'] / 1000:.2f} GHz")
        if s.get("cpu_watts") is not None:
            parts.append(f"{s['cpu_watts']:.1f} W")
        if s.get("turbo") is False:
            parts.append("Turbo 關")
        if s.get("max_state") is not None and s["max_state"] < 100:
            parts.append(f"上限 {s['max_state']}%")
        sub = " · ".join(parts) or "總使用率（所有核心）"
        if s.get("throttle"):
            sub += f"\n降頻：{'、'.join(s['throttle'])}"
        c["cpu"].set("--" if u is None else f"{u:.0f}%", sub,
                     BLUE, None if u is None else u / 100)

        t = s.get("cpu_temp")
        src = "EC 0x78" if self.hw.can_control else "ACPI 熱區（WMI）"
        c["temp"].set("--" if t is None else f"{t}°C",
                      f"來源：{src}" + (" · 過熱保護中" if s.get("emergency") else ""),
                      temp_color(t), None if t is None else t / 100)

        rpm, reg = s.get("fan_rpm"), s.get("fan_reg")
        if self.hw.can_control:
            tgt = s.get("target")
            sub = f"EC 狀態：{describe_fan_reg(reg)}"
            if tgt is not None:
                sub += f" · 目標：{level_text(tgt)}"
            if s.get("fan_fault"):
                c["fan"].set("--" if rpm is None else f"{rpm} RPM",
                             "⚠ 風扇可能故障，已交回 BIOS\n重新選擇模式可再試一次", HOT, 0)
            else:
                c["fan"].set("--" if rpm is None else f"{rpm} RPM", sub, TEAL,
                             None if rpm is None else rpm / self.chart.rpm_max)
        else:
            c["fan"].set("--", "需要 EC 驅動才能讀取", MUTED)

        temps = s.get("ec_temps") or [None] * 8
        lines = []
        for i in range(0, 8, 4):
            lines.append("  ".join(
                f"{TEMP_REGS[j]:02X}:{'--' if temps[j] is None else f'{temps[j]:>2}'}"
                for j in range(i, i + 4)))
        hot = [x for x in temps if x is not None]
        c["ec"].set("\n".join(lines), "0x78 = CPU；其他依機型而定",
                    FG if hot else MUTED, None if not hot else max(hot) / 100)
        c["ec"].value.config(fg=FG)

        bats = s.get("batteries") or []
        if not bats:
            for k in ("bat", "health", "rate"):
                c[k].set("--", "未偵測到電池", MUTED)
            bt = s.get("bat_ec_temp")
            c["btemp"].set("--" if bt is None else f"{bt}°C", "點此執行電池溫度診斷", temp_color(bt))
            return
        b = bats[0]
        extra = f"（共 {len(bats)} 顆，顯示第 1 顆）" if len(bats) > 1 else ""
        full, cap, rate, state = b["full"], b["capacity"], b["rate"], b["state"]
        pct = None
        if cap is not None and full:
            pct = max(0.0, min(100.0, cap * 100.0 / full))
        if state & BATTERY_CHARGING:
            st = "充電中"
        elif state & BATTERY_DISCHARGING:
            st = "放電中（電池供電）"
        elif state & BATTERY_POWER_ON_LINE:
            st = "AC 電源 · 未充電"
        else:
            st = "閒置"
        eta = None
        if rate and cap is not None and not b["relative"]:
            if rate < 0:
                eta = fmt_hours(cap / -rate)
                eta = f"剩餘約 {eta}" if eta else None
            elif rate > 0 and full:
                eta = fmt_hours(max(0, full - cap) / rate)
                eta = f"充滿約 {eta}" if eta else None
        sub = st + (f"\n{eta}" if eta else "")
        if cap is not None and not b["relative"]:
            sub += f"\n{cap / 1000:.1f} / {full / 1000:.1f} Wh"
        pc = GREEN if pct is None or pct > 30 else (YELLOW if pct > 15 else HOT)
        c["bat"].set("--" if pct is None else f"{pct:.0f}%", sub + extra, pc,
                     None if pct is None else pct / 100)

        if b["designed"] and not b["relative"]:
            h = b["full"] * 100.0 / b["designed"]
            hc = GREEN if h >= 80 else (YELLOW if h >= 60 else HOT)
            sub = f"滿充 {b['full'] / 1000:.1f} Wh / 設計 {b['designed'] / 1000:.1f} Wh"
            ec_cyc = (s.get("bat_ec") or {}).get("cycles")
            if b["cycles"]:
                sub += f"\n循環 {b['cycles']} 次"
            elif ec_cyc:
                sub += f"\n循環 {ec_cyc} 次（EC）"
            else:
                sub += "\n循環次數：不支援"
            name = " ".join(x for x in (b.get("maker"), b.get("name"), b.get("chem")) if x)
            if name:
                sub += f" · {name}"
            c["health"].set(f"{h:.0f}%", sub, hc, h / 100)
        else:
            c["health"].set("--", "電池未回報容量資訊", MUTED)

        bt, src = b.get("temp"), "Windows 電池驅動"
        if bt is None:
            bt, src = (s.get("bat_ec") or {}).get("temp"), "EC 電池資料（每 10 秒）"
        if bt is None:
            bt, src = s.get("bat_ec_temp"), f"EC 0x{self.cfg['battery_temp_ec_reg']:02X}"
        if bt is None:
            why = getattr(self.hw, "ec_status", "") if self.cfg["battery_ec_page"] else ""
            c["btemp"].set("--", (f"無法讀取：{why}" if why else "此電池/驅動未提供溫度")
                           + "\n▶ 點此執行電池溫度診斷", MUTED)
        else:
            c["btemp"].set(f"{bt:.1f}°C", f"來源：{src}\n點此執行電池溫度診斷",
                           temp_color(bt + 15), bt / 60)

        v = b.get("voltage")
        if rate is None:
            c["rate"].set("--", "驅動未回報充放電速率", MUTED)
        else:
            w = rate / 1000.0
            amps = f" · {abs(rate) / v:.2f} A" if v else ""
            volt = f"{v / 1000:.2f} V" if v else "電壓未知"
            kind = "充電" if w > 0.05 else ("放電" if w < -0.05 else "無電流")
            col = GREEN if w > 0.05 else (ORANGE if w < -0.05 else MUTED)
            c["rate"].set(f"{w:+.1f} W", f"{kind} · {volt}{amps}", col, min(1, abs(w) / 65))

    def on_close(self):
        if self.tray and self.cfg["close_to_tray"]:
            self.hide_to_tray()
        else:
            self.quit_app()

    def quit_app(self):
        if self._closing:
            return
        self._closing = True
        shutdown(self.monitor, self.controller, self.hw)
        if self.tray:
            self.tray.stop()
        self.root.destroy()


_shutdown_done = False


def shutdown(monitor, controller, hw):
    global _shutdown_done
    if _shutdown_done:
        return
    _shutdown_done = True
    if monitor:
        monitor.stop_event.set()
        if monitor.is_alive():
            monitor.join(timeout=3)
    if controller:
        controller.restore_bios()
    if hw:
        hw.close()
