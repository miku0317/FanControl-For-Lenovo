"""測試用：模擬 ThinkPad T430 的 Linux 系統檔案、thinkpad_acpi 風扇介面與 EC。

匯入本模組不會有副作用；需要時呼叫 build_sysroot() 與 patch_fan_writes()。
root 小幫手的子程序測試會在啟動時呼叫 patch_fan_writes()。
"""
import os

FAN_TEXT = ("status:\t\tenabled\nspeed:\t\t2650\nlevel:\t\tauto\n"
            "commands:\tlevel <level> (<level> is 0-7, auto, disengaged, full-speed)\n"
            "commands:\tenable, disable\n"
            "commands:\twatchdog <timeout> (<timeout> is 0 (off), 1-120 (seconds))\n")
# 實際在 T430 上讀到的電池資料頁 1（0xA4 = 循環 8 次，0xA8 = 0x0C26 = 37.85°C）
PAGE1 = bytes.fromhex("0480180008006C07260CFFFF3A0C0000")


def build_sysroot(root, fan_control=True, ec_writable=True, lockdown="[none] integrity confidentiality"):
    def w(path, text, mode="w"):
        p = root + path
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, mode) as f:
            f.write(text)
    fan = FAN_TEXT if fan_control else "\n".join(FAN_TEXT.splitlines()[:3]) + "\n"
    w("/proc/acpi/ibm/fan", fan)
    w("/proc/acpi/ibm/thermal", "temperatures:\t58 0 0 0 -128 0 0 0\n")
    w("/proc/stat", "cpu  1000 0 500 8000 100 0 0 0 0 0\n")
    w("/proc/cpuinfo", "processor\t: 0\nmodel name\t: Intel(R) Core(TM) i7-3720QM CPU @ 2.60GHz\n")
    for i in range(8):
        d = f"/sys/devices/system/cpu/cpu{i}/cpufreq/"
        w(d + "scaling_cur_freq", "3270000\n")
        w(d + "cpuinfo_max_freq", "3600000\n")
        w(d + "scaling_max_freq", "3600000\n")
    w("/sys/devices/system/cpu/intel_pstate/no_turbo", "0\n")
    w("/sys/devices/system/cpu/intel_pstate/max_perf_pct", "100\n")
    for k, v in {"sys_vendor": "LENOVO", "product_name": "2349T47",
                 "product_version": "ThinkPad T430", "product_family": "ThinkPad T430"}.items():
        w(f"/sys/class/dmi/id/{k}", v + "\n")
    b = "/sys/class/power_supply/BAT0/"
    for k, v in {"present": "1", "status": "Discharging", "energy_now": "40130000",
                 "energy_full": "53320000", "energy_full_design": "47520000", "power_now": "11800000",
                 "voltage_now": "11974000", "voltage_min_design": "10800000", "cycle_count": "0",
                 "manufacturer": "SANYO", "model_name": "45N1001", "technology": "Li-ion"}.items():
        w(b + k, v + "\n")
    w(b + "uevent", "POWER_SUPPLY_NAME=BAT0\nPOWER_SUPPLY_STATUS=Discharging\n")
    w("/sys/class/power_supply/AC/online", "0\n")
    w("/sys/module/ec_sys/parameters/write_support", ("Y" if ec_writable else "N") + "\n")
    w("/sys/kernel/security/lockdown", lockdown + "\n")
    ec = bytearray(256)
    ec[0x2F], ec[0x78], ec[0x81] = 0x80, 58, 0
    w("/sys/kernel/debug/ec/ec0/io", bytes(ec), "wb")
    return root


def patch_fan_writes(module):
    """讓寫入模擬的 /proc/acpi/ibm/fan 像 thinkpad_acpi 一樣更新 level 與 speed。回傳指令紀錄。"""
    orig = module._write
    log = []

    def fake_write(path, text):
        if path != module.PROC_FAN:
            return orig(path, text)
        log.append(text)
        p = module._sp(path)
        with open(p) as f:
            lines = f.read().splitlines()
        if text.startswith("level "):
            lvl = text.split()[1]
            spd = {"auto": 2650, "full-speed": 4500, "disengaged": 4500}.get(
                lvl, 1800 + int(lvl) * 330 if lvl.isdigit() and lvl != "0" else 0)
            lines = [("level:\t\t" + lvl) if x.startswith("level:") else
                     ("speed:\t\t" + str(spd)) if x.startswith("speed:") else x for x in lines]
        with open(p, "w") as f:
            f.write("\n".join(lines) + "\n")
    module._write = fake_write
    return log


class FakeECPorts:
    """依 ACPI EC 協定回應 inb/outb 的假 EC（資料埠 data、命令埠 cmd）。"""

    def __init__(self, data=0x62, cmd=0x66, mem=None):
        self.data, self.cmd = data, cmd
        self.mem = bytearray(256) if mem is None else mem
        self.state = self.addr = self.out = None
        self.backend = "fake"

    def inb(self, port):
        if port == self.cmd:
            return 1 if self.out is not None else 0          # OBF；IBF 永遠清空
        if port == self.data:
            v, self.out = self.out, None
            return v or 0
        raise OSError(5, "access denied")

    def outb(self, port, value):
        if port == self.cmd:
            self.state, self.addr = {0x80: "rd", 0x81: "wr"}[value], None
        elif port == self.data:
            if self.addr is None:
                self.addr = value
                if self.state == "rd":
                    self.out = self.mem[value]
            else:
                self.mem[self.addr] = value
        else:
            raise OSError(5, "access denied")

    def close(self):
        pass


class LatchingEC:
    """模擬 ThinkPad EC 電池資料頁的 16 位元鎖存：讀低位元組時才鎖存高位元組，
    高位元組必須緊接在低位元組之後讀取，否則讀到 0。"""

    def __init__(self, page1=PAGE1):
        self.mem = bytearray(256)
        self.mem[0x2F], self.mem[0x78] = 0x80, 53
        self.page1, self.last, self.latch = page1, None, 0

    def byte(self, addr):
        if 0xA0 <= addr <= 0xAF and self.mem[0x81] == 1:
            i = addr - 0xA0
            if i % 2 == 0:
                self.latch, v = self.page1[i + 1], self.page1[i]
            else:
                v = self.latch if self.last == addr - 1 else 0
        else:
            v = self.mem[addr]
        self.last = addr
        return v

    def pread(self, fd, n, off):
        return bytes(self.byte(a) for a in range(off, min(256, off + n)))

    def pwrite(self, fd, data, off):
        for i, b in enumerate(data):
            self.mem[off + i] = b
            self.last = off + i
        return len(data)
