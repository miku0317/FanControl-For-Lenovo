#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FanControl —— Lenovo ThinkPad 風扇控制與系統監控（Windows 10/11）

支援使用 ThinkPad 標準 EC 介面的機種（T / X / W / P / L / E 等系列）。
啟動時會偵測機型；非 ThinkPad（IdeaPad、Legion、Yoga、ThinkBook…）的 EC 配置不同，
預設只提供監控、停用風扇控制。

功能
  * 風扇控制：BIOS 自動 / 智慧溫控曲線 / 手動等級 0–7 / 全速
  * 監控：CPU 使用率、CPU 溫度、風扇轉速、EC 溫度感測器、
          電池電量、電池健康度、電池溫度、充放電功率（W）、電壓、電流

硬體存取
  * 風扇與溫度：經 ThinkPad 內嵌控制器（EC，I/O port 0x62/0x66）
      - 0x2F  風扇控制暫存器（bit7=EC 自動, bit6=全速/disengaged, bit0-2=等級）
      - 0x84/0x85 風扇轉速（低/高位元組）
      - 0x78–0x7F 溫度感測器（0x78 = CPU）
    需要 inpoutx64.dll（或 WinRing0x64.dll + .sys）並以系統管理員身分執行。
  * 電池：Windows 電池驅動 IOCTL（不需額外驅動）
  * CPU 使用率：GetSystemTimes

