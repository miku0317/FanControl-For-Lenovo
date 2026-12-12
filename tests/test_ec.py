import pytest

import fake_thinkpad
from fancontrol import ec as ecmod
from fancontrol.ec import EmbeddedController, ECError, open_ec, fan_reg_matches, describe_fan_reg
from fancontrol.hardware import ECHardware


def test_acpi_ec_protocol_read_write():
    ports = fake_thinkpad.FakeECPorts()
    ports.mem[0x2F] = 0x80
    ec = EmbeddedController(ports)
    assert ec.read(0x2F) == 0x80
    ec.write(0x2F, 3)
    assert ec.read(0x2F) == 3


def test_thinkpad_second_interface_ports():
    ports = fake_thinkpad.FakeECPorts(0x1600, 0x1604)
    ec = EmbeddedController(ports, 0x1600, 0x1604)
    ec.write(0x81, 1)
    assert ports.mem[0x81] == 1


def test_fan_register_helpers():
    assert fan_reg_matches(0x80, 0x83) and not fan_reg_matches(0x80, 0x40)
    assert fan_reg_matches(0x40, 0x40) and fan_reg_matches(3, 3) and not fan_reg_matches(3, None)
    assert describe_fan_reg(0x40) == "全速" and describe_fan_reg(5) == "等級 5"


def test_battery_page_read_restores_page():
    ports = fake_thinkpad.FakeECPorts()
    hw = ECHardware(EmbeddedController(ports), "fake")
    # 頁 1 的內容：寫入頁碼後由假 EC 回傳
    ports.mem[0xA0:0xB0] = fake_thinkpad.PAGE1
    ports.mem[0x81] = 0
    r = hw.read_battery_ec()
    assert round(r["temp"], 2) == 37.85 and r["cycles"] == 8
    assert ports.mem[0x81] == 0


def test_battery_pages_disabled_for_non_thinkpad():
    hw = ECHardware(EmbeddedController(fake_thinkpad.FakeECPorts()), "fake")
    hw.battery_pages = False
    assert hw.read_battery_ec() is None


def _modules(behaviour, loads):
    class FakeModule:
        def __init__(self, filename):
            loads.append(filename)
            b = behaviour.get(filename)
            if b == "fail":
                raise ecmod.PawnIOError("載入失敗")
            self.ports = b

        def execute(self, fn, inputs=(), out_n=0):
            if fn == "ioctl_pio_read":
                return [self.ports.inb(inputs[0])]
            self.ports.outb(inputs[0], inputs[1])
            return []

        def close(self):
            pass
    return FakeModule


def _thinkpad_ports(data, cmd, cpu=52):
    p = fake_thinkpad.FakeECPorts(data, cmd)
    p.mem[0x2F], p.mem[0x78] = 0x80, cpu
    return p


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(ecmod, "IS_WIN", True)
    monkeypatch.setattr(ecmod, "pawnio_version", lambda: "2.1.0")
    monkeypatch.setattr(ecmod, "ECLock", __import__("threading").RLock)

    class NoPortIO:
        def __init__(self):
            raise ecmod.PortIOError("找不到 inpoutx64.dll")
    monkeypatch.setattr(ecmod, "PortIO", NoPortIO)
    return monkeypatch


def test_open_ec_prefers_thinkpad_interface(win):
    loads = []
    win.setattr(ecmod, "PawnIOModule", _modules({"LpcThinkpadEC.bin": _thinkpad_ports(0x1600, 0x1604),
                                                  "LpcACPIEC.bin": _thinkpad_ports(0x62, 0x66)}, loads))
    ec, label = open_ec()
    assert label == "PawnIO・ThinkPad EC 介面" and ec.read(0x78) == 52


def test_open_ec_falls_back_to_acpi_ec(win):
    loads = []
    win.setattr(ecmod, "PawnIOModule", _modules({"LpcThinkpadEC.bin": "fail",
                                                  "LpcACPIEC.bin": _thinkpad_ports(0x62, 0x66)}, loads))
    _, label = open_ec()
    assert label == "PawnIO・ACPI EC" and loads == ["LpcThinkpadEC.bin", "LpcACPIEC.bin"]


def test_open_ec_rejects_bogus_temperature(win):
    win.setattr(ecmod, "PawnIOModule", _modules({"LpcThinkpadEC.bin": _thinkpad_ports(0x1600, 0x1604, cpu=0xFF),
                                                  "LpcACPIEC.bin": _thinkpad_ports(0x62, 0x66)}, []))
    assert open_ec()[1] == "PawnIO・ACPI EC"


def test_open_ec_reports_all_failures(win):
    win.setattr(ecmod, "pawnio_version", lambda: None)
    with pytest.raises(ecmod.PortIOError, match="(?s)未安裝 PawnIO.*inpoutx64"):
        open_ec()


def test_to_i64():
    assert ecmod._to_i64(1 << 63) == -(1 << 63)
    assert ecmod._to_i64(0x610) == 0x610
    assert ecmod._to_i64(-5) & 0xFFFFFFFFFFFFFFFF == 2 ** 64 - 5


def test_pawnio_ioctl_codes_match_driver():
    assert ecmod.IOCTL_PIO_LOAD_BINARY == 0xA1B22084
    assert ecmod.IOCTL_PIO_EXECUTE_FN == 0xA1B22104


def test_ec_timeout_raises():
    class DeadPorts(fake_thinkpad.FakeECPorts):
        def inb(self, port):
            return 0x02                                    # IBF 永遠忙碌
    with pytest.raises(ECError):
        EmbeddedController(DeadPorts()).read(0x2F)
