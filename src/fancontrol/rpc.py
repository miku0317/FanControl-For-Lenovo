"""Linux root 小幫手：以 pkexec 執行，透過 JSON 只接受白名單內的硬體操作。"""

import json
import os
import subprocess
import sys
import threading

from .ec import ECError, PortIOError
from .linux import build_linux_objects
from .model import detect_model, is_thinkpad, model_name
from .platform import app_file, is_admin
from .update import LINUX_INSTALL_PATH, LinuxUpdater
from .version import VERSION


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
        sys.stdout.write(json.dumps(_rpc_enc(obj)) + "\n")   # 純 ASCII：不受語系編碼影響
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
            cmd = ["pkexec", sys.executable, app_file(), "--helper", *extra_args]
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
