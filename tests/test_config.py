import json

import pytest

from fancontrol import config


def test_defaults_are_balanced_preset(cfg):
    assert cfg["mode"] == "bios"
    assert config.preset_of(cfg["curve"]) == "balanced"
    assert cfg["critical_temp"] == 85 and cfg["smoothing"] == 5


@pytest.mark.parametrize("key", ["quiet", "balanced", "performance"])
def test_presets_are_valid_curves(key):
    curve = config.PRESETS[key][1]
    assert config.validate_curve(curve) == curve
    assert config.preset_of(curve) == key


def test_custom_curve_label():
    assert config.preset_of([[0, 1], [60, 3]]) == "custom"
    assert config.preset_label("custom") == "自訂"


@pytest.mark.parametrize("curve, msg", [
    ([[50, 3], [60, 2]], "不可越低"),
    ([[50, 3], [50, 4]], "重複"),
    ([[120, 3]], "超出"),
    ([[50, 9]], "超出"),
    ([], "至少"),
])
def test_validate_curve_rejects_bad_curves(curve, msg):
    with pytest.raises(ValueError, match=msg):
        config.validate_curve(curve)


def test_validate_curve_sorts_points():
    assert config.validate_curve([[70, 5], [0, 1]]) == [[0, 1], [70, 5]]


def test_load_config_repairs_invalid_values(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"mode": "turbo", "manual_level": 42, "curve": [[50, 3], [40, 5]],
                                "critical_temp": 200, "smoothing": -3, "turbo_ratios": [1, 2]}))
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    c = config.load_config()
    assert c["mode"] == "bios" and c["manual_level"] == 8
    assert c["curve"] == config.DEFAULT_CONFIG["curve"]
    assert c["critical_temp"] == 100 and c["smoothing"] == 0
    assert c["turbo_ratios"] is None


def test_save_and_load_roundtrip(cfg):
    cfg["mode"] = "smart"
    cfg["curve"] = config.PRESETS["quiet"][1]
    assert config.save_config(cfg)
    again = config.load_config()
    assert again["mode"] == "smart" and config.preset_of(again["curve"]) == "quiet"
