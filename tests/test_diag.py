import json
import types

import fake_thinkpad
from fancontrol import diag

WIN_PAGE0 = bytes.fromhex("AD0FD414FFFF4B00FA06C62E61008000")


def test_analyze_battery_pages_finds_temperature_and_matches():
    lines = diag.analyze_battery_pages(0, {0: list(WIN_PAGE0), 1: list(fake_thinkpad.PAGE1)},
                                       {"滿充容量 mWh": 53320, "電壓 mV": 11974})
    text = "\n".join(lines)
    assert "0xA8 = 3110 → 38.0°C" in text or "37.9" in text or "37.8" in text
    assert "≈ 滿充容量 mWh" in text and "≈ 電壓 mV" in text


def test_linux_ec_report_explains_readonly(monkeypatch):
    monkeypatch.setattr(diag, "linux_lockdown", lambda: "none")
    monkeypatch.setattr(diag, "ec_sys_writable", lambda: False)
    monkeypatch.setattr(diag.os.path, "exists", lambda p: True)
    out = "\n".join(diag.linux_ec_report(types.SimpleNamespace(ec_status="ec_sys 未開啟寫入")))
    assert "write_support=1" in out


def test_wmi_parse_handles_single_items(monkeypatch):
    fake = {"targets": ["root/wmi", "root/Lenovo"],
            "classes": [{"ns": "root/Lenovo", "class": "Lenovo_Battery", "props": ["Temperature"],
                         "instances": {"Temperature": "31"}}],
            "services": "IBMPMSVC | Lenovo PM Service | Running", "devices": None}
    monkeypatch.setattr(diag, "IS_WIN", True)
    monkeypatch.setattr(diag, "subprocess", types.SimpleNamespace(
        run=lambda *a, **k: types.SimpleNamespace(stdout=json.dumps(fake).encode())))
    lines, hits = diag.wmi_battery_diag()
    assert hits == ["root/Lenovo:Lenovo_Battery.Temperature = 31"]
    assert any("IBMPMSVC" in x for x in lines)
