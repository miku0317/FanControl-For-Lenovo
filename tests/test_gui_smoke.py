"""介面冒煙測試：需要圖形顯示（設定 DISPLAY 或在 Windows 上），否則略過。"""
import os
import sys

import pytest

tk = pytest.importorskip("tkinter")
if sys.platform != "win32" and not os.environ.get("DISPLAY"):
    pytest.skip("沒有圖形顯示", allow_module_level=True)


def test_demo_window_updates_cards(cfg):
    import queue
    from fancontrol.control import FanController, Monitor
    from fancontrol.cpupower import DemoCpuFreq, DemoPowerSettings, demo_cpu_power
    from fancontrol.gui import App
    from fancontrol.hardware import DemoCpu, DemoHardware
    from fancontrol.winsys import DemoBattery
    cfg["check_updates"] = False
    hw = DemoHardware()
    c = FanController(hw, cfg)
    m = Monitor(hw, DemoCpu(hw), DemoBattery(), c, cfg)
    m.psettings = DemoPowerSettings()
    m.freq, m.cpu_power = DemoCpuFreq(hw, m.psettings), demo_cpu_power()
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("無法建立視窗")
    app = App(root, hw, m, c, cfg, None, None, queue.Queue(), False, "ThinkPad T430")
    m.start()
    seen = {}

    def check():
        seen["temp"] = app.cards["temp"].value.cget("text")
        app.open_cpu_window()
        seen["cpu_win"] = app._cpu_win.winfo_exists()
        app.apply_preset("quiet")
        seen["mode"] = cfg["mode"]
        app.quit_app()
    root.after(2500, check)
    root.mainloop()
    assert seen["temp"].endswith("°C") and seen["cpu_win"] and seen["mode"] == "smart"
