"""Windows 的 EC 硬體後端、僅監控模式與展示模式（模擬資料）。"""

import math
import subprocess
import threading
import time

from .ec import BAT_CYCLES_OFF, BAT_INFO_PAGE, BAT_PAGE_REG, BAT_TEMP_OFF, ECError, FAN_AUTO, FAN_FULL, FAN_REG, FAN_RPM_HI, FAN_RPM_LO, TEMP_REGS, _valid_temp
from .platform import IS_WIN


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


class DemoCpu:
    def __init__(self, hw):
        self.hw = hw

    def read(self):
        return max(0.0, min(100.0, self.hw.load() * 90 + 5 + (time.time() * 7 % 6)))
