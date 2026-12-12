import shlex
import sys

import pytest

import fake_thinkpad
from fancontrol import rpc

SRC = rpc.__file__.rsplit("fancontrol", 1)[0]
HELPERS = fake_thinkpad.__file__.rsplit("fake_thinkpad", 1)[0]


def test_int_keys_survive_json():
    data = (0, {1: [1, 2], 2: None})
    import json
    back = json.loads(json.dumps(rpc._rpc_enc(data)), object_hook=rpc._rpc_hook)
    assert back == [0, {1: [1, 2], 2: None}]


@pytest.fixture
def helper(tmp_path, monkeypatch):
    root = fake_thinkpad.build_sysroot(str(tmp_path / "root"))
    boot = ("import sys; sys.path[:0] = [%r, %r]; import fake_thinkpad, fancontrol.linux as L; "
            "fake_thinkpad.patch_fan_writes(L); from fancontrol.rpc import helper_main; helper_main()"
            % (SRC, HELPERS))
    monkeypatch.setenv("FANCONTROL_SYSROOT", root)
    monkeypatch.setenv("FANCONTROL_HELPER_CMD", shlex.join(
        ["env", "FANCONTROL_FAKE_ROOT=1", f"FANCONTROL_SYSROOT={root}", sys.executable, "-c", boot]))
    h = rpc.RootHelper()
    yield h, root
    h.close()


@pytest.mark.skipif(sys.platform == "win32", reason="root 小幫手只用於 Linux")
def test_helper_end_to_end(helper):
    h, root = helper
    objs = h.objects()
    assert h.hello["version"]
    hw = objs["hw"]
    assert hw.can_control and hw.name == "EC 已連線（thinkpad_acpi＋ec_sys）"
    assert hw.read_temps()[0] == 58
    hw.write_fan(5)
    assert open(root + "/proc/acpi/ibm/fan").read().count("level:\t\t5") == 1
    assert hasattr(hw, "read_battery_ec") and not hasattr(hw, "not_a_method")


@pytest.mark.skipif(sys.platform == "win32", reason="root 小幫手只用於 Linux")
def test_helper_rejects_methods_outside_whitelist(helper):
    h, _ = helper
    with pytest.raises(ValueError, match="不允許"):
        h.call("hw", "__init__")
    with pytest.raises(ValueError, match="不允許"):
        h.call("os", "system", "true")


@pytest.mark.skipif(sys.platform == "win32", reason="root 小幫手只用於 Linux")
def test_helper_returns_fan_to_auto_when_gui_exits(helper):
    h, root = helper
    h.objects()["hw"].write_fan(3)
    h.close()
    assert "level:\t\tauto" in open(root + "/proc/acpi/ibm/fan").read()