只使用 Python 標準函式庫（ctypes + tkinter）。
在非 Windows 系統或加上 --demo 參數時以模擬資料執行（方便測試介面）。
"""

import atexit
import ctypes
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from collections import deque

import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox

APP_NAME = "FanControl"
VERSION = "1.14.0"   # 發佈新版請用 release.py 更新
IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
SYSROOT = os.environ.get("FANCONTROL_SYSROOT", "")   # 測試用：模擬的 /proc、/sys 所在目錄
IS_64 = ctypes.sizeof(ctypes.c_void_p) == 8

u8, u16, u32, i32 = ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int32
c_void_p = ctypes.c_void_p


# ════════════════════════════════════════════════════════════════════
#  路徑 / 權限
# ════════════════════════════════════════════════════════════════════
def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def search_dirs():
    dirs = [app_dir()]
    mei = getattr(sys, "_MEIPASS", None)
    if mei:
        dirs.append(mei)
    return dirs


def _sp(path):
    return SYSROOT + path


def _read(path, default=None):
    try:
        with open(_sp(path), encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def _write(path, text):
    with open(_sp(path), "w") as f:
        f.write(str(text))


def is_admin():
    if not IS_WIN:
        if os.environ.get("FANCONTROL_FAKE_ROOT") == "1" and SYSROOT:   # 只在模擬測試時生效
            return True
        return hasattr(os, "geteuid") and os.geteuid() == 0
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """以 UAC 提權重新啟動自己。成功送出要求則回傳 True。"""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = subprocess.list2cmdline(sys.argv[1:])
    else:
        exe = sys.executable
        # 若以 python.exe 啟動，改用 pythonw.exe 避免多一個主控台視窗
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(w):
            exe = w
        params = subprocess.list2cmdline([os.path.abspath(__file__)] + sys.argv[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


# ════════════════════════════════════════════════════════════════════
#  設定檔
# ════════════════════════════════════════════════════════════════════
# 智慧曲線預設組合：[溫度°C, 等級]；等級 8 = 全速
PRESETS = {
    "quiet":       ("安靜", [[0, 0], [50, 1], [60, 2], [68, 3], [74, 4], [78, 5], [82, 7], [86, 8]]),
    "balanced":    ("平衡", [[0, 1], [50, 2], [58, 3], [65, 4], [70, 5], [75, 7], [80, 8]]),
    "performance": ("效能", [[0, 2], [45, 3], [52, 4], [58, 5], [64, 6], [70, 7], [76, 8]]),
}


def preset_of(curve):
    """目前曲線對應的預設組合；手動修改過則回傳 "custom"。"""
    for key, (_, pts) in PRESETS.items():
        if [list(p) for p in curve] == pts:
            return key
    return "custom"


def preset_label(key):
    return PRESETS[key][0] if key in PRESETS else "自訂"


DEFAULT_CONFIG = {
    "mode": "bios",              # bios | smart | manual
    "manual_level": 3,           # 0–7，8 = 全速
    # 智慧曲線：[溫度°C, 等級]；溫度 >= 該點即使用該等級。等級 8 = 全速
    "curve": [[0, 1], [50, 2], [58, 3], [65, 4], [70, 5], [75, 7], [80, 8]],
    "hysteresis": 4,             # 降速遲滯（°C）
    "critical_temp": 85,         # 超過此溫度強制全速（BIOS 模式除外）
    "poll_interval": 1.0,        # 秒
    "battery_temp_ec_reg": 0x7C, # 電池溫度的 EC 感測器位址（Windows 驅動不提供時使用）
    "minimize_to_tray": True,    # 最小化時縮到系統匣
    "close_to_tray": False,      # 按視窗 X 時縮到系統匣（不結束程式）
    "start_minimized": False,    # 啟動時直接最小化
    "force_ec": False,           # 非 ThinkPad 也強制啟用 EC（風險自負）
    "battery_ec_page": True,     # 從 ThinkPad EC 電池資料頁讀取電池溫度與循環次數
    "smoothing": 5,              # 智慧曲線使用最近 N 秒的平均溫度（0 = 不平滑）
    "check_updates": True,       # 啟動時自動檢查更新（每天最多一次）
    "last_update_check": 0,
    "skip_version": None,        # 使用者選擇略過的版本（例如 "v1.13.0"）
    "auto_install_updates": False,  # 自動檢查到新版時，直接下載安裝並重新啟動
    "fan_fault_check": True,     # 指定等級 ≥1 但轉速持續為 0 時，判定風扇可能故障
    "fan_fault_seconds": 15,
    "turbo_link_presets": False, # 切換安靜／平衡／效能時同時調整 Turbo（安靜 = 關閉）
    "turbo_on_value": 2,         # 開啟 Turbo 時使用的效能提升模式值（記住使用者原本的設定）
    "pl1": None,                 # 使用者設定的功率上限（W），None = 未設定
    "pl2": None,
    "pl_apply_on_start": False,  # 程式啟動時自動套用 PL1/PL2（重開機後 BIOS 會還原）
    "pl_factory": None,          # 第一次讀到的原廠 [PL1, PL2]
    "turbo_ratios": None,        # 使用者設定的 1–4 核 Turbo 倍頻，None = 未設定
    "turbo_factory": None,       # 第一次讀到的原廠 Turbo 倍頻
    "turbo_apply_on_start": False,
    "turbo_apply_pending": False,  # 啟動自動套用後尚未穩定運作 3 分鐘（用來偵測開機當機循環）
}


def config_path():
    if IS_LINUX:    # Linux 安裝在 /opt，一般使用者無法寫入 → 存到 ~/.config/fancontrol/
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "fancontrol")
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        return os.path.join(d, "fancontrol_config.json")
    return os.path.join(app_dir(), "fancontrol_config.json")


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = config_path()
    old = os.path.join(app_dir(), "t430fan_config.json")   # v1.1 以前的檔名
    if not os.path.exists(path) and os.path.exists(old):
        path = old
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k in cfg:
            if k in data:
                cfg[k] = data[k]
    except (OSError, ValueError):
        pass
    # 基本驗證
    if cfg["mode"] not in ("bios", "smart", "manual"):
        cfg["mode"] = "bios"
    cfg["manual_level"] = int(min(8, max(0, int(cfg["manual_level"]))))
    try:
        cfg["curve"] = validate_curve(cfg["curve"])
    except ValueError:
        cfg["curve"] = DEFAULT_CONFIG["curve"]
    cfg["hysteresis"] = int(min(15, max(0, int(cfg["hysteresis"]))))
    cfg["critical_temp"] = int(min(100, max(60, int(cfg["critical_temp"]))))
    cfg["poll_interval"] = float(min(5.0, max(0.5, float(cfg["poll_interval"]))))
    cfg["smoothing"] = int(min(30, max(0, int(cfg["smoothing"]))))
    cfg["fan_fault_seconds"] = int(min(120, max(5, int(cfg["fan_fault_seconds"]))))
    cfg["turbo_on_value"] = int(cfg["turbo_on_value"]) if int(cfg["turbo_on_value"] or 0) > 0 else 2
    for k in ("pl1", "pl2"):
        try:
            cfg[k] = float(cfg[k]) if cfg[k] is not None else None
        except (TypeError, ValueError):
            cfg[k] = None
    for k in ("turbo_ratios", "turbo_factory"):
        v = cfg[k]
        if not (isinstance(v, list) and len(v) == 4 and all(isinstance(x, int) and 8 <= x <= 80 for x in v)):
            cfg[k] = None
    f = cfg["pl_factory"]
    if not (isinstance(f, list) and len(f) == 2 and all(isinstance(x, (int, float)) for x in f)):
        cfg["pl_factory"] = None
    cfg["battery_temp_ec_reg"] = int(cfg["battery_temp_ec_reg"]) & 0xFF
    for k in ("minimize_to_tray", "close_to_tray", "start_minimized", "force_ec", "auto_install_updates",
              "battery_ec_page", "fan_fault_check", "turbo_link_presets",
              "pl_apply_on_start", "turbo_apply_on_start", "turbo_apply_pending"):
        cfg[k] = bool(cfg[k])
    return cfg


def save_config(cfg):
    try:
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


# ---------------- 檢查更新（GitHub Releases） ----------------
GITHUB_REPO = "miku0317/FanControl-For-Lenovo"
UPDATE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
UPDATE_URL_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"   # 只接受官方發佈檔
LINUX_INSTALL_PATH = "/opt/fancontrol/fancontrol.py"


def parse_version(text):
    import re
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(x) for x in nums[:3]) + (0,) * (3 - len(nums[:3]))


def fetch_latest_release(timeout=10):
    """查詢 GitHub 上的最新正式版本。只送出一般的 HTTPS 請求，不含任何個人資料。"""
    import urllib.request
    req = urllib.request.Request(UPDATE_API, headers={
        "User-Agent": f"FanControl/{VERSION}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    body = (data.get("body") or "").replace("\r\n", "\n").replace("\r", "\n")
    return {"tag": data.get("tag_name", ""), "version": parse_version(data.get("tag_name")),
            "url": data.get("html_url") or RELEASES_URL,
            "notes": body.split("## 下載與安裝")[0].replace("## 更新內容", "").strip(),
            "assets": {a["name"]: a["browser_download_url"] for a in data.get("assets", [])
                       if a.get("browser_download_url", "").startswith(UPDATE_URL_PREFIX)},
            "digests": {a["name"]: (a.get("digest") or "").split("sha256:")[-1].lower() or None
                        for a in data.get("assets", [])}}


def is_newer(release):
    return release["version"] > parse_version(VERSION)


def download_verified(url, sha256hex, progress=None):
    """從官方 GitHub 發佈網址下載，並比對 GitHub 提供的 SHA-256；不一致就丟出錯誤。"""
    import hashlib
    import urllib.request
    if not url or not url.startswith(UPDATE_URL_PREFIX):
        raise OSError("下載網址不是官方發佈檔")
    if not sha256hex:
        raise OSError("GitHub 沒有提供這個檔案的檢查碼，請手動更新")
    req = urllib.request.Request(url, headers={"User-Agent": f"FanControl/{VERSION}"})
    chunks, done = [], 0
    with urllib.request.urlopen(req, timeout=60) as r:
        total = int(r.headers.get("Content-Length") or 0)
        while True:
            b = r.read(65536)
            if not b:
                break
            chunks.append(b)
            done += len(b)
            if progress:
                progress(done, total)
    data = b"".join(chunks)
    if hashlib.sha256(data).hexdigest() != sha256hex:
        raise OSError("下載的檔案檢查碼不符，已取消更新")
    return data


def install_py_update(target, rel, progress=None):
    """從 Linux 發佈檔（tar.gz）取出新的 fancontrol.py，安全地取代 target（先寫暫存檔再改名）。"""
    import io
    import tarfile
    name = "FanControl-Linux.tar.gz"
    data = download_verified(rel["assets"].get(name), rel["digests"].get(name), progress)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        member = tar.getmember("FanControl-Linux/fancontrol.py")
        new = tar.extractfile(member).read()
    want = ".".join(map(str, rel["version"]))
    if f'VERSION = "{want}"'.encode() not in new:
        raise OSError("下載的程式版本與發佈版本不符，已取消更新")
    mode = os.stat(target).st_mode & 0o777
    tmp = target + ".new"
    with open(tmp, "wb") as f:
        f.write(new)
    os.chmod(tmp, mode)
    os.replace(tmp, target)
    return rel["tag"]


def install_exe_update(rel, progress=None):
    """Windows：下載新的 FanControl.exe。執行中的 exe 不能覆寫但可以改名，
    所以把舊檔改名為 .old、新檔放回原位（檔名不變，排程工作仍有效），.old 下次啟動時刪除。"""
    exe = sys.executable
    data = download_verified(rel["assets"].get("FanControl.exe"),
                             rel["digests"].get("FanControl.exe"), progress)
    new, old = exe + ".new", exe + ".old"
    with open(new, "wb") as f:
        f.write(data)
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        old = exe + f".{int(time.time())}.old"
    os.replace(exe, old)
    try:
        os.replace(new, exe)
    except OSError:
        os.replace(old, exe)             # 放不回去就還原舊檔
        raise
    return rel["tag"]


class LinuxUpdater:
    """root 小幫手中的更新功能：只會從官方 GitHub 下載「比自己新」的版本，並驗證檢查碼後
    更新 /opt/fancontrol/fancontrol.py。不接受任何外部參數，避免被其他程式利用來安裝任意程式碼。"""

    def install_update(self):
        if not os.path.isfile(LINUX_INSTALL_PATH):
            raise OSError(f"找不到 {LINUX_INSTALL_PATH}")
        rel = fetch_latest_release()
        if not is_newer(rel):
            raise ValueError("已是最新版本")
        return install_py_update(LINUX_INSTALL_PATH, rel)


_remote_updater = None    # Linux：root 小幫手的更新物件（由 setup_linux 設定）


def update_method():
    """這次執行能用哪種方式自動更新："exe"、"py"、"helper"，或 None（只能手動）。"""
    if IS_WIN and getattr(sys, "frozen", False):
        return "exe"
    if getattr(sys, "frozen", False):
        return None
    target = os.path.abspath(__file__)
    if os.access(target, os.W_OK) and not target.startswith("/opt/"):
        return "py"
    if IS_LINUX and _remote_updater is not None and target == LINUX_INSTALL_PATH:
        return "helper"
    return None


def perform_update(rel, progress=None):
    m = update_method()
    if m == "exe":
        return install_exe_update(rel, progress)
    if m == "py":
        return install_py_update(os.path.abspath(__file__), rel, progress)
    if m == "helper":
        return _remote_updater.install_update()
    raise OSError("這個安裝方式無法自動更新，請手動下載")


def restart_self(minimized=False):
    """啟動新版，新版會先等這個程序結束（--wait-pid）再開始運作。"""
    args = ["--wait-pid", str(os.getpid())] + (["--minimized"] if minimized else [])
    cmd = [sys.executable] + ([] if getattr(sys, "frozen", False) else [os.path.abspath(__file__)])
    flags = 0x00000008 | 0x00000200 if IS_WIN else 0     # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen(cmd + args, close_fds=True, creationflags=flags, start_new_session=not IS_WIN,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_for_pid(pid, timeout=30):
    end = time.time() + timeout
    if IS_WIN:
        k = ctypes.WinDLL("kernel32")
        k.OpenProcess.restype = c_void_p
        k.OpenProcess.argtypes = [u32, ctypes.c_int, u32]
        k.WaitForSingleObject.argtypes = [c_void_p, u32]
        h = k.OpenProcess(0x00100000, 0, pid)            # SYNCHRONIZE
        if h:
            k.WaitForSingleObject(h, int(timeout * 1000))
        return
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.2)


def validate_curve(points):
    pts = []
    for p in points:
        t, l = int(p[0]), int(p[1])
        if not (0 <= t <= 110):
            raise ValueError(f"溫度 {t} 超出 0–110")
        if not (0 <= l <= 8):
            raise ValueError(f"等級 {l} 超出 0–8")
        pts.append([t, l])
    if not pts:
        raise ValueError("曲線至少需要一個點")
    pts.sort(key=lambda p: p[0])
    for a, b in zip(pts, pts[1:]):
        if a[0] == b[0]:
            raise ValueError(f"溫度 {a[0]} 重複")
        if b[1] < a[1]:
            raise ValueError("溫度越高，等級不可越低")
    return pts


# ════════════════════════════════════════════════════════════════════
#  機型偵測（SMBIOS，透過登錄檔）
# ════════════════════════════════════════════════════════════════════
def detect_model():
    info = {"maker": "", "product": "", "version": "", "family": ""}
    if IS_LINUX:
        for key, name in (("maker", "sys_vendor"), ("product", "product_name"),
                          ("version", "product_version"), ("family", "product_family")):
            info[key] = _read(f"/sys/class/dmi/id/{name}", "") or ""
        return info
    if not IS_WIN:
        return info
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\BIOS") as k:
            for key, name in (("maker", "SystemManufacturer"), ("product", "SystemProductName"),
                              ("version", "SystemVersion"), ("family", "SystemFamily")):
                try:
                    info[key] = str(winreg.QueryValueEx(k, name)[0]).strip()
                except OSError:
                    pass
    except OSError:
        pass
    return info


def model_name(info):
    """Lenovo 把機型名稱（如 ThinkPad T430）放在 SystemVersion，型號代碼放在 SystemProductName。"""
    maker = info.get("maker", "")
    if "lenovo" in maker.lower():
        for key in ("version", "family"):
            v = info.get(key, "")
            if v and v.lower() not in ("lenovo", "none", "default string"):
                return v
        return f"Lenovo {info.get('product', '')}".strip()
    name = f"{maker} {info.get('product', '')}".strip()
    return name or "未知機型"


def is_thinkpad(info):
    text = " ".join(info.get(k, "") for k in ("version", "family", "product")).lower()
    return "thinkpad" in text


# ════════════════════════════════════════════════════════════════════
#  I/O Port 存取（InpOut / WinRing0）
# ════════════════════════════════════════════════════════════════════
class PortIOError(Exception):
    pass


class UnsupportedModel(Exception):
    pass


_winring0 = None


def load_winring0():
    """載入並初始化 WinRing0（I/O port 與 CPU MSR 共用）。失敗時丟出 PortIOError。"""
    global _winring0
    if _winring0 is not None:
        return _winring0
    if not IS_WIN:
        raise PortIOError("僅支援 Windows")
    name = "WinRing0x64.dll" if IS_64 else "WinRing0.dll"
    path = PortIO._find(name)
    if not path:
        raise PortIOError(f"找不到 {name}")
    dll = ctypes.WinDLL(path)
    dll.InitializeOls.restype = ctypes.c_int
    if not dll.InitializeOls():
        raise PortIOError("WinRing0 初始化失敗（驅動被 Windows Defender／記憶體完整性封鎖，"
                          "或缺少 WinRing0x64.sys）")
    dll.ReadIoPortByte.argtypes = [u16]
    dll.ReadIoPortByte.restype = u8
    dll.WriteIoPortByte.argtypes = [u16, u8]
    dll.WriteIoPortByte.restype = None
    dll.Rdmsr.argtypes = [u32, ctypes.POINTER(u32), ctypes.POINTER(u32)]
    dll.Rdmsr.restype = ctypes.c_int
    dll.Wrmsr.argtypes = [u32, u32, u32]
    dll.Wrmsr.restype = ctypes.c_int
    atexit.register(dll.DeinitializeOls)
    _winring0 = dll
    return dll


class PortIO:
    """透過第三方核心驅動讀寫 x86 I/O port。"""

    def __init__(self):
        self.backend = None
        self._in = self._out = None
        self._close = None
        errors = []
        for loader in (self._load_inpout, self._load_winring0):
            try:
                loader()
                return
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
        raise PortIOError("\n".join(errors))

    @staticmethod
    def _find(name):
        for d in search_dirs():
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
        return None

    def _load_inpout(self):
        name = "inpoutx64.dll" if IS_64 else "inpout32.dll"
        path = self._find(name)
        if not path:
            raise PortIOError(f"找不到 {name}")
        dll = ctypes.WinDLL(path)
        dll.IsInpOutDriverOpen.restype = ctypes.c_int
        if not dll.IsInpOutDriverOpen():
            raise PortIOError(
                "InpOut 驅動無法啟動（需系統管理員權限；或被「記憶體完整性」/"
                "易受攻擊驅動程式封鎖清單阻擋）")
        dll.DlPortReadPortUchar.argtypes = [u16]
        dll.DlPortReadPortUchar.restype = u8
        dll.DlPortWritePortUchar.argtypes = [u16, u8]
        dll.DlPortWritePortUchar.restype = None
        self._in, self._out = dll.DlPortReadPortUchar, dll.DlPortWritePortUchar
        self.backend = "InpOut"

    def _load_winring0(self):
        dll = load_winring0()
        self._in, self._out = dll.ReadIoPortByte, dll.WriteIoPortByte
        self._close = None          # 共用的 WinRing0 在程式結束時才關閉（CPU 效能功能也會用到）
        self.backend = "WinRing0"

    def inb(self, port):
        return self._in(port) & 0xFF

    def outb(self, port, value):
        self._out(port, value & 0xFF)

    def close(self):
        if self._close:
            try:
                self._close()
            except Exception:  # noqa: BLE001
                pass
            self._close = None


# ════════════════════════════════════════════════════════════════════
#  ACPI 內嵌控制器（EC）協定
# ════════════════════════════════════════════════════════════════════
EC_DATA, EC_CMD = 0x62, 0x66
EC_OBF, EC_IBF = 0x01, 0x02
EC_RD, EC_WR = 0x80, 0x81

FAN_REG = 0x2F
BAT_PAGE_REG = 0x81          # ThinkPad EC 電池資料頁選擇（ACPI 中的 HIID）
# 電池資料頁 1（主電池）：0xA4 = 循環次數，0xA8 = 溫度（0.1 K，Smart Battery 格式）
# 已在 ThinkPad T430 上與 Lenovo 軟體顯示的溫度比對確認
BAT_INFO_PAGE, BAT_CYCLES_OFF, BAT_TEMP_OFF = 0x01, 0xA4, 0xA8
FAN_RPM_LO, FAN_RPM_HI = 0x84, 0x85
FAN_AUTO, FAN_FULL = 0x80, 0x40
TEMP_REGS = list(range(0x78, 0x80))
TEMP_NAMES = {0x78: "CPU"}


class ECError(Exception):
    pass


class ECLock:
    """EC 存取鎖：程式內的可重入鎖 + Windows 全域具名互斥鎖「Access_EC」。
    後者是 PawnIO 模組要求的慣例，用來和其他硬體監控工具協調，避免同時操作 EC。"""

    def __init__(self):
        self._r = threading.RLock()
        self._held = []
        self._h = None
        if IS_WIN:
            k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateMutexW.restype = c_void_p
            k.CreateMutexW.argtypes = [c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            k.OpenMutexW.restype = c_void_p
            k.OpenMutexW.argtypes = [u32, ctypes.c_int, ctypes.c_wchar_p]
            k.WaitForSingleObject.argtypes = [c_void_p, u32]
            k.WaitForSingleObject.restype = u32
            k.ReleaseMutex.argtypes = [c_void_p]
            self._h = (k.CreateMutexW(None, 0, "Global\\Access_EC")
                       or k.OpenMutexW(0x00100001, 0, "Global\\Access_EC"))

    def __enter__(self):
        self._r.acquire()
        got = False
        if self._h:
            # 0 = 取得、0x80 = 前一個擁有者異常結束（仍算取得）；逾時就照常進行，不讓風扇控制卡住
            got = self._k.WaitForSingleObject(self._h, 500) in (0, 0x80)
        self._held.append(got)
        return self

    def __exit__(self, *exc):
        if self._held.pop():
            self._k.ReleaseMutex(self._h)
        self._r.release()


class EmbeddedController:
    """ACPI EC 協定。預設用標準埠 0x62/0x66；ThinkPad 的第二組介面為 0x1600/0x1604。"""

    def __init__(self, io, data=EC_DATA, cmd=EC_CMD):
        self.io = io
        self.data, self.cmd = data, cmd
        self.lock = ECLock()            # 可重入：電池資料頁掃描需要連續持有

    def _wait(self, mask, want, timeout=0.05):
        end = time.perf_counter() + timeout
        while True:
            if (self.io.inb(self.cmd) & mask) == want:
                return True
            if time.perf_counter() > end:
                return False

    def _idle(self):
        # 等待 Windows ACPI 驅動完成可能進行中的交易
        if self._wait(EC_IBF | EC_OBF, 0, 0.05):
            return True
        if self.io.inb(self.cmd) & EC_OBF:   # 殘留資料，讀掉
            self.io.inb(self.data)
        return self._wait(EC_IBF, 0, 0.05)

    def read(self, addr):
        with self.lock:
            for _ in range(5):
                if not self._idle():
                    continue
                self.io.outb(self.cmd, EC_RD)
                if not self._wait(EC_IBF, 0):
                    continue
                self.io.outb(self.data, addr)
                if not self._wait(EC_OBF, EC_OBF):
                    continue
                return self.io.inb(self.data)
                # （不會到這裡）
            raise ECError(f"EC 讀取逾時 0x{addr:02X}")

    def write(self, addr, value):
        with self.lock:
            for _ in range(5):
                if not self._idle():
                    continue
                self.io.outb(self.cmd, EC_WR)
                if not self._wait(EC_IBF, 0):
                    continue
                self.io.outb(self.data, addr)
                if not self._wait(EC_IBF, 0):
                    continue
                self.io.outb(self.data, value)
                if not self._wait(EC_IBF, 0):
                    continue
                return
            raise ECError(f"EC 寫入逾時 0x{addr:02X}")


# ---------------- PawnIO（有數位簽章的硬體存取驅動） ----------------
PAWNIO_DEVICE = r"\\?\GLOBALROOT\Device\PawnIO"
IOCTL_PIO_LOAD_BINARY = (41394 << 16) | (0x821 << 2)
IOCTL_PIO_EXECUTE_FN = (41394 << 16) | (0x841 << 2)
PAWNIO_DOWNLOAD_URL = "https://pawnio.eu/"


class PawnIOError(Exception):
    pass


def pawnio_version():
    """已安裝的 PawnIO 版本字串；未安裝回傳 None。"""
    if not IS_WIN:
        return None
    import winreg
    for view in (0, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\PawnIO",
                                0, winreg.KEY_READ | view) as k:
                return str(winreg.QueryValueEx(k, "DisplayVersion")[0])
        except OSError:
            continue
    return None


def _to_i64(v):
    v &= 0xFFFFFFFFFFFFFFFF
    return v - (1 << 64) if v >= 1 << 63 else v


class PawnIOModule:
    """開啟 PawnIO 驅動並載入一個官方簽章模組（每個 handle 一個模組），之後以函式名稱呼叫。"""

    def __init__(self, filename):
        path = next((os.path.join(d, filename) for d in search_dirs()
                     if os.path.isfile(os.path.join(d, filename))), None)
        if not path:
            raise PawnIOError(f"找不到模組 {filename}")
        with open(path, "rb") as f:
            blob = f.read()
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, u32, u32, c_void_p, u32, u32, c_void_p]
        k.CreateFileW.restype = c_void_p
        k.DeviceIoControl.argtypes = [c_void_p, u32, c_void_p, u32, c_void_p, u32,
                                      ctypes.POINTER(u32), c_void_p]
        k.DeviceIoControl.restype = ctypes.c_int
        k.CloseHandle.argtypes = [c_void_p]
        h = k.CreateFileW(PAWNIO_DEVICE, 0xC0000000, 0x3, None, 3, 0x80, None)
        if not h or h == c_void_p(-1).value:
            raise PawnIOError("無法開啟 PawnIO 驅動（未安裝、未啟動或沒有系統管理員權限）")
        self.h = h
        self.lock = threading.Lock()
        buf = ctypes.create_string_buffer(blob, len(blob))
        ret = u32()
        if not k.DeviceIoControl(h, IOCTL_PIO_LOAD_BINARY, ctypes.addressof(buf), len(blob),
                                 None, 0, ctypes.byref(ret), None):
            err = ctypes.get_last_error()
            k.CloseHandle(h)
            self.h = None
            raise PawnIOError(f"載入 {filename} 失敗（錯誤 {err}：{ctypes.FormatError(err).strip()}）")
        self.name = filename

    def execute(self, fn, inputs=(), out_n=0):
        import struct
        data = fn.encode("ascii")[:31].ljust(32, b"\0") + struct.pack(
            f"<{len(inputs)}q", *[_to_i64(v) for v in inputs])
        inbuf = ctypes.create_string_buffer(data, len(data))
        outbuf = ctypes.create_string_buffer(max(8, 8 * out_n))
        ret = u32()
        with self.lock:
            ok = self.k.DeviceIoControl(self.h, IOCTL_PIO_EXECUTE_FN, ctypes.addressof(inbuf),
                                        len(data), ctypes.addressof(outbuf) if out_n else None,
                                        8 * out_n, ctypes.byref(ret), None)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, f"PawnIO {fn} 失敗：{ctypes.FormatError(err).strip()}")
        n = ret.value // 8
        return list(struct.unpack(f"<{n}q", outbuf.raw[:8 * n]))

    def close(self):
        if getattr(self, "h", None):
            self.k.CloseHandle(self.h)
            self.h = None


class PawnIOPorts:
    """以 PawnIO 的埠讀寫模組（LpcThinkpadEC／LpcACPIEC）提供 inb/outb。"""

    def __init__(self, module, label):
        self.m, self.backend = module, label

    def inb(self, port):
        return self.m.execute("ioctl_pio_read", [port], 1)[0] & 0xFF

    def outb(self, port, value):
        self.m.execute("ioctl_pio_write", [port, value & 0xFF], 0)

    def close(self):
        self.m.close()


def open_ec():
    """依序嘗試可用的 EC 存取方式，回傳 (EmbeddedController, 說明文字)：
    1. PawnIO・ThinkPad 專用 EC 介面（0x1600，不與 Windows ACPI 驅動共用埠，最安全）
    2. PawnIO・標準 ACPI EC（0x62/0x66）
    3. InpOut／WinRing0（舊方式）"""
    errors = []
    if IS_WIN and pawnio_version():
        for module, data, cmd, label in (
                ("LpcThinkpadEC.bin", 0x1600, 0x1604, "PawnIO・ThinkPad EC 介面"),
                ("LpcACPIEC.bin", EC_DATA, EC_CMD, "PawnIO・ACPI EC")):
            try:
                io = PawnIOPorts(PawnIOModule(module), label)
                ec = EmbeddedController(io, data, cmd)
                try:
                    ec.read(FAN_REG)                     # 連線測試
                    t = ec.read(0x78)
                    if not 0 < t < 0x80:
                        raise ECError(f"CPU 溫度讀值異常（{t}）")
                except ECError:
                    io.close()
                    raise
                return ec, label
            except (PawnIOError, ECError, OSError) as e:
                errors.append(f"{label}：{e}")
    elif IS_WIN:
        errors.append("未安裝 PawnIO")
    try:
        io = PortIO()
        ec = EmbeddedController(io)
        ec.read(FAN_REG)
        return ec, io.backend
    except (PortIOError, ECError) as e:
        errors.append(str(e))
    raise PortIOError("\n".join(errors))


def fan_reg_matches(want, reg):
    if reg is None:
        return False
    if want == FAN_AUTO:
        return bool(reg & FAN_AUTO) and not reg & FAN_FULL
    if want == FAN_FULL:
        return bool(reg & FAN_FULL)
    return reg == want


def describe_fan_reg(reg):
    if reg is None:
        return "未知"
    if reg & FAN_FULL:
        return "全速"
    if reg & FAN_AUTO:
        return "BIOS 自動"
    return f"等級 {reg & 7}"


def level_text(level):
    return "全速" if level >= 8 else f"等級 {level}"


# ════════════════════════════════════════════════════════════════════
#  硬體後端
# ════════════════════════════════════════════════════════════════════
def _valid_temp(v):
    return v if v is not None and 0 < v < 0x80 else None


class ECHardware:
    can_control = True

    def __init__(self, ec, label):
        self.ec = ec
        self.io = ec.io
        self.backend = label
        self.name = f"EC 已連線（{label}）"
        self.battery_pages = True     # main() 會依機型（是否為 ThinkPad）設定

    def read_temps(self):
        out = []
        for r in TEMP_REGS:
            try:
                out.append(_valid_temp(self.ec.read(r)))
            except ECError:
                out.append(None)
        return out

    def read_reg(self, reg):
        try:
            return _valid_temp(self.ec.read(reg))
        except ECError:
            return None

    def read_fan(self):
        try:
            reg = self.ec.read(FAN_REG)
        except ECError:
            reg = None
        try:
            rpm = self.ec.read(FAN_RPM_HI) << 8 | self.ec.read(FAN_RPM_LO)
            if rpm > 10000:
                rpm = None
        except ECError:
            rpm = None
        return reg, rpm

    def write_fan(self, raw):
        self.ec.write(FAN_REG, raw)

    def read_battery_ec(self):
        """從 EC 電池資料頁 1 讀取主電池的溫度與循環次數；完成後還原原本的頁碼。"""
        if not self.battery_pages:
            return None
        with self.ec.lock:
            orig = self.ec.read(BAT_PAGE_REG)
            try:
                for _ in range(3):
                    self.ec.write(BAT_PAGE_REG, BAT_INFO_PAGE)
                    time.sleep(0.005)
                    t = self.ec.read(BAT_TEMP_OFF) | self.ec.read(BAT_TEMP_OFF + 1) << 8
                    cyc = self.ec.read(BAT_CYCLES_OFF) | self.ec.read(BAT_CYCLES_OFF + 1) << 8
                    if self.ec.read(BAT_PAGE_REG) == BAT_INFO_PAGE:   # 讀取期間頁碼沒被系統換掉
                        break
                else:
                    return None
            finally:
                if orig != BAT_INFO_PAGE:
                    self.ec.write(BAT_PAGE_REG, orig)
        temp = t / 10.0 - 273.15 if 2530 <= t <= 3530 else None      # -20 ~ 80 °C
        return {"temp": temp, "cycles": cyc if 0 < cyc < 5000 else None}

    def scan_battery_pages(self, pages=range(0x10)):
        """實驗性：切換 ThinkPad EC 電池資料頁（0x81 = HIID）並讀取 0xA0–0xAF。
        整個過程持有 EC 鎖；每頁讀完會確認頁碼沒被系統改掉，結束後還原原本的頁碼。"""
        result = {}
        with self.ec.lock:
            orig = self.ec.read(BAT_PAGE_REG)
            try:
                for p in pages:
                    result[p] = None
                    for _ in range(3):
                        self.ec.write(BAT_PAGE_REG, p)
                        time.sleep(0.01)
                        data = [self.ec.read(a) for a in range(0xA0, 0xB0)]
                        if self.ec.read(BAT_PAGE_REG) == p:
                            result[p] = data
                            break
            finally:
                self.ec.write(BAT_PAGE_REG, orig)
        return orig, result

    def read_raw(self, addrs):
        """診斷用：唯讀讀取 EC 位址的原始值。"""
        out = {}
        for a in addrs:
            try:
                out[a] = self.ec.read(a)
            except ECError:
                out[a] = None
        return out

    def close(self):
        try:
            self.ec.write(FAN_REG, FAN_AUTO)
        except Exception:  # noqa: BLE001
            pass
        self.io.close()


class WmiThermal(threading.Thread):
    """沒有 EC 驅動時的 CPU 溫度備援（ACPI Thermal Zone，透過 PowerShell）。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.value = None
        self.stop_event = threading.Event()

    def run(self):
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "(Get-CimInstance -Namespace root/wmi -ClassName "
               "MSAcpi_ThermalZoneTemperature -ErrorAction Stop | "
               "ForEach-Object { $_.CurrentTemperature }) -join ','"]
        while not self.stop_event.is_set():
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                                     creationflags=0x08000000).stdout.strip()
                vals = [int(x) / 10.0 - 273.15 for x in out.split(",") if x.strip().isdigit()]
                vals = [v for v in vals if 0 < v < 130]
                self.value = round(max(vals)) if vals else None
            except Exception:  # noqa: BLE001
                self.value = None
            self.stop_event.wait(5)


