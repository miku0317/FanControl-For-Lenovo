import pytest

from fancontrol.cpupower import CpuPower, demo_cpu_power, validate_turbo_ratios

# i7-3720QM：TDP 45 W、PL1 45 W、PL2 56.25 W、時間窗 28 秒、BIOS 鎖定
REGS = {0x606: 0xA0E03, 0x614: 360, 0x611: 0, 0x1B1: 0x405, 0xCE: (26 << 8) | (1 << 28),
        0x610: (360 | 1 << 15 | 0x0E << 17 | 3 << 22) | ((450 | 1 << 15) << 32) | (1 << 63),
        0x1AD: 0x22222324}


@pytest.fixture
def cp():
    regs = dict(REGS)
    p = CpuPower(regs.__getitem__, regs.__setitem__)
    p.regs = regs
    return p


def test_reads_limits_and_tdp(cp):
    lim = cp.limits()
    assert cp.tdp == 45 and lim["pl1"] == 45 and lim["pl2"] == 56.25
    assert lim["tau"] == 28 and lim["locked"]


def test_refuses_to_write_when_locked(cp):
    with pytest.raises(OSError, match="鎖定"):
        cp.set_limits(55, 65)


def test_set_limits_keeps_other_bits(cp):
    cp.regs[0x610] &= ~(1 << 63)
    before = cp.regs[0x610]
    cp.set_limits(55, 65)
    lim = cp.limits()
    assert (lim["pl1"], lim["pl2"]) == (55, 65)
    mask = ~0x7FFF & ~(0x7FFF << 32)
    assert cp.regs[0x610] & mask == before & mask


def test_throttle_reasons(cp):
    assert cp.throttle_reasons() == ["溫度", "PROCHOT", "功率上限"]


def test_turbo_ratios_and_platform_info(cp):
    assert cp.turbo_ratios() == [36, 35, 34, 34]
    assert cp.platform_info() == {"base": 26, "programmable": True}
    assert cp.set_turbo_ratios([37, 36, 35, 35]) == [37, 36, 35, 35]
    assert cp.regs[0x1AD] >> 32 == REGS[0x1AD] >> 32           # 高位元保留


def test_demo_cpu_clamps_to_factory_plus_4():
    p = demo_cpu_power()
    assert p.set_turbo_ratios([42, 41, 40, 40]) == [40, 39, 38, 38]


@pytest.mark.parametrize("ratios, ok", [
    ([37, 36, 35, 35], True), ([40, 39, 38, 38], True),
    ([41, 35, 34, 34], False), ([36, 37, 34, 34], False), ([20, 20, 20, 20], False),
])
def test_validate_turbo_ratios(ratios, ok):
    fac = [36, 35, 34, 34]
    if ok:
        assert validate_turbo_ratios(ratios, fac) == ratios
    else:
        with pytest.raises(ValueError):
            validate_turbo_ratios(ratios, fac)
