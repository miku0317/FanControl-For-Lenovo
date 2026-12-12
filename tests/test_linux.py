import os
import sys

import pytest

import fake_thinkpad
from fancontrol import linux
from fancontrol.ec import FAN_AUTO, FAN_FULL
from fancontrol.model import detect_model, is_thinkpad, model_name

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux 後端（使用 os.pread 等 Linux 專用呼叫）")


def test_detects_thinkpad_t430(sysroot, monkeypatch):
    import fancontrol.model as model
    monkeypatch.setattr(model, "IS_LINUX", True)
    info = detect_model()
    assert model_name(info) == "ThinkPad T430" and is_thinkpad(info)


def test_fan_control_and_watchdog(fan_log):
    hw = linux.LinuxThinkpadHardware(True)
    assert hw.can_control and fan_log == ["watchdog 30"]
    assert hw.read_temps()[:2] == [58, None]
    assert hw.read_fan() == (FAN_AUTO, 2650)
    hw.write_fan(3)
    assert hw.read_fan()[0] == 3
    hw.write_fan(FAN_FULL)
    assert hw.read_fan() == (FAN_FULL, 4500)
    fan_log.clear()
    hw.keepalive()
    assert fan_log == ["level full-speed"]
    hw.close()
    assert hw.read_fan()[0] == FAN_AUTO and fan_log[-2:] == ["level auto", "watchdog 0"]


def test_no_control_without_fan_control_option(sysroot):
    fake_thinkpad.build_sysroot(sysroot, fan_control=False)
    hw = linux.LinuxThinkpadHardware(True)
    assert not hw.can_control and "fan_control=1" in hw.reason


def test_no_control_without_root(sysroot, monkeypatch):
    monkeypatch.setattr(linux, "is_admin", lambda: False)
    hw = linux.LinuxThinkpadHardware(True)
    assert not hw.can_control and hw.ec is None and hw.ec_status == "需要 root 權限"


def test_ec_sys_reads_one_byte_at_a_time(sysroot, monkeypatch):
    """回歸測試：緩衝讀取會讓 16 位元數值的高位元組變成 0（v1.13.0 的電池溫度問題）。"""
    ec = fake_thinkpad.LatchingEC()
    sizes = []
    real_open = os.open
    monkeypatch.setattr(os, "open", lambda p, f, *a: 99 if p.endswith("/ec0/io") else real_open(p, f, *a))
    monkeypatch.setattr(os, "pread", lambda fd, n, off: (sizes.append(n), ec.pread(fd, n, off))[1])
    monkeypatch.setattr(os, "pwrite", ec.pwrite)
    hw = linux.LinuxThinkpadHardware(True)
    r = hw.read_battery_ec()
    assert round(r["temp"], 2) == 37.85 and r["cycles"] == 8
    assert set(sizes) == {1} and ec.mem[0x81] == 0


def test_ec_status_readonly(sysroot):
    fake_thinkpad.build_sysroot(sysroot, ec_writable=False)
    hw = linux.LinuxThinkpadHardware(True)
    assert hw.read_battery_ec() is None and hw.ec_status == "ec_sys 未開啟寫入"


def test_ec_sys_reloaded_with_write_support(sysroot, monkeypatch):
    fake_thinkpad.build_sysroot(sysroot, ec_writable=False)
    calls = []
    param = sysroot + linux.EC_SYS_PARAM
    monkeypatch.setattr(linux, "modprobe_remove", lambda n: calls.append("rm") or True)

    def mp(name, *a):
        calls.append("load " + " ".join(a))
        open(param, "w").write("Y\n")
        return True
    monkeypatch.setattr(linux, "modprobe", mp)
    hw = linux.LinuxThinkpadHardware(True)
    assert calls == ["rm", "load write_support=1"] and hw.ec.writable and hw.ec_status == ""


def test_lockdown_is_reported_and_not_reloaded(sysroot, monkeypatch):
    fake_thinkpad.build_sysroot(sysroot, ec_writable=False, lockdown="none [integrity] confidentiality")
    monkeypatch.setattr(linux, "modprobe_remove", lambda n: pytest.fail("lockdown 時不應重新載入"))
    hw = linux.LinuxThinkpadHardware(True)
    assert "Secure Boot" in hw.ec_status


def test_battery_reader(sysroot):
    b = linux.LinuxBatteryReader().read()[0]
    assert (b["capacity"], b["full"], b["designed"]) == (40130, 53320, 47520)
    assert b["rate"] == -11800 and b["voltage"] == 11974 and b["maker"] == "SANYO"


def test_cpu_usage_and_frequency(sysroot):
    u = linux.LinuxCpuUsage()
    with open(sysroot + "/proc/stat", "w") as f:
        f.write("cpu  1300 0 600 8100 100 0 0 0 0 0\n")
    assert round(u.read()) == 80
    fr = linux.LinuxCpuFreq()
    assert fr.base_mhz == 2600 and fr.read() == 3270 and "3720QM" in fr.name


def test_power_settings_intel_pstate(sysroot):
    ps = linux.LinuxPowerSettings()
    assert ps.boost_mode() == 2 and ps.max_state() == 100
    ps.set_boost_mode(0)
    ps.set_max_state(80)
    assert ps.boost_mode() == 0 and ps.max_state() == 80


def test_non_thinkpad_is_monitor_only(sysroot):
    objs, _ = linux.build_linux_objects(False, False, "Dell XPS")
    assert not objs["hw"].can_control and "不是 ThinkPad" in objs["hw"].reason