class MonitorOnlyHardware:
    can_control = False

    def __init__(self, reason):
        self.name = "僅監控模式（風扇控制停用）"
        self.reason = reason
        self.wmi = WmiThermal() if IS_WIN else None
        if self.wmi:
            self.wmi.start()

    def read_temps(self):
        t = self.wmi.value if self.wmi else None
        return [t] + [None] * 7

    def read_reg(self, reg):
        return None

    def read_fan(self):
        return None, None

    def write_fan(self, raw):
        raise ECError("沒有 EC 存取")

    def close(self):
        if self.wmi:
            self.wmi.stop_event.set()


class DemoHardware:
    """模擬 EC，供非 Windows 測試介面使用。"""
    can_control = True

    def __init__(self):
        self.name = "展示模式（模擬資料）"
        self.reg = FAN_AUTO
        self.temp = 50.0
        self.rpm = 2000.0
        self.t0 = time.time()

    def load(self):
        return 0.5 + 0.5 * math.sin((time.time() - self.t0) / 15)

    def _level(self):
        if self.reg & FAN_FULL:
            return 8
        if self.reg & FAN_AUTO:
            return min(7, max(0, int((self.temp - 40) / 6)))
        return self.reg & 7

    def read_temps(self):
        target = 42 + self.load() * 48 - self._level() * 2.0
        self.temp += (target - self.temp) * 0.2
        t = round(self.temp)
        return [t, t - 7, None, None, 33, None, None, None]

    def read_reg(self, reg):
        return self.read_temps()[reg - 0x78] if 0x78 <= reg <= 0x7F else None

    def read_fan(self):
        lvl = self._level()
        target = 0 if lvl == 0 else 1900 + lvl * 330 + (700 if lvl == 8 else 0)
        self.rpm += (target - self.rpm) * 0.35
        return self.reg, int(self.rpm)

    def write_fan(self, raw):
        self.reg = raw

    def read_battery_ec(self):
        return {"temp": 31.5 + 4 * self.load(), "cycles": 312}

    def scan_battery_pages(self, pages=range(0x10)):
        def words(*ws):
            return [x for w in ws for x in (w & 0xFF, w >> 8)]
        fake = {0: words(3828, 5332, 0xFFFF, 71, 1784, 11847, 120, 0x00C0),
                1: words(0x6000, 0x4321, 0, 0, 0, 0, 0, 0),
                2: words(4752, 10800, 0x0210, 0x3100, 0x40A5, 15781, 0, 0),
                3: words(3101, 0, 37, 0, 0, 0, 0, 0)}
        return 0x00, {p: fake.get(p, [0] * 16) for p in pages}

    def read_raw(self, addrs):
        temps = self.read_temps()
        return {a: (temps[a - 0x78] or 0) if 0x78 <= a <= 0x7F else 0 for a in addrs}

    def close(self):
        self.reg = FAN_AUTO


# ════════════════════════════════════════════════════════════════════
#  CPU 使用率
# ════════════════════════════════════════════════════════════════════
class CpuUsage:
    def __init__(self):
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.prev = self._times()

    def _times(self):
        i, k, u = ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
        if not self.k32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
            raise ctypes.WinError(ctypes.get_last_error())
        return i.value, k.value, u.value

    def read(self):
        cur = self._times()
        di, dk, du = (c - p for c, p in zip(cur, self.prev))
        self.prev = cur
        total = dk + du          # kernel 時間包含 idle
        if total <= 0:
            return None
        return max(0.0, min(100.0, (total - di) * 100.0 / total))


class DemoCpu:
    def __init__(self, hw):
        self.hw = hw

    def read(self):
        return max(0.0, min(100.0, self.hw.load() * 90 + 5 + (time.time() * 7 % 6)))


# ════════════════════════════════════════════════════════════════════
#  電池（Windows Battery IOCTL）
# ════════════════════════════════════════════════════════════════════
class GUID(ctypes.Structure):
    _fields_ = [("Data1", u32), ("Data2", u16), ("Data3", u16), ("Data4", u8 * 8)]

    @classmethod
    def from_str(cls, s):
        g = uuid.UUID(s)
        return cls(g.time_low, g.time_mid, g.time_hi_version, (u8 * 8)(*g.bytes[8:]))


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", u32), ("InterfaceClassGuid", GUID),
                ("Flags", u32), ("Reserved", ctypes.c_size_t)]


class BATTERY_QUERY_INFORMATION(ctypes.Structure):
    _fields_ = [("BatteryTag", u32), ("InformationLevel", ctypes.c_int), ("AtRate", i32)]


