"""Windows 系統資訊：CPU 使用率、電池（IOCTL）、電源計畫（Turbo）、CPU 頻率。"""

import ctypes
import math
import threading
import time

from .platform import GUID, IS_64, c_void_p, i32, u32, u8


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
