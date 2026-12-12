"""Linux 後端：thinkpad_acpi、ec_sys、sysfs（電池、cpufreq）、msr。"""

import os
import subprocess
import threading

from .cpupower import CpuPower
from .ec import ECError, FAN_AUTO, FAN_FULL, FAN_REG, _valid_temp
from .hardware import ECHardware, MonitorOnlyHardware
from .platform import IS_LINUX, SYSROOT, _read, _sp, _write, is_admin
from .winsys import BATTERY_CHARGING, BATTERY_DISCHARGING, BATTERY_POWER_ON_LINE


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
