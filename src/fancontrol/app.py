"""主程式：依平台建立硬體物件並啟動介面。"""

import atexit
import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox

from .config import load_config, save_config
from .control import FanController, Monitor
from .cpupower import CpuPower, DemoCpuFreq, DemoPowerSettings, demo_cpu_power, validate_turbo_ratios
from .ec import ECError, PAWNIO_DOWNLOAD_URL, PortIOError, UnsupportedModel, open_ec
from .gui import App, shutdown
from .hardware import DemoCpu, DemoHardware, ECHardware, MonitorOnlyHardware
from .linux import LinuxBatteryReader, LinuxCpuFreq, LinuxCpuUsage, build_linux_objects
from .model import detect_model, is_thinkpad, model_name
from .platform import IS_LINUX, IS_WIN, is_admin, relaunch_as_admin
from .rpc import RootHelper, helper_main
from .system import acquire_single_instance, autostart_enabled, heartbeat_path, listen_show_requests, set_autostart, start_watchdog, watchdog_main
from .tray import TrayIcon
from .tray_linux import LinuxTray
from .update import set_remote_updater, wait_for_pid
from .version import APP_NAME, VERSION
from .winsys import CpuFreq, CpuUsage, DemoBattery, PowerSettings, WinBatteryReader


def setup_linux(thinkpad, force_ec, model):
    """Linux：以 root 執行就直接存取硬體，否則透過 pkexec 啟動 root 小幫手；都不行時只監控。
    回傳 (hw, psettings, cpu_power, cpu_power_err, helper, warn)。"""
    import shutil
    warn = helper = objs = err = None
    if is_admin():
        objs, err = build_linux_objects(thinkpad, force_ec, model)
    elif "--no-root" not in sys.argv and (os.environ.get("FANCONTROL_HELPER_CMD")
                                          or shutil.which("pkexec")):
        try:
            helper = RootHelper(["--force-ec"] if force_ec else [])
            objs = helper.objects()
            err = helper.hello.get("cpu_power_err")
            if "hw" not in objs:
                raise OSError("小幫手沒有建立硬體物件")
            set_remote_updater(objs.get("updater"))
            hv = helper.hello.get("version")
            if hv != VERSION:      # 例如只更新了圖形介面、沒重新執行 install.sh
                warn = (f"root 小幫手的版本（{('v' + hv) if hv else 'v1.13.0 以前'}）"
                        f"和程式（v{VERSION}）不同，部分功能可能不正常。\n\n"
                        "請在新版的資料夾中重新執行：sudo ./install.sh，然後重新開啟 FanControl。")
        except OSError as e:
            if helper:
                helper.close()
            helper = objs = None
            warn = f"未取得 root 權限，風扇控制已停用，只提供監控。\n（{e}）"
    if objs is None:
        objs, err = build_linux_objects(thinkpad, force_ec, model)
    hw = objs["hw"]
    if not hw.can_control and not warn and getattr(hw, "reason", ""):
        warn = hw.reason
        if not thinkpad and not force_ec:
            warn += ("\n\n風扇控制只支援 Lenovo ThinkPad 系列。如果確定你的機型相容，"
                     "可以用 --force-ec 參數啟動（風險自負）。")
    return hw, objs.get("psettings"), objs.get("cpu_power"), err, helper, warn


_instance_lock = None


