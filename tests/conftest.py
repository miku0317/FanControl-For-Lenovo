import sys

import pytest

import fake_thinkpad


@pytest.fixture
def sysroot(tmp_path, monkeypatch):
    """模擬的 ThinkPad T430 Linux 系統檔案；把所有模組的 SYSROOT 指向它，並視為 root。"""
    root = fake_thinkpad.build_sysroot(str(tmp_path / "root"))
    for name, mod in list(sys.modules.items()):
        if name.startswith("fancontrol") and hasattr(mod, "SYSROOT"):
            monkeypatch.setattr(mod, "SYSROOT", root)
    import fancontrol.linux as linux
    monkeypatch.setattr(linux, "is_admin", lambda: True)
    monkeypatch.setattr(linux, "modprobe", lambda *a: False)
    monkeypatch.setattr(linux, "modprobe_remove", lambda *a: False)
    return root


@pytest.fixture
def fan_log(sysroot, monkeypatch):
    """讓模擬的風扇檔回應指令，回傳寫入的指令紀錄。"""
    import fancontrol.linux as linux
    monkeypatch.setattr(linux, "_write", linux._write)       # 測試結束時還原
    return fake_thinkpad.patch_fan_writes(linux)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """預設設定（存檔位置指到暫存資料夾，不碰使用者的設定檔）。"""
    import fancontrol.config as config
    monkeypatch.setattr(config, "config_path", lambda: str(tmp_path / "config.json"))
    return config.load_config()


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture
def clock(monkeypatch):
    """可手動推進的時間（只替換風扇控制模組使用的 time）。"""
    import fancontrol.control as control
    c = FakeClock()
    monkeypatch.setattr(control, "time", c)
    return c