class BATTERY_INFORMATION(ctypes.Structure):
    _fields_ = [("Capabilities", u32), ("Technology", u8), ("Reserved", u8 * 3),
                ("Chemistry", u8 * 4), ("DesignedCapacity", u32),
                ("FullChargedCapacity", u32), ("DefaultAlert1", u32),
                ("DefaultAlert2", u32), ("CriticalBias", u32), ("CycleCount", u32)]


class BATTERY_WAIT_STATUS(ctypes.Structure):
    _fields_ = [("BatteryTag", u32), ("Timeout", u32), ("PowerState", u32),
                ("LowCapacity", u32), ("HighCapacity", u32)]


class BATTERY_STATUS(ctypes.Structure):
    _fields_ = [("PowerState", u32), ("Capacity", u32), ("Voltage", u32), ("Rate", i32)]


GUID_DEVICE_BATTERY = "72631e54-78a4-11d0-bcf7-00aa00b7b32a"
IOCTL_BATTERY_QUERY_TAG = 0x294040
IOCTL_BATTERY_QUERY_INFORMATION = 0x294044
IOCTL_BATTERY_QUERY_STATUS = 0x29404C
BI_INFORMATION, BI_TEMPERATURE, BI_DEVICE_NAME, BI_MANUFACTURER = 0, 2, 4, 6
BATTERY_POWER_ON_LINE, BATTERY_DISCHARGING, BATTERY_CHARGING = 1, 2, 4
BATTERY_CAPACITY_RELATIVE = 0x40000000
UNKNOWN_U32 = 0xFFFFFFFF
UNKNOWN_RATE = -0x80000000


class WinBatteryReader:
    def __init__(self):
        self.sa = ctypes.WinDLL("setupapi", use_last_error=True)
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        sa, k = self.sa, self.k32
        sa.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), ctypes.c_wchar_p, c_void_p, u32]
        sa.SetupDiGetClassDevsW.restype = c_void_p
        sa.SetupDiEnumDeviceInterfaces.argtypes = [c_void_p, c_void_p, ctypes.POINTER(GUID), u32,
                                                   ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
        sa.SetupDiEnumDeviceInterfaces.restype = ctypes.c_int
        sa.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), c_void_p, u32,
            ctypes.POINTER(u32), c_void_p]
        sa.SetupDiGetDeviceInterfaceDetailW.restype = ctypes.c_int
        sa.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, u32, u32, c_void_p, u32, u32, c_void_p]
        k.CreateFileW.restype = c_void_p
        k.DeviceIoControl.argtypes = [c_void_p, u32, c_void_p, u32, c_void_p, u32,
                                      ctypes.POINTER(u32), c_void_p]
        k.DeviceIoControl.restype = ctypes.c_int
        k.CloseHandle.argtypes = [c_void_p]
        self.guid = GUID.from_str(GUID_DEVICE_BATTERY)
        self.invalid = c_void_p(-1).value
        self.devs = []
        self.last_enum = 0.0
        self.lock = threading.RLock()

    # ---- 列舉 ----
    def _enumerate(self):
        self.close()
        self.last_enum = time.monotonic()
        hdev = self.sa.SetupDiGetClassDevsW(ctypes.byref(self.guid), None, None, 0x02 | 0x10)
        if not hdev or hdev == self.invalid:
            return
        try:
            for idx in range(8):
                did = SP_DEVICE_INTERFACE_DATA()
                did.cbSize = ctypes.sizeof(did)
                if not self.sa.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(self.guid),
                                                           idx, ctypes.byref(did)):
                    break
                need = u32(0)
                self.sa.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(did), None, 0,
                                                         ctypes.byref(need), None)
                if need.value < 8:
                    continue
                buf = ctypes.create_string_buffer(need.value)
                u32.from_buffer(buf).value = 8 if IS_64 else 6
                if not self.sa.SetupDiGetDeviceInterfaceDetailW(
                        hdev, ctypes.byref(did), ctypes.addressof(buf), need.value, None, None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                h = self.k32.CreateFileW(path, 0xC0000000, 0x3, None, 3, 0x80, None)
                if not h or h == self.invalid:
                    continue
                self.devs.append({"handle": h, "tag": None, "static": None,
                                  "static_t": 0.0, "temp_ok": True})
        finally:
            self.sa.SetupDiDestroyDeviceInfoList(hdev)

    def _ioctl(self, h, code, inobj, outobj):
        ret = u32(0)
        ok = self.k32.DeviceIoControl(
            h, code,
            ctypes.addressof(inobj) if inobj is not None else None,
            ctypes.sizeof(inobj) if inobj is not None else 0,
            ctypes.addressof(outobj), ctypes.sizeof(outobj), ctypes.byref(ret), None)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return ret.value

    def _query(self, d, level, out):
        q = BATTERY_QUERY_INFORMATION(d["tag"], level, 0)
        self._ioctl(d["handle"], IOCTL_BATTERY_QUERY_INFORMATION, q, out)
        return out

    # ---- 讀取 ----
    def read(self):
        with self.lock:
            if not self.devs or time.monotonic() - self.last_enum > 60:
                self._enumerate()
            result = []
            for d in self.devs:
                try:
                    b = self._read_one(d)
                    if b:
                        result.append(b)
                except OSError:
                    d["tag"] = None
            return result

    def probe_temperature(self):
        """診斷用：直接向每顆電池詢問溫度（BatteryTemperature），回傳說明文字。"""
        lines = []
        with self.lock:
            if not self.devs:
                self._enumerate()
            if not self.devs:
                return ["找不到電池裝置"]
            for i, d in enumerate(self.devs, 1):
                try:
                    if d["tag"] is None:
                        wait, tag = u32(0), u32(0)
                        self._ioctl(d["handle"], IOCTL_BATTERY_QUERY_TAG, wait, tag)
                        d["tag"] = tag.value or None
                    if d["tag"] is None:
                        lines.append(f"電池 {i}：沒有裝電池")
                        continue
                    st = d.get("static") or {}
                    who = " ".join(x for x in (st.get("maker"), st.get("name")) if x) or "?"
                    raw = self._query(d, BI_TEMPERATURE, u32()).value
                    lines.append(f"電池 {i}（{who}）：原始值 {raw} → {raw / 10 - 273.15:.1f}°C")
                except OSError as e:
                    lines.append(f"電池 {i}：不支援（錯誤 {getattr(e, 'winerror', '')}：{e.strerror}）")
        return lines

    def _read_one(self, d):
        h = d["handle"]
        if d["tag"] is None:
            wait, tag = u32(0), u32(0)
            self._ioctl(h, IOCTL_BATTERY_QUERY_TAG, wait, tag)
            if tag.value == 0:
                return None
            d["tag"], d["static"] = tag.value, None
        now = time.monotonic()
        if d["static"] is None or now - d["static_t"] > 30:
            bi = self._query(d, BI_INFORMATION, BATTERY_INFORMATION())
            st = {
                "relative": bool(bi.Capabilities & BATTERY_CAPACITY_RELATIVE),
                "chem": bytes(bi.Chemistry).split(b"\0")[0].decode("ascii", "ignore"),
                "designed": bi.DesignedCapacity,
                "full": bi.FullChargedCapacity,
                "cycles": bi.CycleCount,
            }
            for key, level in (("name", BI_DEVICE_NAME), ("maker", BI_MANUFACTURER)):
                try:
                    st[key] = self._query(d, level, (ctypes.c_wchar * 128)()).value.strip()
                except OSError:
                    st[key] = ""
            d["static"], d["static_t"] = st, now
        st = d["static"]

        ws = BATTERY_WAIT_STATUS(d["tag"], 0, 0, 0, 0)
        bs = BATTERY_STATUS()
        self._ioctl(h, IOCTL_BATTERY_QUERY_STATUS, ws, bs)

        temp = None
        if d["temp_ok"]:
            try:
                t = self._query(d, BI_TEMPERATURE, u32()).value
                temp = t / 10.0 - 273.15 if 0 < t < 4000 else None
                if temp is not None and not (-20 < temp < 100):
                    temp = None
            except OSError:
                d["temp_ok"] = False   # 驅動不支援（多數 ACPI 電池）

        b = dict(st)
        b["state"] = bs.PowerState
        b["capacity"] = None if bs.Capacity == UNKNOWN_U32 else bs.Capacity
        b["voltage"] = None if bs.Voltage in (UNKNOWN_U32, 0) else bs.Voltage
        rate = None if bs.Rate == UNKNOWN_RATE or st["relative"] else bs.Rate
        if rate is not None and bs.PowerState & BATTERY_DISCHARGING and rate > 0:
            rate = -rate
        b["rate"] = rate
        b["temp"] = temp
        return b

    def close(self):
        with self.lock:
            for d in self.devs:
                self.k32.CloseHandle(d["handle"])
            self.devs = []


class DemoBattery:
    def probe_temperature(self):
        return ["電池 1（SANYO 45N1001）：不支援（模擬資料）"]

    def __init__(self):
        self.cap = 41000.0
        self.t = time.monotonic()

    def read(self):
        now = time.monotonic()
        rate = -11800 + 1500 * math.sin(now / 9)
        self.cap = max(2000.0, self.cap + rate * (now - self.t) / 3600)
        self.t = now
        return [{"relative": False, "chem": "LION", "designed": 56160, "full": 47380,
                 "cycles": 312, "name": "45N1001", "maker": "SANYO",
                 "state": BATTERY_DISCHARGING, "capacity": int(self.cap),
                 "voltage": 11420, "rate": int(rate), "temp": None}]


# ════════════════════════════════════════════════════════════════════
#  CPU 效能：Turbo／最大處理器狀態（Windows 電源設定）、實際頻率、功率上限（MSR）
# ════════════════════════════════════════════════════════════════════
GUID_SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
GUID_PERFBOOSTMODE = "be337238-0d82-4146-a960-4f3749d470c7"    # 處理器效能提升模式（Turbo）
GUID_PROCTHROTTLEMAX = "bc5038f7-23e0-4960-96da-33abaf2814f0"  # 最大處理器狀態 %


class PowerSettings:
    """讀寫目前電源計畫的處理器設定（AC 與電池兩種狀態同時設定）。不需要額外驅動。"""

    def __init__(self):
        p = self.p = ctypes.WinDLL("powrprof")
        G = ctypes.POINTER(GUID)
        p.PowerGetActiveScheme.argtypes = [c_void_p, ctypes.POINTER(G)]
        p.PowerGetActiveScheme.restype = u32
        for fn in ("PowerReadACValueIndex", "PowerReadDCValueIndex"):
            getattr(p, fn).argtypes = [c_void_p, G, G, G, ctypes.POINTER(u32)]
            getattr(p, fn).restype = u32
        for fn in ("PowerWriteACValueIndex", "PowerWriteDCValueIndex"):
            getattr(p, fn).argtypes = [c_void_p, G, G, G, u32]
            getattr(p, fn).restype = u32
        p.PowerSetActiveScheme.argtypes = [c_void_p, G]
        p.PowerSetActiveScheme.restype = u32
        self.k32 = ctypes.WinDLL("kernel32")
        self.k32.LocalFree.argtypes = [c_void_p]
        self.sub = GUID.from_str(GUID_SUB_PROCESSOR)
        self.boost = GUID.from_str(GUID_PERFBOOSTMODE)
        self.maxstate = GUID.from_str(GUID_PROCTHROTTLEMAX)

    def _scheme(self):
        pp = ctypes.POINTER(GUID)()
        if self.p.PowerGetActiveScheme(None, ctypes.byref(pp)) != 0:
            raise OSError("無法取得目前的電源計畫")
        g = GUID()
        ctypes.memmove(ctypes.byref(g), pp, ctypes.sizeof(GUID))
        self.k32.LocalFree(ctypes.cast(pp, c_void_p))
        return g

    def _read(self, setting):
        sch, v = self._scheme(), u32()
        if self.p.PowerReadACValueIndex(None, ctypes.byref(sch), ctypes.byref(self.sub),
                                        ctypes.byref(setting), ctypes.byref(v)) != 0:
            raise OSError("讀取電源設定失敗")
        return v.value

    def _write(self, setting, value):
        sch = self._scheme()
        for fn in (self.p.PowerWriteACValueIndex, self.p.PowerWriteDCValueIndex):
            if fn(None, ctypes.byref(sch), ctypes.byref(self.sub), ctypes.byref(setting), value) != 0:
                raise OSError("寫入電源設定失敗")
        self.p.PowerSetActiveScheme(None, ctypes.byref(sch))    # 重新套用才會生效

    def boost_mode(self):
        return self._read(self.boost)          # 0 = 停用 Turbo

    def set_boost_mode(self, value):
        self._write(self.boost, int(value))

    def max_state(self):
        return self._read(self.maxstate)

    def set_max_state(self, pct):
        self._write(self.maxstate, int(min(100, max(5, pct))))


class CpuFreq:
    """以 Windows 效能計數器（% Processor Performance × 基本頻率）估算實際 CPU 頻率。"""

    def __init__(self):
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            self.base_mhz = int(winreg.QueryValueEx(k, "~MHz")[0])
            try:
                self.name = " ".join(str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).split())
            except OSError:
                self.name = ""
        pdh = self.pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(c_void_p)]
        pdh.PdhAddEnglishCounterW.argtypes = [c_void_p, ctypes.c_wchar_p, ctypes.c_size_t,
                                              ctypes.POINTER(c_void_p)]
        pdh.PdhCollectQueryData.argtypes = [c_void_p]
        pdh.PdhGetFormattedCounterValue.argtypes = [c_void_p, u32, c_void_p, c_void_p]
        for fn in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData",
                   "PdhGetFormattedCounterValue"):
            getattr(pdh, fn).restype = u32
        self.q, self.c = c_void_p(), c_void_p()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.q)) != 0 or pdh.PdhAddEnglishCounterW(
                self.q, r"\Processor Information(_Total)\% Processor Performance", 0,
                ctypes.byref(self.c)) != 0:
            raise OSError("無法建立 CPU 頻率計數器")
        pdh.PdhCollectQueryData(self.q)

    def read(self):
        class VAL(ctypes.Structure):
            _fields_ = [("CStatus", u32), ("pad", u32), ("doubleValue", ctypes.c_double)]
        if self.pdh.PdhCollectQueryData(self.q) != 0:
            return None
        v = VAL()
        if self.pdh.PdhGetFormattedCounterValue(self.c, 0x200, None, ctypes.byref(v)) != 0:
            return None
        return self.base_mhz * v.doubleValue / 100.0