def acquire_linux_instance():
    """Linux 單一執行個體：檔案鎖。"""
    import fcntl
    import tempfile
    global _instance_lock
    d = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    _instance_lock = open(os.path.join(d, "fancontrol.lock"), "w")
    try:
        fcntl.flock(_instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def main():
    if "--helper" in sys.argv:
        helper_main()
        return
    if "--watchdog" in sys.argv:
        try:
            watchdog_main(int(sys.argv[sys.argv.index("--watchdog") + 1]))
        except (IndexError, ValueError):
            pass
        return

    if "--wait-pid" in sys.argv:          # 自動更新後重新啟動：等舊版完全結束
        try:
            wait_for_pid(int(sys.argv[sys.argv.index("--wait-pid") + 1]))
        except (IndexError, ValueError):
            pass
    if getattr(sys, "frozen", False):     # 清除上次自動更新留下的舊 exe
        import glob
        for old in glob.glob(sys.executable + "*.old"):
            try:
                os.remove(old)
            except OSError:
                pass

    demo = "--demo" in sys.argv or not (IS_WIN or IS_LINUX)
    warn = None

    if IS_WIN:
        try:   # 高 DPI 清晰顯示
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass

    if IS_WIN and not demo and not is_admin() and "--no-elevate" not in sys.argv:
        if relaunch_as_admin():
            return
        warn = "未取得系統管理員權限，風扇控制已停用，只能監控。"

    if IS_WIN and not demo and not acquire_single_instance():
        return      # 已在執行：已通知原本的視窗顯示出來
    if IS_LINUX and not demo and not acquire_linux_instance():
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(APP_NAME, f"{APP_NAME} 已經在執行中。")
        r.destroy()
        return

    cfg = load_config()
    if demo:
        model = "ThinkPad（展示模式）"
        thinkpad = True
    else:
        info = detect_model()
        model = model_name(info)
        thinkpad = is_thinkpad(info)
    force_ec = cfg["force_ec"] or "--force-ec" in sys.argv

    psettings = freq = cpu_power = None
    cpu_power_err = None
    helper = None
    if demo:
        hw = DemoHardware()
        cpu = DemoCpu(hw)
        battery = DemoBattery()
    elif IS_LINUX:
        hw, psettings, cpu_power, cpu_power_err, helper, lwarn = setup_linux(thinkpad, force_ec, model)
        warn = warn or lwarn
        cpu = LinuxCpuUsage()
        battery = LinuxBatteryReader()
        try:
            freq = LinuxCpuFreq()
        except OSError:
            freq = None
        if helper:
            atexit.register(helper.close)
    else:
        try:
            if not thinkpad and not force_ec:
                raise UnsupportedModel(model)
            if not is_admin():
                raise PortIOError("未以系統管理員身分執行")
            hw = ECHardware(*open_ec())
            hw.battery_pages = thinkpad       # 電池資料頁只在 ThinkPad 上使用
        except UnsupportedModel:
            hw = MonitorOnlyHardware(f"風扇控制停用：{model} 不是 ThinkPad，EC 配置不同")
            warn = warn or (f"偵測到的機型：{model}\n\n"
                            "風扇控制只支援 Lenovo ThinkPad 系列（使用 ThinkPad 標準 EC 介面）。\n"
                            "IdeaPad、Legion、Yoga、ThinkBook 等機種的 EC 配置不同，"
                            "寫入錯誤的暫存器可能造成危險，因此已停用風扇控制，只提供監控。\n\n"
                            "如果確定你的機型相容，可以用 --force-ec 參數啟動（風險自負）。")
        except (PortIOError, ECError, OSError) as e:
            reason = str(e).replace("\n", "；")
            hw = MonitorOnlyHardware(f"風扇控制停用：{reason}")
            warn = warn or ("無法存取 ThinkPad EC，風扇控制已停用，只提供監控。\n\n"
                            f"原因：\n{e}\n\n"
                            "建議安裝 PawnIO（有數位簽章的硬體存取驅動，不會被 Windows Defender 封鎖）："
                            f"{PAWNIO_DOWNLOAD_URL}\n安裝後重新開啟本程式即可。\n\n"
                            "也請確認以系統管理員身分執行。")
        cpu = CpuUsage()
        try:
            battery = WinBatteryReader()
        except OSError:
            battery = None

    # CPU 效能：Windows 電源設定、實際頻率（不需驅動）；功率上限（PawnIO／WinRing0）
    if demo:
        psettings = DemoPowerSettings()
        freq = DemoCpuFreq(hw, psettings)
        cpu_power = demo_cpu_power()
    elif IS_WIN:
        try:
            psettings = PowerSettings()
        except OSError:
            pass
        try:
            freq = CpuFreq()
        except OSError:
            pass
        if is_admin():
            try:
                cpu_power = CpuPower.open()
            except (PortIOError, OSError) as e:
                cpu_power_err = str(e)
        else:
            cpu_power_err = "需要系統管理員權限"
    if cpu_power:
        try:
            lim = cpu_power.limits()
            if cfg["pl_factory"] is None:          # 記住原廠值，供「還原原廠值」使用
                cfg["pl_factory"] = [round(lim["pl1"], 3), round(lim["pl2"], 3)]
                save_config(cfg)
            if cfg["pl_apply_on_start"] and cfg["pl1"] and cfg["pl2"]:
                cpu_power.set_limits(cfg["pl1"], cfg["pl2"])
        except (OSError, ValueError) as e:
            cpu_power_err = f"套用功率上限失敗：{e}"
        try:
            if cfg["turbo_factory"] is None:       # 原廠倍頻（尚未修改過時讀到的值）
                cfg["turbo_factory"] = cpu_power.turbo_ratios()
                save_config(cfg)
            if cfg["turbo_apply_on_start"] and cfg["turbo_ratios"]:
                if cfg["turbo_apply_pending"]:
                    # 上次自動套用後沒撐過 3 分鐘：可能不穩定導致當機，這次不套用
                    cfg["turbo_apply_on_start"] = False
                    cfg["turbo_apply_pending"] = False
                    save_config(cfg)
                    warn = warn or ("上次開機自動套用 Turbo 倍頻後，系統可能在 3 分鐘內當機或重開。\n"
                                    "為了避免開機當機循環，這次沒有套用，並已關閉「啟動時自動套用」。\n"
                                    "請在「CPU 效能」視窗把倍頻調低後再試。")
                elif cpu_power.platform_info()["programmable"]:
                    cfg["turbo_apply_pending"] = True
                    save_config(cfg)
                    cpu_power.set_turbo_ratios(validate_turbo_ratios(cfg["turbo_ratios"],
                                                                     cfg["turbo_factory"]))

                    def mark_stable():
                        time.sleep(180)
                        cfg["turbo_apply_pending"] = False
                        save_config(cfg)
                    threading.Thread(target=mark_stable, daemon=True).start()

                    def clean_exit():           # 正常結束 = 沒有當機，清除標記
                        if cfg["turbo_apply_pending"]:
                            cfg["turbo_apply_pending"] = False
                            save_config(cfg)
                    atexit.register(clean_exit)
        except (OSError, ValueError) as e:
            cpu_power_err = cpu_power_err or f"套用 Turbo 倍頻失敗：{e}"

    controller = FanController(hw, cfg)
    monitor = Monitor(hw, cpu, battery, controller, cfg)
    monitor.psettings, monitor.freq, monitor.cpu_power = psettings, freq, cpu_power
    monitor.cpu_power_err = cpu_power_err
    atexit.register(shutdown, monitor, controller, hw)

    tray_events = queue.Queue()
    tray = None
    if IS_WIN:
        t = TrayIcon(tray_events)
        if t.start_and_wait():
            tray = t
            atexit.register(t.stop)
        if not demo:
            listen_show_requests(tray_events)
    tray_hint = None
    if IS_LINUX:
        t = LinuxTray(tray_events)
        if t.start_and_wait():
            tray = t
            atexit.register(t.stop)
        else:
            tray_hint = t.reason
    if IS_LINUX and not demo and autostart_enabled():
        set_autostart(True)              # 程式搬移位置後，更新自動啟動的路徑

    if IS_WIN and not demo and hw.can_control:
        monitor.heartbeat = heartbeat_path()
        start_watchdog()
        if autostart_enabled():          # 程式搬移位置後，自動更新排程工作的路徑
            threading.Thread(target=set_autostart, args=(True,), daemon=True).start()

    root = tk.Tk()
    start_min = cfg["start_minimized"] or "--minimized" in sys.argv
    App(root, hw, monitor, controller, cfg, warn, tray, tray_events, start_min, model,
        tray_hint=tray_hint)
    monitor.start()
    try:
        root.mainloop()
    finally:
        shutdown(monitor, controller, hw)
        if tray:
            tray.stop()
