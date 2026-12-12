"""電池溫度診斷視窗與 EC 電池資料頁掃描。"""

import threading
import tkinter as tk
from tkinter import messagebox

from .diag import analyze_battery_pages, run_battery_diag, save_diag_report
from .version import APP_NAME
from .widgets import BG, CARD, FG, MUTED


class BatteryDiagMixin:
    """由 gui.App 繼承；使用 App 的 self.root、self.cfg、self.monitor 等屬性。"""

    # ---------------- 電池溫度診斷 ----------------
    def open_battery_diag(self):
        win = getattr(self, "_diag_win", None)
        if win is not None and win.winfo_exists():
            win.deiconify()
            win.lift()
            return
        win = self._diag_win = tk.Toplevel(self.root, bg=BG)
        win.title(f"{APP_NAME} — 電池溫度診斷")
        win.geometry(f"{self.px(780)}x{self.px(540)}")
        tk.Label(win, text="讀取所有可能的電池溫度來源（全部唯讀，不會寫入硬體）。"
                           "完成後請把報告提供給開發者。",
                 bg=BG, fg=MUTED, font=(self.font, 9), anchor="w", justify="left",
                 wraplength=self.px(740)).pack(fill="x", padx=self.px(12), pady=(self.px(10), 0))
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=self.px(12), pady=self.px(8))
        sb = tk.Scrollbar(body)
        sb.pack(side="right", fill="y")
        txt = tk.Text(body, bg=CARD, fg=FG, insertbackground=FG, font=(self.mono, 9),
                      relief="flat", wrap="word", yscrollcommand=sb.set,
                      padx=self.px(8), pady=self.px(6))
        txt.pack(side="left", fill="both", expand=True)
        sb.config(command=txt.yview)
        txt.insert("1.0", "正在讀取，約需 10–60 秒…")
        txt.config(state="disabled")
        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=self.px(12), pady=(0, self.px(10)))
        status = tk.Label(bar, text="", bg=BG, fg=MUTED, font=(self.font, 9), anchor="w")
        status.pack(side="left", fill="x", expand=True)
        self._button(bar, "關閉", win.destroy).pack(side="right")
        copy_btn = self._button(bar, "複製報告", lambda: self._copy_text(report["text"], status))
        copy_btn.pack(side="right", padx=self.px(6))
        copy_btn.config(state="disabled")
        scan_btn = self._button(bar, "進階：掃描 EC 電池資料頁（實驗性）",
                                lambda: self._battery_page_scan(win, txt, status, report, scan_btn))
        scan_btn.pack(side="right")
        scan_btn.config(state="disabled")
        report = {"text": None, "path": None}

        def worker():
            try:
                text = run_battery_diag(self.hw, self.monitor.battery, self.cfg)
            except Exception as e:  # noqa: BLE001
                text = f"診斷失敗：{e}"
            report["path"] = save_diag_report(text)
            report["text"] = text

        def poll():
            if not win.winfo_exists():
                return
            if report["text"] is None:
                win.after(300, poll)
                return
            txt.config(state="normal")
            txt.delete("1.0", "end")
            txt.insert("1.0", report["text"])
            txt.config(state="disabled")
            copy_btn.config(state="normal")
            if hasattr(self.hw, "scan_battery_pages"):
                scan_btn.config(state="normal")
            status.config(text=f"已儲存：{report['path']}" if report["path"] else "（無法儲存檔案）")

        threading.Thread(target=worker, daemon=True).start()
        poll()

    def _battery_page_scan(self, win, txt, status, report, btn):
        if not messagebox.askyesno(
                APP_NAME,
                "進階掃描會暫時切換 EC 的「電池資料頁」選擇暫存器（0x81），"
                "逐頁讀取電池資料，完成後立即還原。\n\n"
                "這個暫存器只決定顯示哪一頁電池資料，不會控制任何硬體；"
                "最壞情況是 Windows 在同一瞬間讀到一次錯誤的電量數值，下次更新就會恢復。\n\n"
                "掃描前請先記下 Lenovo 軟體顯示的電池溫度，以便比對。要繼續嗎？",
                parent=win):
            return
        btn.config(state="disabled")
        status.config(text="掃描中…")
        snap = self.monitor.get()
        b = (snap.get("batteries") or [{}])[0]
        ref = {"剩餘容量 mWh": b.get("capacity"), "滿充容量 mWh": b.get("full"),
               "設計容量 mWh": b.get("designed"), "電壓 mV": b.get("voltage")}
        result = {}

        def worker():
            try:
                orig, pages = self.hw.scan_battery_pages()
                result["lines"] = analyze_battery_pages(orig, pages, ref)
            except Exception as e:  # noqa: BLE001
                result["lines"] = [f"掃描失敗：{e}"]

        def poll():
            if not win.winfo_exists():
                return
            if "lines" not in result:
                win.after(200, poll)
                return
            extra = "\n\n【4】EC 電池資料頁掃描（實驗性）\n" + "\n".join("  " + x for x in result["lines"])
            report["text"] = (report["text"] or "") + extra
            report["path"] = save_diag_report(report["text"])
            txt.config(state="normal")
            txt.insert("end", extra)
            txt.see("end")
            txt.config(state="disabled")
            status.config(text=f"掃描完成，已儲存：{report['path']}")

        threading.Thread(target=worker, daemon=True).start()
        poll()

    def _copy_text(self, text, status):
        if text:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            status.config(text="已複製到剪貼簿")
