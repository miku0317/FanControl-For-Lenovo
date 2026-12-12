"""檢查更新、更新視窗與一鍵更新。"""

import threading
import time
import tkinter as tk
from tkinter import messagebox

from .config import save_config
from .platform import IS_LINUX
from .update import RELEASES_URL, fetch_latest_release, is_newer, perform_update, restart_self, update_method
from .version import APP_NAME, VERSION
from .widgets import BG, CARD, CARD2, FG, MUTED, YELLOW


class UpdateMixin:
    """由 gui.App 繼承；使用 App 的 self.root、self.cfg、self.monitor 等屬性。"""

    # ---------------- 檢查更新 ----------------
    def check_updates(self, manual=False):
        if getattr(self, "_checking_update", False):
            return
        self._checking_update = True
        if manual:
            self.flash("正在檢查更新…")
        result = {}

        def worker():
            try:
                result["release"] = fetch_latest_release()
            except Exception as e:  # noqa: BLE001  網路錯誤、GitHub 無回應等
                result["error"] = str(e)

        def done():
            if "release" not in result and "error" not in result:
                self.root.after(300, done)
                return
            self._checking_update = False
            if "error" in result:
                if manual:
                    messagebox.showerror(APP_NAME, f"無法檢查更新：{result['error']}\n\n"
                                                   f"可以直接到發佈頁查看：{RELEASES_URL}")
                return
            rel = result["release"]
            self.cfg["last_update_check"] = time.time()
            save_config(self.cfg)
            if not is_newer(rel):
                if manual:
                    messagebox.showinfo(APP_NAME, f"目前已是最新版本（v{VERSION}）。")
                return
            if not manual and rel["tag"] == self.cfg["skip_version"]:
                return
            if not manual and self.cfg["auto_install_updates"] and update_method():
                self.run_update(rel)              # 自動下載安裝並重新啟動
                return
            self.flash(f"有新版本 {rel['tag']} 可以下載")
            if self._hidden and self.tray:          # 縮在系統匣：先跳通知，還原視窗時再顯示
                self._pending_update = rel
                self.tray.balloon(APP_NAME, f"有新版本 {rel['tag']}，點一下圖示查看。")
                return
            self.show_update_dialog(rel)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(300, done)

    def run_update(self, rel, status=None, on_fail=None):
        """背景下載並安裝 rel，成功後重新啟動；status 是顯示進度的 Label（可省略）。"""
        def say(text):
            self.root.after(0, lambda: (status.config(text=text) if status and status.winfo_exists()
                                        else self.flash(text)))

        def progress(done, total):
            say(f"下載中… {done * 100 // total}%" if total else f"下載中… {done // 1024} KB")
        result = {}

        def worker():
            try:
                result["tag"] = perform_update(rel, progress)
            except Exception as e:  # noqa: BLE001
                result["error"] = str(e)

        def done():
            if not result:
                self.root.after(200, done)
                return
            if "error" in result:
                say(f"更新失敗：{result['error']}")
                if on_fail:
                    on_fail(result["error"])
                else:
                    messagebox.showerror(APP_NAME, f"自動更新失敗：{result['error']}\n\n"
                                                   f"可以到發佈頁手動下載：{rel['url']}")
                return
            say(f"已更新到 {result['tag']}，正在重新啟動…")
            if self.tray and self._hidden:
                self.tray.balloon(APP_NAME, f"已更新到 {result['tag']}，正在重新啟動。")
            try:
                restart_self(minimized=self._hidden)
            except OSError as e:
                messagebox.showinfo(APP_NAME, f"已更新到 {result['tag']}，請手動重新開啟 FanControl。（{e}）")
            self.root.after(500, self.quit_app)
        say("下載中…")
        threading.Thread(target=worker, daemon=True).start()
        self.root.after(200, done)

    def show_update_dialog(self, rel):
        import webbrowser
        P = self.px
        win = tk.Toplevel(self.root, bg=BG)
        win.title(f"{APP_NAME} — 有新版本")
        win.geometry(f"{P(560)}x{P(440)}")
        win.transient(self.root)
        tk.Label(win, text=f"有新版本 {rel['tag']}", bg=BG, fg=FG, font=(self.font, 13, "bold"),
                 anchor="w").pack(fill="x", padx=P(14), pady=(P(12), 0))
        tk.Label(win, text=f"目前版本 v{VERSION}", bg=BG, fg=MUTED, font=(self.font, 9),
                 anchor="w").pack(fill="x", padx=P(14))
        txt = tk.Text(win, bg=CARD, fg=FG, font=(self.font, 9), relief="flat", wrap="word",
                      height=10, padx=P(8), pady=P(6))
        txt.pack(fill="both", expand=True, padx=P(14), pady=P(8))
        txt.insert("1.0", rel["notes"] or "（沒有更新說明）")
        txt.config(state="disabled")
        method = update_method()
        asset = "FanControl-Linux.tar.gz" if IS_LINUX else "FanControl.exe"
        if method:
            hint = "按「立即更新」會自動下載、驗證檢查碼並安裝，完成後自動重新啟動（設定會保留）。"
        elif IS_LINUX:
            hint = ("這個安裝方式無法自動更新：請下載後解壓縮，在資料夾中執行 sudo ./install.sh"
                    "（用 install.sh 安裝後，之後的版本就能自動更新）。")
        else:
            hint = "請下載新的 FanControl.exe，關閉本程式後取代舊檔（設定會保留）。"
        tk.Label(win, text=hint, bg=BG, fg=MUTED, font=(self.font, 8), anchor="w", justify="left",
                 wraplength=P(530)).pack(fill="x", padx=P(14))
        auto = tk.BooleanVar(value=self.cfg["check_updates"])
        tk.Checkbutton(win, text="啟動時自動檢查更新", variable=auto,
                       command=lambda: (self.cfg.__setitem__("check_updates", bool(auto.get())),
                                        save_config(self.cfg)),
                       bg=BG, fg=FG, selectcolor=CARD2, activebackground=BG, activeforeground=FG,
                       font=(self.font, 9), anchor="w", highlightthickness=0).pack(
            fill="x", padx=P(10), pady=(P(4), 0))
        if method:
            ai = tk.BooleanVar(value=self.cfg["auto_install_updates"])
            tk.Checkbutton(win, text="有新版時自動下載並安裝（完成後自動重新啟動）", variable=ai,
                           command=lambda: (self.cfg.__setitem__("auto_install_updates", bool(ai.get())),
                                            save_config(self.cfg)),
                           bg=BG, fg=FG, selectcolor=CARD2, activebackground=BG, activeforeground=FG,
                           font=(self.font, 9), anchor="w", highlightthickness=0).pack(
                fill="x", padx=P(10))
        status = tk.Label(win, text="", bg=BG, fg=YELLOW, font=(self.font, 9), anchor="w")
        status.pack(fill="x", padx=P(14))
        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=P(14), pady=P(10))
        url = rel["assets"].get(asset) or rel["url"]

        def skip():
            self.cfg["skip_version"] = rel["tag"]
            save_config(self.cfg)
            win.destroy()
        btns = []
        if method:
            def update_now():
                for b in btns:
                    b.config(state="disabled")
                self.run_update(rel, status, on_fail=lambda e: [b.config(state="normal") for b in btns])
            btns.append(self._button(bar, "立即更新", update_now, accent=True))
            btns[-1].pack(side="left")
        btns.append(self._button(bar, "下載新版" if not method else "手動下載",
                                 lambda: (webbrowser.open(url), win.destroy()), accent=not method))
        btns[-1].pack(side="left", padx=(P(6) if method else 0, 0))
        self._button(bar, "查看發佈頁", lambda: webbrowser.open(rel["url"])).pack(
            side="left", padx=(P(6), 0))
        self._button(bar, "稍後提醒", win.destroy).pack(side="right")
        self._button(bar, "略過這個版本", skip).pack(side="right", padx=(0, P(6)))
