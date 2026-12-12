import pytest

from fancontrol import config
from fancontrol.control import FanController
from fancontrol.ec import FAN_AUTO, FAN_FULL
from fancontrol.hardware import DemoHardware


@pytest.fixture
def ctl(cfg, clock):
    hw = DemoHardware()
    return FanController(hw, cfg), hw


def step(c, hw, temp, rpm=2500, clock=None):
    c.step(temp, hw.reg, rpm)
    if clock:
        clock.t += 1


def test_bios_mode_restores_auto(ctl):
    c, hw = ctl
    hw.reg = 3
    c.set_mode("bios")
    step(c, hw, 60)
    assert hw.reg == FAN_AUTO and c.target is None


def test_manual_mode_sets_level(ctl):
    c, hw = ctl
    c.set_manual(4)
    c.set_mode("manual")
    step(c, hw, 60)
    assert hw.reg == 4 and c.target == 4


def test_smart_curve_follows_temperature(ctl, clock):
    c, hw = ctl
    c.cfg["smoothing"] = 0
    c.set_mode("smart")
    for temp, want in [(40, 1), (52, 2), (66, 4), (71, 5), (76, 7)]:
        step(c, hw, temp, clock=clock)
        assert c.target == want, temp


def test_hysteresis_delays_slowdown(ctl, clock):
    c, hw = ctl
    c.cfg["smoothing"] = 0
    c.set_mode("smart")
    step(c, hw, 71, clock=clock)
    assert c.target == 5
    step(c, hw, 68, clock=clock)            # 70 − 4 °C 遲滯以內：維持
    assert c.target == 5
    step(c, hw, 64, clock=clock)            # 低於 66：降速
    assert c.target == 3


def test_smoothing_ignores_short_spike(ctl, clock):
    c, hw = ctl
    c.set_mode("smart")
    for _ in range(5):
        step(c, hw, 55, clock=clock)
    step(c, hw, 80, clock=clock)            # 1 秒的高溫
    assert c.smoothed < 65 and c.target <= 3


def test_overheat_forces_full_speed_and_latches(ctl, clock):
    c, hw = ctl
    c.set_mode("smart")
    step(c, hw, 90, clock=clock)
    assert c.emergency and hw.reg == FAN_FULL
    step(c, hw, 83, clock=clock)            # 85 − 5 之上：維持全速
    assert c.emergency
    step(c, hw, 79, clock=clock)
    assert not c.emergency


def test_unreadable_temperature_hands_back_to_bios(ctl):
    c, hw = ctl
    c.set_manual(2)
    c.set_mode("manual")
    for _ in range(3):
        c.step(None, hw.reg, 2000)
    assert hw.reg == FAN_AUTO and "BIOS" in c.status


def test_fan_fault_detected_after_15s_and_cleared_by_mode_change(ctl, clock):
    c, hw = ctl
    c.set_manual(3)
    c.set_mode("manual")
    for _ in range(17):
        step(c, hw, 60, rpm=0, clock=clock)
    assert c.fault and hw.reg == FAN_AUTO
    c.set_mode("manual")
    step(c, hw, 60, rpm=2500, clock=clock)
    assert not c.fault and hw.reg == 3


def test_slow_spin_up_is_not_a_fault(ctl, clock):
    c, hw = ctl
    c.set_manual(3)
    c.set_mode("manual")
    for rpm in [0, 0, 0] + [2500] * 20:
        step(c, hw, 60, rpm=rpm, clock=clock)
    assert not c.fault


def test_no_fault_in_bios_mode_or_when_rpm_unknown(ctl, clock):
    c, hw = ctl
    c.set_mode("bios")
    for _ in range(20):
        step(c, hw, 40, rpm=0, clock=clock)
    assert not c.fault
    c.set_mode("manual")
    for _ in range(20):
        step(c, hw, 60, rpm=None, clock=clock)
    assert not c.fault


def test_status_shows_preset_name(ctl, clock):
    c, hw = ctl
    c.set_curve(config.PRESETS["quiet"][1])
    c.set_mode("smart")
    step(c, hw, 60, clock=clock)
    assert "安靜" in c.status
