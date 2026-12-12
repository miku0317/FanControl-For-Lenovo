"""風扇控制邏輯（智慧曲線、遲滯、平滑、過熱保護、故障偵測）與監控執行緒。"""

import threading
import time
from collections import deque

from .config import preset_label, preset_of
from .ec import ECError, FAN_AUTO, FAN_FULL, fan_reg_matches, level_text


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
