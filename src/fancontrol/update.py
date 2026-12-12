"""檢查更新與自動更新（GitHub Releases，下載後驗證 SHA-256）。"""

import ctypes
import json
import os
import subprocess
import sys
import time

from .platform import IS_LINUX, IS_SINGLE_FILE, IS_WIN, app_file, c_void_p, u32
from .version import VERSION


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


_remote_updater = None    # Linux：root 小幫手的更新物件（由 set_remote_updater 設定）


def set_remote_updater(obj):
    global _remote_updater
    _remote_updater = obj


def update_method():
    """這次執行能用哪種方式自動更新："exe"、"py"、"helper"，或 None（只能手動）。"""
    if IS_WIN and getattr(sys, "frozen", False):
        return "exe"
    if getattr(sys, "frozen", False):
        return None
    if not IS_SINGLE_FILE:          # 開發模式（src/fancontrol 套件）不自動更新
        return None
    target = app_file()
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
        return install_py_update(app_file(), rel, progress)
    if m == "helper":
        return _remote_updater.install_update()
    raise OSError("這個安裝方式無法自動更新，請手動下載")


def restart_self(minimized=False):
    """啟動新版，新版會先等這個程序結束（--wait-pid）再開始運作。"""
    args = ["--wait-pid", str(os.getpid())] + (["--minimized"] if minimized else [])
    cmd = [sys.executable] + ([] if getattr(sys, "frozen", False) else [app_file()])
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
