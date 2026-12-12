"""系統整合：開機自動啟動、單一執行個體、Windows 守護程序。"""

import ctypes
import os
import subprocess
import sys
import threading
import time

from .ec import ECError, FAN_AUTO, FAN_REG, PortIOError, fan_reg_matches, open_ec
from .platform import IS_LINUX, IS_WIN, app_dir, app_file, c_void_p, u32
from .version import APP_NAME


# ════════════════════════════════════════════════════════════════════
#  主程式
# ════════════════════════════════════════════════════════════════════
TASK_NAME = "FanControl"


def launch_command(*extra):
    """回傳 (執行檔, 參數字串)，用來重新啟動自己（工作排程器、守護程序、自動啟動）。"""
    if IS_LINUX and os.path.exists("/usr/local/bin/fancontrol"):
        return "/usr/local/bin/fancontrol", subprocess.list2cmdline(list(extra))
    if IS_LINUX:
        return sys.executable, subprocess.list2cmdline([app_file(), *extra])
    if getattr(sys, "frozen", False):
        return sys.executable, subprocess.list2cmdline(list(extra))
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(w):
        exe = w
    return exe, subprocess.list2cmdline([app_file(), *extra])


def _run_quiet(args):
    r = subprocess.run(args, capture_output=True, creationflags=0x08000000)
    enc = "mbcs" if IS_WIN else "utf-8"
    return r.returncode, (r.stdout + r.stderr).decode(enc, "replace").strip()


# ---------------- 開機自動啟動（工作排程器） ----------------
def xdg_autostart_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "autostart", "fancontrol.desktop")


def autostart_enabled():
    if IS_LINUX:
        return os.path.exists(xdg_autostart_path())
    if not IS_WIN:
        return False
    try:
        return _run_quiet(["schtasks", "/Query", "/TN", TASK_NAME])[0] == 0
    except OSError:
        return False


def set_autostart(enable):
    """建立或刪除登入時以最高權限啟動的排程工作（Linux：XDG 自動啟動）。回傳 (成功, 訊息)。"""
    if IS_LINUX:
        path = xdg_autostart_path()
        try:
            if not enable:
                if os.path.exists(path):
                    os.remove(path)
                return True, ""
            exe, args = launch_command("--minimized")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("[Desktop Entry]\nType=Application\nName=FanControl\n"
                        "Comment=ThinkPad 風扇控制與監控\n"
                        f"Exec={subprocess.list2cmdline([exe])} {args}\n"
                        "X-GNOME-Autostart-enabled=true\nTerminal=false\n")
            return True, ""
        except OSError as e:
            return False, str(e)
    if not IS_WIN:
        return False, "只支援 Windows"
    if not enable:
        rc, out = _run_quiet(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
        return rc == 0, out
    from xml.sax.saxutils import escape
    exe, args = launch_command("--minimized")
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(APP_NAME)}：登入時以系統管理員權限啟動並縮到系統匣</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId><Delay>PT10S</Delay></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments><WorkingDirectory>{escape(app_dir())}</WorkingDirectory></Exec>
  </Actions>
</Task>
"""
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "fancontrol_task.xml")
    try:
        with open(path, "w", encoding="utf-16") as f:
            f.write(xml)
        rc, out = _run_quiet(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", path, "/F"])
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return rc == 0, out


# ---------------- 單一執行個體 ----------------
_MUTEX_NAME = "Local\\FanControl.SingleInstance"
_SHOW_EVENT_NAME = "Local\\FanControl.ShowWindow"


def acquire_single_instance():
    """已有另一個執行個體時，通知它顯示視窗並回傳 False。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = c_void_p
    k32.CreateMutexW.argtypes = [c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k32.OpenEventW.restype = c_void_p
    k32.OpenEventW.argtypes = [u32, ctypes.c_int, ctypes.c_wchar_p]
    k32.SetEvent.argtypes = [c_void_p]
    k32.CloseHandle.argtypes = [c_void_p]
    global _mutex_handle
    _mutex_handle = k32.CreateMutexW(None, 0, _MUTEX_NAME)
    if ctypes.get_last_error() != 183:          # ERROR_ALREADY_EXISTS
        return True
    ev = k32.OpenEventW(0x0002, 0, _SHOW_EVENT_NAME)   # EVENT_MODIFY_STATE
    if ev:
        k32.SetEvent(ev)
        k32.CloseHandle(ev)
    return False


def listen_show_requests(events):
    """背景等待「顯示視窗」事件（使用者再次開啟程式時觸發）。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateEventW.restype = c_void_p
    k32.CreateEventW.argtypes = [c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
    k32.WaitForSingleObject.argtypes = [c_void_p, u32]
    k32.WaitForSingleObject.restype = u32
    ev = k32.CreateEventW(None, 0, 0, _SHOW_EVENT_NAME)   # 自動重設
    if not ev:
        return

    def loop():
        while True:
            if k32.WaitForSingleObject(ev, 0xFFFFFFFF) == 0:
                events.put(("show",))
    threading.Thread(target=loop, daemon=True).start()


# ---------------- 守護程序（主程式消失或無回應時交回 BIOS） ----------------
WATCHDOG_STALE_SEC = 20


def heartbeat_path(pid=None):
    import tempfile
    return os.path.join(tempfile.gettempdir(), f"fancontrol_heartbeat_{pid or os.getpid()}")


def start_watchdog():
    exe, args = launch_command("--watchdog", str(os.getpid()))
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")   # 讓子程序自行解壓，不共用主程式的暫存目錄
    try:
        return subprocess.Popen(f'"{exe}" {args}', env=env, close_fds=True,
                                creationflags=0x08000000 | 0x00000200)
    except OSError:
        return None


def watchdog_main(ppid):
    """獨立程序：等待主程式結束（或心跳停止超過 20 秒），就把風扇交回 BIOS 自動。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = c_void_p
    k32.OpenProcess.argtypes = [u32, ctypes.c_int, u32]
    k32.WaitForSingleObject.argtypes = [c_void_p, u32]
    k32.WaitForSingleObject.restype = u32
    proc = k32.OpenProcess(0x00100000, 0, ppid)          # SYNCHRONIZE
    if not proc:
        return
    try:
        ec, _ = open_ec()
    except PortIOError:
        return
    io = ec.io
    hb = heartbeat_path(ppid)

    def restore():
        for _ in range(3):
            try:
                if fan_reg_matches(FAN_AUTO, ec.read(FAN_REG)):
                    return
                ec.write(FAN_REG, FAN_AUTO)
            except ECError:
                time.sleep(0.1)

    stale = False
    while True:
        if k32.WaitForSingleObject(proc, 2000) == 0:      # 主程式已結束
            restore()
            break
        try:
            age = time.time() - os.path.getmtime(hb)
        except OSError:
            age = 0
        if age > WATCHDOG_STALE_SEC and not stale:
            restore()                                     # 主程式卡住：先交回 BIOS
            stale = True
        elif age <= WATCHDOG_STALE_SEC:
            stale = False
    try:
        os.remove(hb)
    except OSError:
        pass
    io.close()