class CpuPower:
    """Intel RAPL：封裝功耗、功率上限 PL1/PL2、降頻原因。需要 WinRing0（讀寫 CPU MSR）。"""
    MSR_RAPL_POWER_UNIT, MSR_PKG_POWER_LIMIT = 0x606, 0x610
    MSR_PKG_ENERGY_STATUS, MSR_PKG_POWER_INFO = 0x611, 0x614
    IA32_PACKAGE_THERM_STATUS = 0x1B1

    def __init__(self, msr_read, msr_write):
        self.rd, self.wr = msr_read, msr_write
        u = self.rd(self.MSR_RAPL_POWER_UNIT)
        self.pu = 1.0 / (1 << (u & 0xF))               # 功率單位（W）
        self.eu = 1.0 / (1 << ((u >> 8) & 0x1F))       # 能量單位（J）
        self.tu = 1.0 / (1 << ((u >> 16) & 0xF))       # 時間單位（s）
        self._last = (self.rd(self.MSR_PKG_ENERGY_STATUS) & 0xFFFFFFFF, time.monotonic())
        self.tdp = (self.rd(self.MSR_PKG_POWER_INFO) & 0x7FFF) * self.pu or None

    backend = "WinRing0"

    @classmethod
    def open(cls):
        """優先使用 PawnIO 的 IntelMSR 模組（有簽章），否則才用 WinRing0。"""
        errors = []
        if pawnio_version():
            try:
                m = PawnIOModule("IntelMSR.bin")

                def prd(idx):
                    return m.execute("ioctl_read_msr", [idx], 1)[0] & 0xFFFFFFFFFFFFFFFF

                def pwr(idx, val):
                    m.execute("ioctl_write_msr", [idx, val], 0)
                p = cls(prd, pwr)
                p.backend = "PawnIO"
                return p
            except (PawnIOError, OSError) as e:
                errors.append(f"PawnIO：{e}")
        else:
            errors.append("未安裝 PawnIO")
        try:
            dll = load_winring0()
        except PortIOError as e:
            raise PortIOError("；".join(errors + [f"WinRing0：{e}"]))

        def rd(idx):
            lo, hi = u32(), u32()
            if not dll.Rdmsr(idx, ctypes.byref(lo), ctypes.byref(hi)):
                raise OSError(f"讀取 MSR 0x{idx:X} 失敗")
            return hi.value << 32 | lo.value

        def wr(idx, val):
            if not dll.Wrmsr(idx, val & 0xFFFFFFFF, val >> 32):
                raise OSError(f"寫入 MSR 0x{idx:X} 失敗")
        return cls(rd, wr)

    def package_watts(self):
        e, t = self.rd(self.MSR_PKG_ENERGY_STATUS) & 0xFFFFFFFF, time.monotonic()
        le, lt = self._last
        self._last = (e, t)
        dt = t - lt
        return ((e - le) & 0xFFFFFFFF) * self.eu / dt if dt > 0.05 else None

    def limits(self):
        v = self.rd(self.MSR_PKG_POWER_LIMIT)
        y, z = (v >> 17) & 0x1F, (v >> 22) & 0x3
        return {"pl1": (v & 0x7FFF) * self.pu, "pl1_on": bool(v >> 15 & 1),
                "pl2": ((v >> 32) & 0x7FFF) * self.pu, "pl2_on": bool(v >> 47 & 1),
                "tau": (1 << y) * (1 + z / 4.0) * self.tu, "locked": bool(v >> 63 & 1), "raw": v}

    def set_limits(self, pl1, pl2):
        v = self.rd(self.MSR_PKG_POWER_LIMIT)
        if v >> 63 & 1:
            raise OSError("BIOS 已鎖定功率上限暫存器（MSR 0x610 bit 63），無法修改")
        a, b = int(round(pl1 / self.pu)), int(round(pl2 / self.pu))
        if not (0 < a <= 0x7FFF and 0 < b <= 0x7FFF):
            raise ValueError("數值超出範圍")
        new = (v & ~0x7FFF & ~(0x7FFF << 32)) | a | (b << 32) | (1 << 15) | (1 << 47)
        self.wr(self.MSR_PKG_POWER_LIMIT, new)
        got = self.rd(self.MSR_PKG_POWER_LIMIT)
        if (got & 0x7FFF, (got >> 32) & 0x7FFF) != (a, b):
            raise OSError("寫入後讀回的數值不符，CPU 可能不接受這個設定")

    MSR_PLATFORM_INFO, MSR_TURBO_RATIO_LIMIT = 0xCE, 0x1AD

    def platform_info(self):
        """基本倍頻與 BIOS 是否允許調整 Turbo 倍頻（MSR_PLATFORM_INFO bit 28）。"""
        v = self.rd(self.MSR_PLATFORM_INFO)
        return {"base": (v >> 8) & 0xFF, "programmable": bool(v >> 28 & 1)}

    def turbo_ratios(self):
        """1／2／3／4 核心同時運作時的最高 Turbo 倍頻。"""
        v = self.rd(self.MSR_TURBO_RATIO_LIMIT)
        return [(v >> (8 * i)) & 0xFF for i in range(4)]

    def set_turbo_ratios(self, ratios):
        """寫入 1–4 核 Turbo 倍頻（保留其他位元），回傳 CPU 實際接受的值。"""
        v = self.rd(self.MSR_TURBO_RATIO_LIMIT)
        new = (v & ~0xFFFFFFFF) | sum((int(r) & 0xFF) << (8 * i) for i, r in enumerate(ratios))
        self.wr(self.MSR_TURBO_RATIO_LIMIT, new)
        return self.turbo_ratios()

    def throttle_reasons(self):
        """目前是否因溫度、PROCHOT 或功率上限而降頻（封裝溫度狀態 MSR）。"""
        v = self.rd(self.IA32_PACKAGE_THERM_STATUS)
        reasons = []
        if v & 0x1:
            reasons.append("溫度")
        if v & 0x4:
            reasons.append("PROCHOT")
        if v & 0x400:
            reasons.append("功率上限")
        return reasons


TURBO_MAX_BINS = 4      # Ivy Bridge「部分解鎖」CPU 最多可比原廠高 4 個倍頻


def validate_turbo_ratios(ratios, factory):
    """檢查 1–4 核倍頻：不可低於原廠 −10、不可高於原廠 +4、核心越多倍頻不可越高。"""
    if len(ratios) != 4:
        raise ValueError("需要 4 個數值")
    for i, (r, f) in enumerate(zip(ratios, factory)):
        if not (f - 10 <= r <= f + TURBO_MAX_BINS):
            raise ValueError(f"{i + 1} 核倍頻需在 {f - 10}–{f + TURBO_MAX_BINS} 之間（原廠 {f}）")
    for i in range(3):
        if ratios[i + 1] > ratios[i]:
            raise ValueError(f"{i + 2} 核倍頻不能高於 {i + 1} 核（Intel 規定核心越多倍頻相同或越低）")
    return [int(r) for r in ratios]


class DemoPowerSettings:
    def __init__(self):
        self.boost, self.state = 2, 100

    def boost_mode(self):
        return self.boost

    def set_boost_mode(self, v):
        self.boost = int(v)

    def max_state(self):
        return self.state

    def set_max_state(self, pct):
        self.state = int(pct)


class DemoCpuFreq:
    name = "Intel(R) Core(TM) i5-3320M CPU @ 2.60GHz（展示）"
    base_mhz = 2600

    def __init__(self, hw, power):
        self.hw, self.power = hw, power

    def read(self):
        top = 3300 if self.power.boost else 2600
        return 1200 + (top - 1200) * self.hw.load() * self.power.state / 100


def demo_cpu_power():
    """模擬 MSR：TDP 35 W、PL1 35 W、PL2 43.75 W、時間窗 28 秒。"""
    regs = {CpuPower.MSR_RAPL_POWER_UNIT: 0xA0E03,
            CpuPower.MSR_PKG_POWER_INFO: 280,
            CpuPower.MSR_PKG_POWER_LIMIT: (280 | 1 << 15 | (0x0E << 17) | (3 << 22))
            | (350 | 1 << 15) << 32,
            CpuPower.IA32_PACKAGE_THERM_STATUS: 0,
            CpuPower.MSR_PLATFORM_INFO: (26 << 8) | (1 << 28),
            CpuPower.MSR_TURBO_RATIO_LIMIT: 0x22222324}
    factory = [36, 35, 34, 34]
    start = time.monotonic()

    def rd(idx):
        if idx == CpuPower.MSR_PKG_ENERGY_STATUS:
            return int((time.monotonic() - start) * 15 * 16384) & 0xFFFFFFFF   # 約 15 W
        return regs[idx]

    def wr(idx, val):
        if idx == CpuPower.MSR_TURBO_RATIO_LIMIT:      # 模擬 CPU 只接受到原廠 +4
            val = (val & ~0xFFFFFFFF) | sum(min((val >> (8 * i)) & 0xFF, factory[i] + 4) << (8 * i)
                                            for i in range(4))
        regs[idx] = val
    return CpuPower(rd, wr)


# ════════════════════════════════════════════════════════════════════
#  Linux 後端：thinkpad_acpi（風扇／溫度／看門狗）、ec_sys（EC RAM）、sysfs（電池、cpufreq）、msr
# ════════════════════════════════════════════════════════════════════
PROC_FAN = "/proc/acpi/ibm/fan"
PROC_THERMAL = "/proc/acpi/ibm/thermal"
EC_SYS_IO = "/sys/kernel/debug/ec/ec0/io"


