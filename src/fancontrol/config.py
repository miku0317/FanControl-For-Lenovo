"""設定檔與智慧曲線預設組合。"""

import json
import os

from .platform import IS_LINUX, app_dir


# ════════════════════════════════════════════════════════════════════
#  設定檔
# ════════════════════════════════════════════════════════════════════
# 智慧曲線預設組合：[溫度°C, 等級]；等級 8 = 全速
PRESETS = {
    "quiet":       ("安靜", [[0, 0], [50, 1], [60, 2], [68, 3], [74, 4], [78, 5], [82, 7], [86, 8]]),
    "balanced":    ("平衡", [[0, 1], [50, 2], [58, 3], [65, 4], [70, 5], [75, 7], [80, 8]]),
    "performance": ("效能", [[0, 2], [45, 3], [52, 4], [58, 5], [64, 6], [70, 7], [76, 8]]),
}


def preset_of(curve):
    """目前曲線對應的預設組合；手動修改過則回傳 "custom"。"""
    for key, (_, pts) in PRESETS.items():
        if [list(p) for p in curve] == pts:
            return key
    return "custom"


def preset_label(key):
    return PRESETS[key][0] if key in PRESETS else "自訂"


DEFAULT_CONFIG = {
    "mode": "bios",              # bios | smart | manual
    "manual_level": 3,           # 0–7，8 = 全速
    # 智慧曲線：[溫度°C, 等級]；溫度 >= 該點即使用該等級。等級 8 = 全速
    "curve": [[0, 1], [50, 2], [58, 3], [65, 4], [70, 5], [75, 7], [80, 8]],
    "hysteresis": 4,             # 降速遲滯（°C）
    "critical_temp": 85,         # 超過此溫度強制全速（BIOS 模式除外）
    "poll_interval": 1.0,        # 秒
    "battery_temp_ec_reg": 0x7C, # 電池溫度的 EC 感測器位址（Windows 驅動不提供時使用）
    "minimize_to_tray": True,    # 最小化時縮到系統匣
    "close_to_tray": False,      # 按視窗 X 時縮到系統匣（不結束程式）
    "start_minimized": False,    # 啟動時直接最小化
    "force_ec": False,           # 非 ThinkPad 也強制啟用 EC（風險自負）
    "battery_ec_page": True,     # 從 ThinkPad EC 電池資料頁讀取電池溫度與循環次數
    "smoothing": 5,              # 智慧曲線使用最近 N 秒的平均溫度（0 = 不平滑）
    "check_updates": True,       # 啟動時自動檢查更新（每天最多一次）
    "last_update_check": 0,
    "skip_version": None,        # 使用者選擇略過的版本（例如 "v1.13.0"）
    "auto_install_updates": False,  # 自動檢查到新版時，直接下載安裝並重新啟動
    "linux_tray_hint_shown": False,  # Linux：已提示過如何啟用通知列圖示
    "fan_fault_check": True,     # 指定等級 ≥1 但轉速持續為 0 時，判定風扇可能故障
    "fan_fault_seconds": 15,
    "turbo_link_presets": False, # 切換安靜／平衡／效能時同時調整 Turbo（安靜 = 關閉）
    "turbo_on_value": 2,         # 開啟 Turbo 時使用的效能提升模式值（記住使用者原本的設定）
    "pl1": None,                 # 使用者設定的功率上限（W），None = 未設定
    "pl2": None,
    "pl_apply_on_start": False,  # 程式啟動時自動套用 PL1/PL2（重開機後 BIOS 會還原）
    "pl_factory": None,          # 第一次讀到的原廠 [PL1, PL2]
    "turbo_ratios": None,        # 使用者設定的 1–4 核 Turbo 倍頻，None = 未設定
    "turbo_factory": None,       # 第一次讀到的原廠 Turbo 倍頻
    "turbo_apply_on_start": False,
    "turbo_apply_pending": False,  # 啟動自動套用後尚未穩定運作 3 分鐘（用來偵測開機當機循環）
}


def config_path():
    if IS_LINUX:    # Linux 安裝在 /opt，一般使用者無法寫入 → 存到 ~/.config/fancontrol/
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "fancontrol")
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        return os.path.join(d, "fancontrol_config.json")
    return os.path.join(app_dir(), "fancontrol_config.json")


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = config_path()
    old = os.path.join(app_dir(), "t430fan_config.json")   # v1.1 以前的檔名
    if not os.path.exists(path) and os.path.exists(old):
        path = old
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k in cfg:
            if k in data:
                cfg[k] = data[k]
    except (OSError, ValueError):
        pass
    # 基本驗證
    if cfg["mode"] not in ("bios", "smart", "manual"):
        cfg["mode"] = "bios"
    cfg["manual_level"] = int(min(8, max(0, int(cfg["manual_level"]))))
    try:
        cfg["curve"] = validate_curve(cfg["curve"])
    except ValueError:
        cfg["curve"] = DEFAULT_CONFIG["curve"]
    cfg["hysteresis"] = int(min(15, max(0, int(cfg["hysteresis"]))))
    cfg["critical_temp"] = int(min(100, max(60, int(cfg["critical_temp"]))))
    cfg["poll_interval"] = float(min(5.0, max(0.5, float(cfg["poll_interval"]))))
    cfg["smoothing"] = int(min(30, max(0, int(cfg["smoothing"]))))
    cfg["fan_fault_seconds"] = int(min(120, max(5, int(cfg["fan_fault_seconds"]))))
    cfg["turbo_on_value"] = int(cfg["turbo_on_value"]) if int(cfg["turbo_on_value"] or 0) > 0 else 2
    for k in ("pl1", "pl2"):
        try:
            cfg[k] = float(cfg[k]) if cfg[k] is not None else None
        except (TypeError, ValueError):
            cfg[k] = None
    for k in ("turbo_ratios", "turbo_factory"):
        v = cfg[k]
        if not (isinstance(v, list) and len(v) == 4 and all(isinstance(x, int) and 8 <= x <= 80 for x in v)):
            cfg[k] = None
    f = cfg["pl_factory"]
    if not (isinstance(f, list) and len(f) == 2 and all(isinstance(x, (int, float)) for x in f)):
        cfg["pl_factory"] = None
    cfg["battery_temp_ec_reg"] = int(cfg["battery_temp_ec_reg"]) & 0xFF
    for k in ("minimize_to_tray", "close_to_tray", "start_minimized", "force_ec", "auto_install_updates",
              "linux_tray_hint_shown",
              "battery_ec_page", "fan_fault_check", "turbo_link_presets",
              "pl_apply_on_start", "turbo_apply_on_start", "turbo_apply_pending"):
        cfg[k] = bool(cfg[k])
    return cfg


def save_config(cfg):
    try:
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


def validate_curve(points):
    pts = []
    for p in points:
        t, l = int(p[0]), int(p[1])
        if not (0 <= t <= 110):
            raise ValueError(f"溫度 {t} 超出 0–110")
        if not (0 <= l <= 8):
            raise ValueError(f"等級 {l} 超出 0–8")
        pts.append([t, l])
    if not pts:
        raise ValueError("曲線至少需要一個點")
    pts.sort(key=lambda p: p[0])
    for a, b in zip(pts, pts[1:]):
        if a[0] == b[0]:
            raise ValueError(f"溫度 {a[0]} 重複")
        if b[1] < a[1]:
            raise ValueError("溫度越高，等級不可越低")
    return pts
