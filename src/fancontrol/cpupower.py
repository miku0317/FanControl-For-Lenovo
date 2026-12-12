"""CPU 功率上限（RAPL PL1／PL2）、Turbo 倍頻與相關模擬資料。"""

import ctypes
import time

from .ec import PawnIOError, PawnIOModule, PortIOError, load_winring0, pawnio_version
from .platform import u32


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
