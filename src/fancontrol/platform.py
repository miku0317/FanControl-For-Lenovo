"""平台判斷、程式路徑、系統檔案讀寫輔助、系統管理員權限，以及共用的 ctypes 結構。"""

import ctypes
import os
import subprocess
import sys
import uuid


IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
SYSROOT = os.environ.get("FANCONTROL_SYSROOT", "")   # 測試用：模擬的 /proc、/sys 所在目錄
IS_64 = ctypes.sizeof(ctypes.c_void_p) == 8
IS_SINGLE_FILE = False      # tools/build_single.py 合併成單一 fancontrol.py 時會改成 True（只有發佈版會自動更新）

u8, u16, u32, i32 = ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int32
c_void_p = ctypes.c_void_p


# ════════════════════════════════════════════════════════════════════
#  路徑 / 權限
# ════════════════════════════════════════════════════════════════════
def app_file():
    """實際執行的程式：exe、合併後的 fancontrol.py，或開發時的啟動程式。
    自動更新、重新啟動、root 小幫手與尋找 DLL 都以它為準（不能用各模組自己的 __file__）。"""
    if getattr(sys, "frozen", False):
        return sys.executable
    entry = sys.modules.get("__main__")
    path = getattr(entry, "__file__", None) or (sys.argv[0] if sys.argv and sys.argv[0] else "")
    return os.path.abspath(path) if path else os.path.abspath(__file__)


def app_dir():
    return os.path.dirname(app_file())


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
        params = subprocess.list2cmdline([app_file()] + sys.argv[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


# ════════════════════════════════════════════════════════════════════
#  電池（Windows Battery IOCTL）
# ════════════════════════════════════════════════════════════════════
class GUID(ctypes.Structure):
    _fields_ = [("Data1", u32), ("Data2", u16), ("Data3", u16), ("Data4", u8 * 8)]

    @classmethod
    def from_str(cls, s):
        g = uuid.UUID(s)
        return cls(g.time_low, g.time_mid, g.time_hi_version, (u8 * 8)(*g.bytes[8:]))