def modprobe(name, *params):
    """載入核心模組（需要 root；模擬測試時不執行）。"""
    if SYSROOT or not IS_LINUX:
        return False
    try:
        return subprocess.run(["modprobe", name, *params], capture_output=True,
                              timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def modprobe_remove(name):
    if SYSROOT or not IS_LINUX:
        return False
    try:
        return subprocess.run(["modprobe", "-r", name], capture_output=True,
                              timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def linux_lockdown():
    """核心 lockdown 模式（Secure Boot 時通常是 integrity）；未啟用回傳 "none"，無法判斷回傳 None。"""
    import re
    m = re.search(r"\[(\w+)\]", _read("/sys/kernel/security/lockdown", "") or "")
    return m.group(1) if m else None


EC_SYS_PARAM = "/sys/module/ec_sys/parameters/write_support"


def ec_sys_writable():
    return (_read(EC_SYS_PARAM, "N") or "N")[:1] in "Yy1"


def linux_cpu_temp():
    """非 ThinkPad 時的 CPU 溫度：coretemp／k10temp 的 temp1，否則第一個 thermal_zone。"""
    import glob
    for d in sorted(glob.glob(_sp("/sys/class/hwmon/hwmon*"))):
        try:
            with open(os.path.join(d, "name")) as f:
                if f.read().strip() not in ("coretemp", "k10temp", "zenpower"):
                    continue
            with open(os.path.join(d, "temp1_input")) as f:
                return round(int(f.read()) / 1000)
        except (OSError, ValueError):
            continue
    v = _read("/sys/class/thermal/thermal_zone0/temp")
    return round(int(v) / 1000) if v and v.lstrip("-").isdigit() else None


class LinuxECRam:
    """透過核心 ec_sys 模組讀寫 EC RAM。存取經過核心 EC 驅動，會與 ACPI 同步，不會互搶。"""

    def __init__(self):
        locked = linux_lockdown() not in (None, "none")
        if not os.path.exists(_sp(EC_SYS_IO)):
            modprobe("ec_sys", "write_support=1")
        elif not ec_sys_writable() and not locked:
            # 已載入但沒開寫入（例如安裝前就已載入）：以寫入模式重新載入。
            # ec_sys 只是除錯介面，重新載入沒有副作用；lockdown 時開了寫入反而連讀取都會被禁止，所以不重載
            if modprobe_remove("ec_sys"):
                modprobe("ec_sys", "write_support=1")
        if not os.path.exists(_sp(EC_SYS_IO)):
            raise OSError("找不到 ec_sys（/sys/kernel/debug/ec/ec0/io）")
        self.lock = threading.RLock()
        self.io = self
        self.writable = ec_sys_writable()
        self.read(FAN_REG)                     # 連線測試

    # 注意：每次只向核心讀寫「剛好 1 個位元組」（os.pread／os.pwrite，不經過 Python 緩衝）。
    # ThinkPad EC 的 16 位元電池數值在讀取低位元組時才鎖存高位元組；若用緩衝讀取，核心會從該位址
    # 一路讀到 EC 結尾，等再讀高位元組時鎖存值已經不見，結果高位元組都變成 0（例如溫度讀成 38）。
    _fd = None

    def _fdesc(self):
        if self._fd is None:
            self._fd = os.open(_sp(EC_SYS_IO), os.O_RDWR if self.writable else os.O_RDONLY)
        return self._fd

    def _reset(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None

    def read(self, addr):
        with self.lock:
            try:
                b = os.pread(self._fdesc(), 1, addr)
            except OSError as e:
                self._reset()
                raise ECError(f"ec_sys 讀取失敗：{e}")
        if len(b) != 1:
            raise ECError(f"ec_sys 讀取 0x{addr:02X} 失敗")
        return b[0]

    def write(self, addr, value):
        if not self.writable:
            raise ECError("ec_sys 未開啟寫入（需要 modprobe ec_sys write_support=1）")
        with self.lock:
            try:
                os.pwrite(self._fdesc(), bytes([value & 0xFF]), addr)
            except OSError as e:
                self._reset()
                raise ECError(f"ec_sys 寫入失敗：{e}")

    def close(self):
        with self.lock:
            self._reset()


def linux_ec_problem(detail):
    """把 ec_sys 無法使用的原因轉成簡短說明。"""
    if linux_lockdown() not in (None, "none"):
        return "Secure Boot（lockdown）禁止"
    if not os.path.exists(_sp("/sys/module/ec_sys")) and "找不到" in detail:
        return "核心沒有 ec_sys 模組"
    if detail == "readonly":
        return "ec_sys 未開啟寫入"
    return "ec_sys 無法使用"


class LinuxThinkpadHardware(ECHardware):
    """Linux：風扇與溫度走 thinkpad_acpi（/proc/acpi/ibm/fan、thermal），並啟用它的看門狗；
    電池資料頁與 EC 原始值走 ec_sys。"""
    WATCHDOG_SEC = 30

    def __init__(self, thinkpad=True):
        fan = _read(PROC_FAN)
        if fan is None:
            raise ECError("找不到 /proc/acpi/ibm/fan（thinkpad_acpi 未載入）")
        self.battery_pages = thinkpad
        self.backend = "thinkpad_acpi"
        self._last = None
        root = is_admin()
        controllable = "commands:" in fan            # fan_control=1 時才會列出可用指令
        self.can_control = root and controllable
        if not root:
            self.reason = "風扇控制停用：需要 root 權限（root 小幫手未啟動）"
        elif not controllable:
            self.reason = ("風扇控制停用：thinkpad_acpi 未啟用 fan_control=1。請執行 linux/install.sh，"
                           "或在 /etc/modprobe.d/ 加入「options thinkpad_acpi fan_control=1」後重新開機")
        else:
            self.reason = ""
        self.ec = None
        self.ec_status = ""          # 電池溫度無法讀取時的簡短原因（顯示在卡片上）
        if root:
            try:
                self.ec = LinuxECRam()
            except (OSError, ECError) as e:
                self.ec = None
                self.ec_status = linux_ec_problem(str(e))
            if self.ec and not self.ec.writable:
                self.ec_status = linux_ec_problem("readonly")
        else:
            self.ec_status = "需要 root 權限"
        self.io = self.ec
        label = "thinkpad_acpi" + ("＋ec_sys" if self.ec else "")
        self.name = f"EC 已連線（{label}）" if self.can_control else "僅監控模式（風扇控制停用）"
        if self.can_control:
            self._cmd(f"watchdog {self.WATCHDOG_SEC}")

    def _cmd(self, text):
        try:
            _write(PROC_FAN, text)
        except OSError as e:
            raise ECError(f"thinkpad_acpi 指令「{text}」失敗：{e}")

    def read_temps(self):
        vals = (_read(PROC_THERMAL) or "").split(":", 1)[-1].split()
        out = []
        for v in vals[:8]:
            try:
                n = int(v)
            except ValueError:
                n = -128
            out.append(n if 0 < n < 0x80 else None)        # -128 = 沒有這個感測器
        return out + [None] * (8 - len(out))

    def read_reg(self, reg):
        if self.ec:
            try:
                return _valid_temp(self.ec.read(reg))
            except ECError:
                return None
        return self.read_temps()[reg - 0x78] if 0x78 <= reg <= 0x7F else None

    def read_fan(self):
        d = {}
        for line in (_read(PROC_FAN) or "").splitlines():
            k, _, v = line.partition(":")
            d.setdefault(k.strip(), v.strip())
        spd, lvl = d.get("speed", ""), d.get("level", "")
        rpm = int(spd) if spd.isdigit() else None
        if lvl == "auto":
            reg = FAN_AUTO
        elif lvl in ("full-speed", "disengaged"):
            reg = FAN_FULL
        else:
            reg = int(lvl) if lvl.isdigit() else None
        return reg, rpm

    def write_fan(self, raw):
        if not self.can_control:
            raise ECError(self.reason or "無法控制風扇")
        cmd = ("level auto" if raw & FAN_AUTO else "level full-speed" if raw & FAN_FULL
               else f"level {raw & 7}")
        self._cmd(cmd)
        self._last = cmd

    def keepalive(self):
        """重送目前的風扇指令，重設 thinkpad_acpi 看門狗：本程式停止 30 秒，風扇就自動交回 BIOS。"""
        if self.can_control and self._last and self._last != "level auto":
            self._cmd(self._last)

    def read_raw(self, addrs):
        if self.ec:
            return super().read_raw(addrs)
        temps = self.read_temps()
        return {a: (temps[a - 0x78] if 0x78 <= a <= 0x7F else None) for a in addrs}

    def read_battery_ec(self):
        if not self.ec or not self.ec.writable:
            return None
        return super().read_battery_ec()

    def scan_battery_pages(self, pages=range(0x10)):
        if not self.ec or not self.ec.writable:
            raise OSError("需要 ec_sys 寫入支援（sudo modprobe ec_sys write_support=1）")
        return super().scan_battery_pages(pages)

    def close(self):
        if self.can_control:
            try:
                self._cmd("level auto")
                self._cmd("watchdog 0")
            except ECError:
                pass


class LinuxMonitorOnly(MonitorOnlyHardware):
    def read_temps(self):
        return [linux_cpu_temp()] + [None] * 7


class LinuxCpuUsage:
    def __init__(self):
        self.prev = self._times()

    @staticmethod
    def _times():
        v = [int(x) for x in (_read("/proc/stat") or "cpu 0 0 0 0").splitlines()[0].split()[1:]]
        return v[3] + (v[4] if len(v) > 4 else 0), sum(v)      # (idle + iowait, 總計)

    def read(self):
        idle, total = self._times()
        di, dt = idle - self.prev[0], total - self.prev[1]
        self.prev = (idle, total)
        return None if dt <= 0 else max(0.0, min(100.0, (dt - di) * 100.0 / dt))


class LinuxCpuFreq:
    def __init__(self):
        import glob
        import re
        m = re.search(r"^model name\s*:\s*(.+)$", _read("/proc/cpuinfo", "") or "", re.M)
        self.name = " ".join(m.group(1).split()) if m else ""
        base = _read("/sys/devices/system/cpu/cpu0/cpufreq/base_frequency")
        g = re.search(r"@\s*([\d.]+)\s*GHz", self.name)
        if base and base.isdigit():
            self.base_mhz = int(base) // 1000
        elif g:
            self.base_mhz = int(float(g.group(1)) * 1000)
        else:
            self.base_mhz = int(_read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", "0") or 0) // 1000
        self.paths = sorted(glob.glob(_sp("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")))
        if not self.paths:
            raise OSError("找不到 cpufreq")

    def read(self):
        vals = []
        for p in self.paths:
            try:
                with open(p) as f:
                    vals.append(int(f.read()))
            except (OSError, ValueError):
                pass
        return sum(vals) / len(vals) / 1000.0 if vals else None


class LinuxPowerSettings:
    """Turbo 與最大處理器狀態：intel_pstate（no_turbo、max_perf_pct）或 acpi-cpufreq（boost、scaling_max_freq）。"""
    PSTATE = "/sys/devices/system/cpu/intel_pstate"
    BOOST = "/sys/devices/system/cpu/cpufreq/boost"

    def __init__(self):
        self.pstate = os.path.exists(_sp(self.PSTATE + "/no_turbo"))
        if not self.pstate and not os.path.exists(_sp(self.BOOST)):
            raise OSError("找不到 intel_pstate 或 cpufreq boost 介面")

    def boost_mode(self):
        if self.pstate:
            return 0 if _read(self.PSTATE + "/no_turbo") == "1" else 2
        return 2 if _read(self.BOOST) == "1" else 0

    def set_boost_mode(self, value):
        if self.pstate:
            _write(self.PSTATE + "/no_turbo", "0" if value else "1")
        else:
            _write(self.BOOST, "1" if value else "0")

    def max_state(self):
        if self.pstate:
            return int(_read(self.PSTATE + "/max_perf_pct", "100") or 100)
        cur = int(_read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq", "0") or 0)
        top = int(_read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", "1") or 1)
        return round(cur * 100 / top)

    def set_max_state(self, pct):
        import glob
        pct = int(min(100, max(5, pct)))
        if self.pstate:
            _write(self.PSTATE + "/max_perf_pct", pct)
            return
        for d in glob.glob(_sp("/sys/devices/system/cpu/cpu[0-9]*/cpufreq")):
            with open(os.path.join(d, "cpuinfo_max_freq")) as f:
                top = int(f.read())
            with open(os.path.join(d, "scaling_max_freq"), "w") as f:
                f.write(str(top * pct // 100))


def linux_cpu_power():
    """以 msr 核心模組（/dev/cpu/0/msr）讀寫 CPU MSR，沿用 CpuPower 的功率上限與倍頻邏輯。"""
    path = _sp("/dev/cpu/0/msr")
    if not os.path.exists(path):
        modprobe("msr")
    fd = os.open(path, os.O_RDWR)

    def rd(idx):
        b = os.pread(fd, 8, idx)
        if len(b) != 8:
            raise OSError(f"讀取 MSR 0x{idx:X} 失敗")
        return int.from_bytes(b, "little")

    def wr(idx, val):
        os.pwrite(fd, (val & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little"), idx)
    p = CpuPower(rd, wr)
    p.backend = "Linux msr"
    return p


class LinuxBatteryReader:
    """讀取 /sys/class/power_supply/BAT*，轉成與 Windows 版相同的格式（mWh、mW、mV）。"""

    def read(self):
        import glob
        ac_online = any((_read(p[len(SYSROOT):] if SYSROOT else p) or "0") == "1"
                        for p in glob.glob(_sp("/sys/class/power_supply/A*/online")))
        out = []
        for d in sorted(glob.glob(_sp("/sys/class/power_supply/BAT*"))):
            def r(name, d=d):
                try:
                    with open(os.path.join(d, name)) as f:
                        return f.read().strip()
                except OSError:
                    return None

            def num(name):
                v = r(name)
                return int(v) if v and v.lstrip("-").isdigit() else None
            if r("present") == "0":
                continue
            vmin = num("voltage_min_design") or num("voltage_now")
            if num("energy_full") is not None:
                full, design, now = (num(n) for n in ("energy_full", "energy_full_design", "energy_now"))
                to_mwh = 1000.0
            else:   # 只回報 µAh 的電池：用設計電壓換算成能量
                full, design, now = (num(n) for n in ("charge_full", "charge_full_design", "charge_now"))
                to_mwh = 1e9 / vmin if vmin else None
            mwh = (lambda v: None if v is None or not to_mwh else round(v / to_mwh))
            volt = num("voltage_now")
            power = num("power_now")
            if power is None and num("current_now") is not None and volt:
                power = num("current_now") * volt // 1000000
            status = r("status") or ""
            state = BATTERY_POWER_ON_LINE if ac_online else 0
            if status == "Charging":
                state |= BATTERY_CHARGING | BATTERY_POWER_ON_LINE
            elif status == "Discharging":
                state = BATTERY_DISCHARGING
            rate = None if power is None else power // 1000
            if rate is not None and state & BATTERY_DISCHARGING:
                rate = -abs(rate)
            out.append({"relative": False, "chem": r("technology") or "",
                        "designed": mwh(design) or 0, "full": mwh(full) or 0,
                        "cycles": num("cycle_count") or 0, "name": r("model_name") or "",
                        "maker": r("manufacturer") or "", "state": state, "capacity": mwh(now),
                        "voltage": volt // 1000 if volt else None, "rate": rate, "temp": None})
        return out

    def probe_temperature(self):
        """診斷用：列出 sysfs 回報的電池欄位（Linux 的電池驅動不提供溫度）。"""
        import glob
        lines = []
        for d in sorted(glob.glob(_sp("/sys/class/power_supply/BAT*"))):
            ue = os.path.join(d, "uevent")
            try:
                with open(ue) as f:
                    lines += [f"{os.path.basename(d)}：" + x for x in f.read().split() if "=" in x]
            except OSError:
                pass
        return (lines or ["找不到電池"]) + ["（Linux 的 ACPI 電池驅動不提供溫度，改用 EC 電池資料頁）"]


def build_linux_objects(thinkpad, force_ec, model=""):
    """建立 Linux 的硬體物件。回傳 ({"hw", "psettings", "cpu_power"}, 功率上限錯誤訊息)。"""
    if thinkpad or force_ec:
        try:
            hw = LinuxThinkpadHardware(thinkpad)
        except ECError as e:
            hw = LinuxMonitorOnly(f"風扇控制停用：{e}")
    else:
        hw = LinuxMonitorOnly(f"風扇控制停用：{model} 不是 ThinkPad")
    try:
        ps = LinuxPowerSettings()
    except OSError:
        ps = None
    cp, err = None, None
    if is_admin():
        try:
            cp = linux_cpu_power()
        except OSError as e:
            err = (f"無法存取 CPU MSR：{e}。請確認已載入 msr 模組（sudo modprobe msr）；"
                   "Secure Boot 啟用時核心 lockdown 會禁止存取 MSR")
    else:
        err = "需要 root 權限"
    return {"hw": hw, "psettings": ps, "cpu_power": cp}, err


# ---------------- Linux：root 小幫手（pkexec） ----------------
# 圖形介面以一般使用者執行；需要 root 的硬體操作交給 `fancontrol.py --helper`（由 pkexec 以 root 啟動）。
# 兩邊以標準輸入／輸出傳送一行一個 JSON。小幫手只接受下列白名單方法，無法執行任意指令。
RPC_METHODS = {
    "hw": {"read_temps", "read_fan", "write_fan", "read_reg", "read_raw", "read_battery_ec",
           "scan_battery_pages", "keepalive", "close"},
    "psettings": {"boost_mode", "set_boost_mode", "max_state", "set_max_state"},
    "cpu_power": {"limits", "set_limits", "package_watts", "throttle_reasons", "platform_info",
                  "turbo_ratios", "set_turbo_ratios"},
    "updater": {"install_update"},
}
RPC_ATTRS = ("name", "can_control", "battery_pages", "backend", "reason", "tdp", "pu", "ec_status")
RPC_ERRORS = {"ECError": ECError, "PortIOError": PortIOError, "ValueError": ValueError,
              "OSError": OSError}
HELPER_WRAPPER = "/usr/local/libexec/fancontrol-helper"   # linux/install.sh 安裝（免密碼 polkit 規則）


def _rpc_enc(o):
    if isinstance(o, dict):
        if any(not isinstance(k, str) for k in o):          # JSON 只允許字串鍵，整數鍵另外包裝
            return {"__ik__": [[k, _rpc_enc(v)] for k, v in o.items()]}
        return {k: _rpc_enc(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_rpc_enc(x) for x in o]
    return o


def _rpc_hook(d):
    return {k: v for k, v in d["__ik__"]} if "__ik__" in d else d


def helper_main():
    """root 小幫手主程式：建立硬體物件，依序處理圖形介面送來的請求；連線結束時把風扇交回 BIOS。"""
    def send(obj):
        sys.stdout.write(json.dumps(_rpc_enc(obj), ensure_ascii=False) + "\n")
        sys.stdout.flush()
    if not is_admin():
        send({"err": "root 小幫手需要以 root 執行", "type": "OSError"})
        return
    info = detect_model()
    objs, err = build_linux_objects(is_thinkpad(info), "--force-ec" in sys.argv, model_name(info))
    objs = {k: v for k, v in objs.items() if v is not None}
    if os.path.isfile(LINUX_INSTALL_PATH):
        objs["updater"] = LinuxUpdater()
    hello = {}
    for name, o in objs.items():
        attrs = {a: getattr(o, a) for a in RPC_ATTRS
                 if isinstance(getattr(o, a, ...), (str, int, float, bool, type(None)))}
        hello[name] = {"attrs": attrs, "methods": sorted(m for m in RPC_METHODS[name] if hasattr(o, m))}
    send({"ok": {"objects": hello, "cpu_power_err": err, "version": VERSION}})
    for line in sys.stdin:
        try:
            req = json.loads(line, object_hook=_rpc_hook)
            name, method = req["obj"], req["method"]
            if name not in objs or method not in RPC_METHODS.get(name, ()):
                raise ValueError(f"不允許的操作：{name}.{method}")
            send({"ok": getattr(objs[name], method)(*req.get("args", []))})
        except Exception as e:  # noqa: BLE001  錯誤回報給圖形介面，小幫手繼續運作
            t = type(e).__name__
            send({"err": str(e), "type": t if t in RPC_ERRORS else "OSError"})
    try:                                              # 圖形介面已結束（或當掉）
        objs["hw"].close()
    except Exception:  # noqa: BLE001
        pass


class RootHelper:
    """圖形介面端：啟動 root 小幫手並轉送呼叫（多執行緒共用，以鎖確保一問一答）。"""

    def __init__(self, extra_args=()):
        import shlex
        if os.environ.get("FANCONTROL_HELPER_CMD"):            # 測試用
            cmd = shlex.split(os.environ["FANCONTROL_HELPER_CMD"]) + list(extra_args)
        elif os.path.exists(HELPER_WRAPPER):
            cmd = ["pkexec", HELPER_WRAPPER, *extra_args]
        else:
            cmd = ["pkexec", sys.executable, os.path.abspath(__file__), "--helper", *extra_args]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        self.lock = threading.Lock()
        hello = self._recv()
        if "err" in hello:
            raise OSError(hello["err"])
        self.hello = hello["ok"]

    def _recv(self):
        line = self.p.stdout.readline()
        if not line:
            raise OSError("root 小幫手沒有回應（未取得授權，或已結束）")
        return json.loads(line, object_hook=_rpc_hook)

    def call(self, obj, method, *args):
        with self.lock:
            try:
                self.p.stdin.write(json.dumps({"obj": obj, "method": method,
                                               "args": _rpc_enc(list(args))}) + "\n")
                self.p.stdin.flush()
            except (OSError, ValueError) as e:
                raise OSError(f"root 小幫手已結束：{e}")
            r = self._recv()
        if "err" in r:
            raise RPC_ERRORS.get(r.get("type"), OSError)(r["err"])
        return r["ok"]

    def objects(self):
        return {n: RemoteObject(self, n, d["attrs"], d["methods"])
                for n, d in self.hello["objects"].items()}

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(5)
        except Exception:  # noqa: BLE001
            self.p.kill()


class RemoteObject:
    """在圖形介面中代表小幫手裡的物件：屬性在建立時複製，白名單方法轉送給小幫手執行。"""

    def __init__(self, helper, name, attrs, methods):
        self.__dict__.update(attrs)
        self.__dict__["_helper"], self.__dict__["_name"] = helper, name
        self.__dict__["_methods"] = set(methods)

    def __getattr__(self, item):
        if item.startswith("_") or item not in self.__dict__["_methods"]:
            raise AttributeError(item)
        return lambda *args: self._helper.call(self._name, item, *args)


# ════════════════════════════════════════════════════════════════════
#  電池溫度診斷（全部唯讀）
# ════════════════════════════════════════════════════════════════════
# 掃描 WMI：root/wmi 與 root/cimv2 中和電池有關的類別，以及所有 Lenovo / ThinkPad 命名空間；
# 另外列出 Lenovo 相關的服務與裝置，用來判斷 Lenovo 軟體從哪裡讀取電池溫度。
_WMI_DIAG_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$targets = @(
  @{ ns = 'root/wmi';   match = 'batt|lenovo|thinkpad|ibm' },
  @{ ns = 'root/cimv2'; match = 'batt' }
)
Get-CimInstance -Namespace root -ClassName __NAMESPACE |
  Where-Object { $_.Name -match 'lenovo|thinkpad|ibm' } |
  ForEach-Object { $targets += @{ ns = "root/$($_.Name)"; match = '.' } }
$classes = @()
foreach ($t in $targets) {
  $list = Get-CimClass -Namespace $t.ns | Where-Object {
    $_.CimClassName -notmatch '^(__|CIM_|MSFT_|Win32_Perf)' -and $_.CimClassName -match $t.match }
  foreach ($c in ($list | Select-Object -First 80)) {
    $item = [ordered]@{ ns = $t.ns; class = $c.CimClassName;
                        props = @($c.CimClassProperties.Name); instances = @() }
    $inst = Get-CimInstance -Namespace $t.ns -ClassName $c.CimClassName -OperationTimeoutSec 5
    foreach ($i in ($inst | Select-Object -First 4)) {
      $h = [ordered]@{}
      foreach ($p in $i.CimInstanceProperties) {
        if ($null -ne $p.Value) { $v = "$($p.Value)"; if ($v.Length -lt 160) { $h[$p.Name] = $v } }
      }
      $item.instances += $h
    }
    $classes += $item
  }
}
$services = @(Get-Service | Where-Object {
  $_.Name -match 'lenovo|ibmpm|tppwr|pwmif|imcontroller|tpfan|thinkpad' -or
  $_.DisplayName -match 'lenovo|thinkpad|power manager' } |
  ForEach-Object { "$($_.Name) | $($_.DisplayName) | $($_.Status)" })
$devices = @(Get-PnpDevice -PresentOnly | Where-Object {
  $_.FriendlyName -match 'lenovo|thinkpad|ibm|battery|batter|power' } |
  ForEach-Object { "$($_.Class) | $($_.FriendlyName) | $($_.InstanceId)" })
[ordered]@{ targets = @($targets | ForEach-Object { $_.ns }); classes = $classes;
            services = $services; devices = $devices } | ConvertTo-Json -Depth 6 -Compress
"""


def wmi_battery_diag():
    """執行 WMI 掃描，回傳 (文字行列表, 找到的溫度候選列表)。"""
    if not IS_WIN:
        return ["（Linux 沒有 WMI；電池溫度請用下方的「進階：掃描 EC 電池資料頁」）"
                if IS_LINUX else "（非 Windows，略過 WMI 掃描）"], []
    import base64
    enc = base64.b64encode(_WMI_DIAG_PS.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                            "Bypass", "-EncodedCommand", enc], capture_output=True,
                           timeout=180, creationflags=0x08000000)
        data = json.loads(r.stdout.decode("utf-8", "replace").strip() or "{}")
    except Exception as e:  # noqa: BLE001
        return [f"WMI 掃描失敗：{e}"], []
    lines, hits = [], []
    lines.append("掃描的命名空間：" + ", ".join(_as_list(data.get("targets"))))
    for c in _as_list(data.get("classes")):
        props = _as_list(c.get("props"))
        temp_props = [p for p in props if "temp" in str(p).lower()]
        mark = "★ " if temp_props else "  "
        insts = _as_list(c.get("instances"))
        lines.append(f"{mark}{c.get('ns')}:{c.get('class')}（{len(insts)} 筆）")
        if temp_props:
            lines.append(f"      溫度相關屬性：{', '.join(temp_props)}")
        for n, inst in enumerate(insts, 1):
            if not isinstance(inst, dict) or not inst:
                continue
            kv = ", ".join(f"{k}={v}" for k, v in inst.items() if k not in ("PSComputerName",))
            lines.append(f"      [{n}] {kv[:600]}")
            for p in temp_props:
                if p in inst:
                    hits.append(f"{c.get('ns')}:{c.get('class')}.{p} = {inst[p]}")
    lines.append("")
    lines.append("Lenovo 相關服務：")
    lines += ["  " + x for x in _as_list(data.get("services"))] or ["  （無）"]
    lines.append("相關裝置：")
    lines += ["  " + x for x in _as_list(data.get("devices"))] or ["  （無）"]
    return lines, hits


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def run_battery_diag(hw, battery, cfg):
    """產生電池溫度診斷報告（純讀取，不寫入任何硬體）。"""
    info = detect_model()
    out = [f"{APP_NAME} v{VERSION} 電池溫度診斷",
           f"時間：{time.strftime('%Y-%m-%d %H:%M:%S')}",
           f"機型：{model_name(info)}（{info.get('maker')} / {info.get('product')} / "
           f"{info.get('version')} / {info.get('family')}）",
           (f"Windows：{sys.getwindowsversion().build}" if IS_WIN
            else f"系統：{' '.join(os.uname()[0:3:2])}" if hasattr(os, "uname") else f"系統：{sys.platform}"),
           f"EC 存取：{hw.name}", ""]

    out.append("【1】Linux 電池資訊（/sys/class/power_supply）" if IS_LINUX
               else "【1】Windows 電池驅動（IOCTL BatteryTemperature）")
    if battery and hasattr(battery, "probe_temperature"):
        out += ["  " + x for x in battery.probe_temperature()]
    else:
        out.append("  （無法使用）")
    out.append("")

    out.append("【2】EC 溫度感測器（唯讀；目前電池溫度設定讀 "
               f"0x{cfg['battery_temp_ec_reg']:02X}）")
    if hasattr(hw, "read_raw"):
        raw = hw.read_raw(list(range(0x78, 0x80)) + list(range(0xC0, 0xC8)))
        for base in (0x78, 0xC0):
            vals = [raw.get(a) for a in range(base, base + 8)]
            out.append("  " + "  ".join(
                f"{base + i:02X}:{'??' if v is None else f'{v:3d}'}" for i, v in enumerate(vals)))
        out.append("  （0 或 128 以上通常代表沒有該感測器）")
    else:
        out.append("  （EC 未連線，略過）")
    out.append("")

    if IS_LINUX:
        out += linux_ec_report(hw)
    out.append("【3】WMI 掃描（★ = 有溫度相關屬性）")
    lines, hits = wmi_battery_diag()
    out += ["  " + x for x in lines]
    out.append("")
    out.append("【結果】")
    if hits:
        out.append("  找到可能的電池溫度來源：")
        out += ["   - " + h for h in hits]
    else:
        out.append("  WMI 中沒有找到電池溫度。")
    out.append("")
    out.append("請把這份報告（或 battery_diag.txt）提供給開發者，以便加入你機型的電池溫度讀取方式。")
    return "\n".join(out)


def analyze_battery_pages(orig, pages, ref):
    """把電池資料頁掃描結果整理成文字；標出像溫度的值，以及和 Windows 已知數值相符的欄位。"""
    lines = [f"掃描前頁碼 0x81 = {'??' if orig is None else f'0x{orig:02X}'}（掃描後已還原）",
             f"參考值（{'系統' if IS_LINUX else 'Windows'}）：" + ", ".join(f"{k}={v}" for k, v in ref.items() if v), ""]
    candidates = []
    for p in sorted(pages):
        data = pages[p]
        if data is None:
            lines.append(f"頁 {p:02X}：讀取不穩定（頁碼被系統改掉）")
            continue
        lines.append(f"頁 {p:02X}：" + " ".join(f"{b:02X}" for b in data))
        for i in range(0, 16, 2):
            w = data[i] | data[i + 1] << 8
            off = 0xA0 + i
            if 2880 <= w <= 3330:
                c = w / 10 - 273.15
                lines.append(f"      ★ 0x{off:02X} = {w} → {c:.1f}°C（0.1 K）")
                candidates.append(f"頁 {p:02X} 位址 0x{off:02X}：{c:.1f}°C（0.1 K 字組）")
            for name, val in ref.items():
                if not val:
                    continue
                for mul in (1, 10):
                    if abs(w * mul - val) <= max(3 * mul, val * 0.02):
                        lines.append(f"        0x{off:02X} = {w}{' ×10' if mul == 10 else ''} ≈ {name}")
                        break
        for i, b in enumerate(data):
            if i % 2 == 0 and 15 <= b <= 60 and data[i + 1] == 0:   # 小數值字組，可能是 °C
                candidates.append(f"頁 {p:02X} 位址 0x{0xA0 + i:02X}：{b}°C？（位元組）")
    lines.append("")
    lines.append("可能的電池溫度（請和 Lenovo 軟體顯示的溫度比對）：")
    lines += ["  " + c for c in candidates] or ["  （沒有找到）"]
    return lines


def linux_ec_report(hw):
    """Linux 診斷：ec_sys 與核心 lockdown 狀態，以及對應的解決方法。"""
    ld = linux_lockdown()
    loaded = os.path.exists(_sp("/sys/module/ec_sys"))
    status = getattr(hw, "ec_status", "")
    out = ["【2b】ec_sys 狀態（Linux 讀取電池溫度需要 ec_sys 寫入支援）",
           f"  ec_sys 模組：{'已載入' if loaded else '未載入'}"
           + (f"，write_support = {'Y（可寫入）' if ec_sys_writable() else 'N（唯讀）'}" if loaded else ""),
           f"  核心 lockdown：{ld or '無法判斷'}",
           f"  FanControl：{status or '可以讀寫 EC 電池資料頁'}"]
    if ld not in (None, "none"):
        out += ["  ⚠ 核心 lockdown 已啟用（通常是因為 Secure Boot），會禁止 ec_sys 寫入，",
                "    因此無法讀取電池溫度。要使用這個功能，請在 BIOS 關閉 Secure Boot。"]
    elif loaded and not ec_sys_writable():
        out += ["  ⚠ ec_sys 沒有開啟寫入。執行下列指令後重新開啟 FanControl：",
                "    sudo modprobe -r ec_sys && sudo modprobe ec_sys write_support=1",
                "    （linux/install.sh 已設定開機時自動開啟寫入，重新開機後也會生效）"]
    elif not loaded:
        out += ["  ⚠ ec_sys 未載入：sudo modprobe ec_sys write_support=1"]
    out.append("")
    return out


def save_diag_report(text):
    for d in (app_dir(), os.path.join(os.path.expanduser("~"), "Documents"),
              os.path.expanduser("~")):
        path = os.path.join(d, "battery_diag.txt")
        try:
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write(text)
            return path
        except OSError:
            continue
    return None


# ════════════════════════════════════════════════════════════════════
#  風扇控制邏輯
# ════════════════════════════════════════════════════════════════════
class FanController:
    def __init__(self, hw, cfg):
        self.hw = hw
        self.cfg = cfg
        self.lock = threading.Lock()
        self.smart_level = None
        self.emergency = False
        self.temp_fail = 0
        self.target = None          # 目前程式要求的等級（0–8）或 None = BIOS
        self.status = ""
        self.history = deque()      # (時間, 溫度)，供溫度平滑使用
        self.smoothed = None
        self.fault = False          # 風扇可能故障：交回 BIOS，直到使用者重新選擇模式
        self.zero_since = None

    def smooth(self, temp, window):
        """記錄溫度並回傳最近 window 秒的平均（window = 0 時直接回傳原值）。"""
        now = time.monotonic()
        self.history.append((now, temp))
        while self.history and now - self.history[0][0] > max(window, 0.1):
            self.history.popleft()
        if window <= 0:
            return temp
        return round(sum(t for _, t in self.history) / len(self.history))

    # ---- GUI 呼叫 ----
    def set_mode(self, mode):
        with self.lock:
            self.cfg["mode"] = mode
            self.smart_level = None
            self.fault = False      # 使用者重新選擇模式 = 重新嘗試
            self.zero_since = None

    def set_manual(self, level):
        with self.lock:
            self.cfg["manual_level"] = int(level)

    def set_curve(self, curve):
        with self.lock:
            self.cfg["curve"] = curve
            self.smart_level = None

    def set_option(self, key, value):
        with self.lock:
            self.cfg[key] = value

    # ---- 計算 ----
    @staticmethod
    def curve_level(curve, temp):
        level = curve[0][1]
        for t, l in curve:
            if temp >= t:
                level = l
        return level

    def _smart(self, temp, curve, hyst):
        lvl = self.curve_level(curve, temp)
        cur = self.smart_level
        if cur is not None and lvl < cur:
            # 降速遲滯：溫度需低於門檻 hyst 度才降
            if self.curve_level(curve, temp + hyst) >= cur:
                lvl = cur
        self.smart_level = lvl
        return lvl

    def check_fan_fault(self, rpm):
        """上一輪指定了等級 ≥1，但轉速持續為 0 超過設定秒數 → 判定可能故障。"""
        if (not self.cfg["fan_fault_check"] or self.fault or rpm is None
                or self.target is None or self.target < 1 or rpm > 0):
            self.zero_since = None
            return False
        now = time.monotonic()
        if self.zero_since is None:
            self.zero_since = now
        elif now - self.zero_since >= self.cfg["fan_fault_seconds"]:
            self.fault = True
            self.fault_level = self.target
            return True
        return False

    def step(self, temp, fan_reg, rpm=None):
        """由監控執行緒每輪呼叫一次。"""
        if not self.hw.can_control:
            self.target = None
            return
        self.check_fan_fault(rpm)
        if self.fault:
            self.target = None
            self.emergency = False
            self.status = (f"⚠ 風扇可能故障：指定{level_text(self.fault_level)}，但轉速持續為 0 超過 "
                           f"{self.cfg['fan_fault_seconds']} 秒，已交回 BIOS 控制。"
                           "請檢查風扇；重新選擇任一模式可再試一次。")
            try:
                if not fan_reg_matches(FAN_AUTO, fan_reg):
                    self.hw.write_fan(FAN_AUTO)
            except ECError:
                pass
            return
        with self.lock:
            mode = self.cfg["mode"]
            manual = self.cfg["manual_level"]
            curve = [list(p) for p in self.cfg["curve"]]
            hyst = self.cfg["hysteresis"]
            crit = self.cfg["critical_temp"]
            window = self.cfg["smoothing"]

        if temp is not None:
            self.smoothed = self.smooth(temp, window)
        try:
            if mode == "bios":
                self.emergency = False
                self.target = None
                self.status = "BIOS 自動控制中"
                if not fan_reg_matches(FAN_AUTO, fan_reg):
                    self.hw.write_fan(FAN_AUTO)
                return

            if temp is None:
                self.temp_fail += 1
                if self.temp_fail >= 3:
                    self.target = None
                    self.status = "⚠ 無法讀取 CPU 溫度，已暫時交回 BIOS 控制"
                    if not fan_reg_matches(FAN_AUTO, fan_reg):
                        self.hw.write_fan(FAN_AUTO)
                return
            self.temp_fail = 0

            if temp >= crit:
                self.emergency = True
            elif self.emergency and temp <= crit - 5:
                self.emergency = False

            if self.emergency:
                level = 8
                self.status = (f"⚠ 過熱保護：{temp}°C，強制全速"
                               f"（≥{crit}°C 觸發，≤{crit - 5}°C 解除）")
            elif mode == "smart":
                # 過熱保護用即時溫度；曲線用平均溫度，避免瞬間高溫讓風扇忽快忽慢
                level = self._smart(self.smoothed, curve, hyst)
                avg = f"（{window} 秒平均 {self.smoothed}°C）" if window else ""
                self.status = (f"智慧曲線（{preset_label(preset_of(curve))}）："
                               f"{temp}°C{avg} → {level_text(level)}")
            else:
                level = manual
                self.status = f"手動：{level_text(level)}"

            self.target = level
            raw = FAN_FULL if level >= 8 else level
            if not fan_reg_matches(raw, fan_reg):
                self.hw.write_fan(raw)
        except ECError as e:
            self.status = f"⚠ {e}"

    def restore_bios(self):
        if self.hw.can_control:
            for _ in range(3):
                try:
                    self.hw.write_fan(FAN_AUTO)
                    return
                except Exception:  # noqa: BLE001
                    time.sleep(0.05)


# ════════════════════════════════════════════════════════════════════
#  監控執行緒
# ════════════════════════════════════════════════════════════════════
class Monitor(threading.Thread):
    psettings = freq = cpu_power = cpu_power_err = None   # 由 main() 設定（CPU 效能功能）

    def __init__(self, hw, cpu, battery, controller, cfg):
        super().__init__(daemon=True)
        self.hw, self.cpu, self.battery = hw, cpu, battery
        self.controller, self.cfg = controller, cfg
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.snapshot = {}

    def get(self):
        with self.lock:
            return dict(self.snapshot)

    def run(self):
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001  任何意外都先把風扇交回 BIOS
                self.controller.restore_bios()
                with self.lock:
                    self.snapshot["error"] = f"監控錯誤：{e}"
            interval = self.cfg["poll_interval"]
            self.stop_event.wait(max(0.2, interval - (time.monotonic() - t0)))

    def _cpu_perf(self, snap):
        """CPU 頻率、功耗、降頻原因（每輪），Turbo／最大處理器狀態（每 5 秒）。"""
        freq = getattr(self, "freq", None)
        try:
            snap["cpu_mhz"] = freq.read() if freq else None
        except OSError:
            snap["cpu_mhz"] = None
        power = getattr(self, "cpu_power", None)
        if power:
            try:
                snap["cpu_watts"] = power.package_watts()
                snap["throttle"] = power.throttle_reasons()
            except OSError:
                pass
        ps = getattr(self, "psettings", None)
        now = time.monotonic()
        if ps and now - getattr(self, "_ps_t", -99) >= 5:
            self._ps_t = now
            try:
                self._ps = (ps.boost_mode(), ps.max_state())
            except OSError:
                self._ps = None
        ps_val = getattr(self, "_ps", None)
        snap["turbo"] = None if ps_val is None else ps_val[0] != 0
        snap["max_state"] = None if ps_val is None else ps_val[1]

    def refresh_power_settings(self):
        """GUI 改了設定後，下一輪立刻重新讀取。"""
        self._ps_t = -99

    def _tick(self):
        hb = getattr(self, "heartbeat", None)
        if hb:                      # 讓守護程序知道主程式還在正常運作
            try:
                with open(hb, "w") as f:
                    f.write(str(time.time()))
            except OSError:
                pass
        snap = {}
        try:
            snap["cpu_usage"] = self.cpu.read() if self.cpu else None
        except OSError:
            snap["cpu_usage"] = None
        temps = self.hw.read_temps()
        snap["ec_temps"] = temps
        snap["cpu_temp"] = temps[0]
        reg, rpm = self.hw.read_fan()
        snap["fan_reg"], snap["fan_rpm"] = reg, rpm
        try:
            snap["batteries"] = self.battery.read() if self.battery else []
        except OSError:
            snap["batteries"] = []
        ecreg = self.cfg["battery_temp_ec_reg"]
        snap["bat_ec_temp"] = (temps[ecreg - 0x78] if 0x78 <= ecreg <= 0x7F
                               else self.hw.read_reg(ecreg))
        now = time.monotonic()
        if (self.cfg["battery_ec_page"] and hasattr(self.hw, "read_battery_ec")
                and now - getattr(self, "_bat_ec_t", -99) >= 10):
            self._bat_ec_t = now
            try:
                self._bat_ec = self.hw.read_battery_ec()
            except ECError:
                self._bat_ec = None
        snap["bat_ec"] = getattr(self, "_bat_ec", None) if self.cfg["battery_ec_page"] else None
        self.controller.step(snap["cpu_temp"], reg, rpm)
        snap["fan_fault"] = self.controller.fault
        keepalive = getattr(self.hw, "keepalive", None)      # Linux：重設 thinkpad_acpi 看門狗
        if keepalive and self.hw.can_control:
            try:
                keepalive()
            except (ECError, OSError):
                pass
        self._cpu_perf(snap)
        snap["target"] = self.controller.target
        snap["status"] = self.controller.status
        snap["emergency"] = self.controller.emergency
        snap["time"] = time.time()
        with self.lock:
            self.snapshot = snap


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


class App:
    def __init__(self, root, hw, monitor, controller, cfg, warn=None,
                 tray=None, tray_events=None, start_minimized=False, model="ThinkPad"):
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


# ════════════════════════════════════════════════════════════════════
#  主程式
# ════════════════════════════════════════════════════════════════════
TASK_NAME = "FanControl"


def launch_command(*extra):
    """回傳 (執行檔, 參數字串)，用來重新啟動自己（工作排程器、守護程序、自動啟動）。"""
    if IS_LINUX and os.path.exists("/usr/local/bin/fancontrol"):
        return "/usr/local/bin/fancontrol", subprocess.list2cmdline(list(extra))
    if IS_LINUX:
        return sys.executable, subprocess.list2cmdline([os.path.abspath(__file__), *extra])
    if getattr(sys, "frozen", False):
        return sys.executable, subprocess.list2cmdline(list(extra))
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(w):
        exe = w
    return exe, subprocess.list2cmdline([os.path.abspath(__file__), *extra])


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
            global _remote_updater
            _remote_updater = objs.get("updater")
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
    if IS_LINUX and not demo and autostart_enabled():
        set_autostart(True)              # 程式搬移位置後，更新自動啟動的路徑

    if IS_WIN and not demo and hw.can_control:
        monitor.heartbeat = heartbeat_path()
        start_watchdog()
        if autostart_enabled():          # 程式搬移位置後，自動更新排程工作的路徑
            threading.Thread(target=set_autostart, args=(True,), daemon=True).start()

    root = tk.Tk()
    start_min = cfg["start_minimized"] or "--minimized" in sys.argv
    App(root, hw, monitor, controller, cfg, warn, tray, tray_events, start_min, model)
    monitor.start()
    try:
        root.mainloop()
    finally:
        shutdown(monitor, controller, hw)
        if tray:
            tray.stop()


if __name__ == "__main__":
    main()
