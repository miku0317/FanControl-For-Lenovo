"""「CPU 效能」視窗：Turbo、最大處理器狀態、功率上限、Turbo 倍頻。"""

import tkinter as tk
from tkinter import messagebox

from .config import save_config
from .cpupower import TURBO_MAX_BINS, validate_turbo_ratios
from .ec import PAWNIO_DOWNLOAD_URL
from .platform import IS_LINUX
from .version import APP_NAME
from .widgets import BG, CARD, CARD2, FG, HOT, LINE, MUTED, YELLOW


class CpuWindowMixin:
    """由 gui.App 繼承；使用 App 的 self.root、self.cfg、self.monitor 等屬性。"""

    # ---------------- 結束 ----------------
    # ---------------- CPU 效能 ----------------
    def set_turbo(self, on, quiet=False):
        ps = self.monitor.psettings
        if not ps:
            return False
        try:
            cur = ps.boost_mode()
            if on:
                ps.set_boost_mode(self.cfg["turbo_on_value"] if cur == 0 else cur)
            else:
                if cur:
                    self.cfg["turbo_on_value"] = cur      # 記住原本的模式，開啟時還原
                ps.set_boost_mode(0)
        except OSError as e:
            if not quiet:
                messagebox.showerror(APP_NAME, f"無法變更 Turbo 設定：{e}")
            return False
        save_config(self.cfg)
        self.monitor.refresh_power_settings()
        var = getattr(self, "_turbo_var", None)
        if var is not None:
            try:
                var.set("on" if on else "off")
            except tk.TclError:
                pass
        if not quiet:
            self.flash(f"Turbo Boost 已{'開啟' if on else '關閉'}")
        return True

    def open_cpu_window(self):
        win = getattr(self, "_cpu_win", None)
        if win is not None and win.winfo_exists():
            win.deiconify()
            win.lift()
            return
        m = self.monitor
        win = self._cpu_win = tk.Toplevel(self.root, bg=BG)
        win.title(f"{APP_NAME} — CPU 效能")
        win.geometry(f"{self.px(1000)}x{self.px(520)}")
        P = self.px
        cols = []

        def section(title, col):
            if not cols:                    # 左右兩欄（T430 螢幕高度有限）
                body = tk.Frame(win, bg=BG)
                body.pack(fill="both", expand=True, padx=P(6))
                for i in range(2):
                    c = tk.Frame(body, bg=BG)
                    c.grid(row=0, column=i, sticky="nsew")
                    body.columnconfigure(i, weight=1, uniform="c")
                    cols.append(c)
            f = tk.Frame(cols[col], bg=CARD, highlightthickness=1, highlightbackground=LINE)
            f.pack(fill="x", padx=P(6), pady=(P(8), 0))
            tk.Label(f, text=title, bg=CARD, fg=FG, font=(self.font, 10, "bold"),
                     anchor="w").pack(fill="x", padx=P(12), pady=(P(8), P(2)))
            return f

        def note(parent, text, color=MUTED):
            lb = tk.Label(parent, text=text, bg=CARD, fg=color, font=(self.font, 8),
                          anchor="w", justify="left")
            lb.pack(fill="x", padx=P(12), pady=(0, P(4)))
            lb.bind("<Configure>", lambda e: lb.config(wraplength=max(100, e.width - 4)))
            return lb

        name = getattr(m.freq, "name", "") if m.freq else ""
        tk.Label(win, text=name or "CPU", bg=BG, fg=FG, font=(self.font, 11, "bold"),
                 anchor="w").pack(fill="x", padx=P(14), pady=(P(10), 0))
        live = tk.Label(win, text="", bg=BG, fg=MUTED, font=(self.font, 9), anchor="w")
        live.pack(fill="x", padx=P(14))

        # ---- Turbo／最大處理器狀態 ----
        f = section("Turbo Boost 與最大處理器狀態", 0)
        ps = m.psettings
        if not ps:
            note(f, "無法讀取 Windows 電源設定。", HOT)
        else:
            try:
                boost, state = ps.boost_mode(), ps.max_state()
            except OSError:
                boost, state = 2, 100
            self._turbo_var = tk.StringVar(value="on" if boost else "off")
            row = tk.Frame(f, bg=CARD)
            row.pack(fill="x", padx=P(8))
            for text, val in (("Turbo 開啟", "on"), ("Turbo 關閉（較涼、較安靜）", "off")):
                tk.Radiobutton(row, text=text, value=val, variable=self._turbo_var,
                               command=lambda: self.set_turbo(self._turbo_var.get() == "on"),
                               bg=CARD, fg=FG, selectcolor=CARD2, activebackground=CARD,
                               activeforeground=FG, font=(self.font, 10),
                               highlightthickness=0).pack(side="left", padx=(0, P(12)))
            row2 = tk.Frame(f, bg=CARD)
            row2.pack(fill="x", padx=P(12), pady=(P(4), 0))
            tk.Label(row2, text="最大處理器狀態", bg=CARD, fg=FG, font=(self.font, 9)).pack(side="left")
            st_lbl = tk.Label(row2, text=f"{state}%", bg=CARD, fg=FG, font=(self.font, 9, "bold"))
            st_lbl.pack(side="right")
            scale = tk.Scale(f, from_=50, to=100, orient="horizontal", showvalue=False,
                             resolution=5, bg="#aab3c0", troughcolor=CARD2, highlightthickness=0,
                             bd=0, sliderrelief="flat", sliderlength=P(22), width=P(12),
                             command=lambda v: st_lbl.config(text=f"{int(float(v))}%"))
            scale.set(state)
            scale.pack(fill="x", padx=P(12))

            def apply_state(_e=None):
                try:
                    ps.set_max_state(int(scale.get()))
                    m.refresh_power_settings()
                    self.flash(f"最大處理器狀態已設為 {int(scale.get())}%")
                except OSError as e:
                    messagebox.showerror(APP_NAME, f"無法變更：{e}", parent=win)
            scale.bind("<ButtonRelease-1>", apply_state)
            link = tk.BooleanVar(value=self.cfg["turbo_link_presets"])
            tk.Checkbutton(f, text="切換安靜／平衡／效能時同時調整 Turbo（安靜 = 關閉，其他 = 開啟）",
                           variable=link, command=lambda: (self.cfg.__setitem__(
                               "turbo_link_presets", bool(link.get())), save_config(self.cfg)),
                           bg=CARD, fg=FG, selectcolor=CARD2, activebackground=CARD,
                           activeforeground=FG, font=(self.font, 9), anchor="w",
                           highlightthickness=0).pack(fill="x", padx=P(8))
            src = ("使用 Linux cpufreq（intel_pstate 的 no_turbo／max_perf_pct，或 acpi-cpufreq 的 boost）。"
                   if IS_LINUX else "使用 Windows 電源計畫設定（插電與電池都會套用），不需要額外驅動。")
            note(f, src + "關閉 Turbo 後 CPU 最高只跑基本頻率，溫度、噪音與耗電會明顯降低"
                          + ("。" if IS_LINUX else "；最大處理器狀態低於 100% 也會停用 Turbo。"))

        # ---- 功率上限 ----
        f = section("功率上限 PL1／PL2（進階）", 1)
        cp = m.cpu_power
        if not cp:
            note(f, f"目前無法使用：{m.cpu_power_err or '未載入'}", YELLOW)
            if IS_LINUX:
                note(f, "這個功能需要 root（root 小幫手）與 msr 核心模組：sudo modprobe msr"
                        "（linux/install.sh 會設定開機自動載入）。若啟用了 Secure Boot，"
                        "核心 lockdown 會禁止存取 MSR。")
            else:
                note(f, "這個功能需要能讀寫 CPU 暫存器（MSR）的驅動。建議安裝 PawnIO：它有數位簽章，"
                        "LibreHardwareMonitor 等軟體也改用它，不會被 Windows Defender 封鎖。"
                        "安裝後重新開啟本程式即可（程式已內含所需的 PawnIO 模組）。"
                        "（舊的 WinRing0 有已知安全漏洞 CVE-2020-14979，不建議使用。）")
                import webbrowser
                self._button(f, "開啟 PawnIO 下載頁", lambda: webbrowser.open(PAWNIO_DOWNLOAD_URL)).pack(
                    anchor="w", padx=P(12), pady=(0, P(8)))
        else:
            info = tk.Label(f, text="", bg=CARD, fg=FG, font=(self.mono, 9), anchor="w",
                            justify="left")
            info.pack(fill="x", padx=P(12))
            info.bind("<Configure>", lambda e: info.config(wraplength=max(100, e.width - 4)))
            row = tk.Frame(f, bg=CARD)
            row.pack(fill="x", padx=P(12), pady=P(6))
            tdp = cp.tdp or 35
            lim = cp.limits()
            sp1 = self._spin(row, 5, int(tdp * 1.6), width=6)
            sp2 = self._spin(row, 5, int(tdp * 2), width=6)
            for lbl, sp, val in (("PL1（長時間）", sp1, self.cfg["pl1"] or lim["pl1"]),
                                 ("PL2（短時間）", sp2, self.cfg["pl2"] or lim["pl2"])):
                tk.Label(row, text=lbl, bg=CARD, fg=FG, font=(self.font, 9)).pack(side="left")
                sp.delete(0, "end")
                sp.insert(0, f"{val:g}")
                sp.pack(side="left", padx=(P(4), 0))
                tk.Label(row, text="W", bg=CARD, fg=FG, font=(self.font, 9)).pack(
                    side="left", padx=(P(2), P(12)))

            def refresh_info():
                try:
                    L = cp.limits()
                except OSError as e:
                    info.config(text=f"讀取失敗：{e}")
                    return
                fac = self.cfg["pl_factory"]
                info.config(text=(f"驅動：{cp.backend} ｜ TDP {tdp:g} W ｜ {'🔒 BIOS 已鎖定' if L['locked'] else '未鎖定'}\n"
                                  f"目前 PL1 {L['pl1']:g} W、PL2 {L['pl2']:g} W、時間窗 {L['tau']:g} 秒"
                                  + (f"\n原廠值：PL1 {fac[0]:g} W、PL2 {fac[1]:g} W" if fac else "")))
                for w in btns:
                    w.config(state="disabled" if L["locked"] else "normal")

            def apply(values=None):
                try:
                    pl1, pl2 = values or (float(sp1.get()), float(sp2.get()))
                except ValueError:
                    messagebox.showerror(APP_NAME, "請輸入數字", parent=win)
                    return
                if not (5 <= pl1 <= tdp * 1.6 and pl1 <= pl2 <= tdp * 2):
                    messagebox.showerror(APP_NAME, f"範圍：PL1 5–{tdp * 1.6:g} W，"
                                                   f"PL2 需 ≥ PL1 且 ≤ {tdp * 2:g} W", parent=win)
                    return
                if values is None and (pl1 > tdp or pl2 > tdp * 1.25) and not messagebox.askyesno(
                        APP_NAME, "提高功率上限會讓 CPU 維持較高頻率更久，溫度與耗電都會上升，"
                                  "可能更常觸發過熱保護。T430 的散熱有限，雙核 CPU 通常提升不多。\n\n"
                                  "設定在重新開機後會由 BIOS 還原。要繼續嗎？", parent=win):
                    return
                try:
                    cp.set_limits(pl1, pl2)
                except (OSError, ValueError) as e:
                    messagebox.showerror(APP_NAME, f"套用失敗：{e}", parent=win)
                    return
                self.cfg["pl1"], self.cfg["pl2"] = (None, None) if values else (pl1, pl2)
                save_config(self.cfg)
                if values:
                    sp1.delete(0, "end")
                    sp1.insert(0, f"{pl1:g}")
                    sp2.delete(0, "end")
                    sp2.insert(0, f"{pl2:g}")
                refresh_info()
                self.flash(f"功率上限已設為 PL1 {pl1:g} W、PL2 {pl2:g} W")

            b1 = self._button(row, "套用", apply)
            b1.pack(side="left")
            fac = self.cfg["pl_factory"]
            b2 = self._button(row, "還原原廠值", lambda: apply(tuple(fac)) if fac else None)
            b2.pack(side="left", padx=(P(6), 0))
            btns = [b1, b2]
            auto = tk.BooleanVar(value=self.cfg["pl_apply_on_start"])
            tk.Checkbutton(f, text="程式啟動時自動套用上面的設定（重開機後 BIOS 會還原成原廠值）",
                           variable=auto, command=lambda: (self.cfg.__setitem__(
                               "pl_apply_on_start", bool(auto.get())), save_config(self.cfg)),
                           bg=CARD, fg=FG, selectcolor=CARD2, activebackground=CARD,
                           activeforeground=FG, font=(self.font, 9), anchor="w",
                           highlightthickness=0).pack(fill="x", padx=P(8))
            note(f, "PL1 是長時間可維持的功率，PL2 是短時間爆發的功率。"
                    "T430 多半是溫度先到頂而降頻，提高上限的效果有限；若「降頻原因」常出現「功率上限」才有幫助。")
            refresh_info()

        if cp:
            self._build_turbo_ratio_section(section("Turbo 倍頻（超頻）", 0), win, cp, note)

        tk.Label(win, text="※ 第三代 Intel CPU（Ivy Bridge）不支援用軟體降壓，因此沒有降壓選項。",
                 bg=BG, fg=MUTED, font=(self.font, 8), anchor="w").pack(
            fill="x", padx=P(14), pady=(P(8), 0))
        self._button(win, "關閉", win.destroy).pack(anchor="e", padx=P(12), pady=P(10))

        def tick():
            if not win.winfo_exists():
                return
            s = m.get()
            parts = []
            if s.get("cpu_mhz"):
                parts.append(f"目前頻率 {s['cpu_mhz'] / 1000:.2f} GHz")
            if m.freq:
                parts.append(f"基本頻率 {m.freq.base_mhz / 1000:.2f} GHz")
            if s.get("cpu_watts") is not None:
                parts.append(f"CPU 功耗 {s['cpu_watts']:.1f} W")
            if m.cpu_power:
                parts.append("降頻原因：" + ("、".join(s.get("throttle") or []) or "無"))
            live.config(text=" ｜ ".join(parts))
            win.after(1000, tick)
        tick()

    def _build_turbo_ratio_section(self, f, win, cp, note):
        P = self.px
        try:
            pinfo, cur = cp.platform_info(), cp.turbo_ratios()
        except OSError as e:
            note(f, f"無法讀取 Turbo 倍頻：{e}", HOT)
            return
        fac = self.cfg["turbo_factory"] or cur
        base, prog = pinfo["base"], pinfo["programmable"]
        info = tk.Label(f, text="", bg=CARD, fg=FG, font=(self.mono, 9), anchor="w", justify="left")
        info.pack(fill="x", padx=P(12))
        row = tk.Frame(f, bg=CARD)
        row.pack(fill="x", padx=P(12), pady=P(6))
        spins = []
        start = self.cfg["turbo_ratios"] or cur
        for i in range(4):
            tk.Label(row, text=f"{i + 1} 核", bg=CARD, fg=FG, font=(self.font, 9)).pack(
                side="left", padx=(0 if i == 0 else P(8), P(2)))
            sp = self._spin(row, fac[i] - 10, fac[i] + TURBO_MAX_BINS, width=3)
            sp.delete(0, "end")
            sp.insert(0, str(start[i]))
            sp.pack(side="left")
            spins.append(sp)

        def ghz(r):
            return f"{r / 10:.1f} GHz"

        def refresh():
            try:
                now = cp.turbo_ratios()
            except OSError as e:
                info.config(text=f"讀取失敗：{e}")
                return
            info.config(text=(f"基本倍頻 {base}（{ghz(base)}）｜ 原廠 {'/'.join(map(str, fac))}\n"
                              f"目前 {'/'.join(map(str, now))} ＝ 1 核最高 {ghz(now[0])}、"
                              f"4 核 {ghz(now[3])}\n"
                              f"可調整：{'是' if prog else '否（BIOS 未開放超頻）'}"))

        def apply(values=None):
            try:
                vals = validate_turbo_ratios(values or [int(sp.get()) for sp in spins], fac)
            except ValueError as e:
                messagebox.showerror(APP_NAME, f"設定錯誤：{e}", parent=win)
                return
            if values is None and any(v > x for v, x in zip(vals, fac)) and not messagebox.askyesno(
                    APP_NAME, "超頻會提高 CPU 電壓、溫度與耗電，T430 的散熱有限。\n\n"
                              "建議每次只加 1，並用 Cinebench 等燒機 10 分鐘確認穩定；"
                              "不穩定時可能當機或藍屏，重新開機就會恢復原廠倍頻。\n\n要繼續嗎？",
                    parent=win):
                return
            try:
                got = cp.set_turbo_ratios(vals)
            except OSError as e:
                messagebox.showerror(APP_NAME, f"套用失敗：{e}", parent=win)
                return
            if got != vals:
                messagebox.showwarning(APP_NAME, f"CPU 只接受 {'/'.join(map(str, got))}"
                                                 "（已達上限或 BIOS 限制）。", parent=win)
            self.cfg["turbo_ratios"] = None if values else got
            save_config(self.cfg)
            for sp, v in zip(spins, got):
                sp.delete(0, "end")
                sp.insert(0, str(v))
            refresh()
            self.flash(f"Turbo 倍頻已設為 {'/'.join(map(str, got))}")

        b1 = self._button(row, "套用", apply)
        b1.pack(side="left", padx=(P(10), 0))
        b2 = self._button(row, "還原原廠值", lambda: apply(list(fac)))
        b2.pack(side="left", padx=(P(6), 0))
        auto = tk.BooleanVar(value=self.cfg["turbo_apply_on_start"])
        cb = tk.Checkbutton(f, text="程式啟動時自動套用（重開機後 CPU 會恢復原廠倍頻）",
                            variable=auto, command=lambda: (self.cfg.__setitem__(
                                "turbo_apply_on_start", bool(auto.get())), save_config(self.cfg)),
                            bg=CARD, fg=FG, selectcolor=CARD2, activebackground=CARD,
                            activeforeground=FG, font=(self.font, 9), anchor="w",
                            highlightthickness=0, disabledforeground=MUTED)
        cb.pack(fill="x", padx=P(8))
        if not prog:
            for w in spins + [b1, b2, cb]:
                w.config(state="disabled")
            note(f, "BIOS 沒有開放調整 Turbo 倍頻。刷過 1vyrain 的機器，可在 BIOS 進階選單中"
                    "尋找超頻（OverClocking）相關選項並啟用。", YELLOW)
        note(f, f"每個數值最多比原廠高 {TURBO_MAX_BINS}，核心越多倍頻需相同或越低。"
                "建議每次只加 1 並燒機確認穩定。若自動套用後 3 分鐘內當機，下次啟動會自動略過並提醒你。")
        refresh()
