"""電池溫度診斷報告與 EC 電池資料頁掃描分析。"""

import json
import os
import subprocess
import sys
import time

from .linux import ec_sys_writable, linux_lockdown
from .model import detect_model, model_name
from .platform import IS_LINUX, IS_WIN, _sp, app_dir
from .version import APP_NAME, VERSION


# ════════════════════════════════════════════════════════════════════
#  電池溫度診斷（全部唯讀）
# ════════════════════════════════════════════════════════════════════
# 掃描 WMI：root/wmi 與 root/cimv2 中和電池有關的類別，以及所有 Lenovo / ThinkPad 命名空間；
# 另外列出 Lenovo 相關的服務與裝置，用來判斷 Lenovo 軟體從哪裡讀取電池溫度。
_WMI_DIAG_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$targets = @(
  @{ ns = 'root/wmi';   match = 'batt|lenovo|thinkpad|ibm' },
  @{ ns = 'root/cimv2'; match = 'batt' }
)
Get-CimInstance -Namespace root -ClassName __NAMESPACE |
  Where-Object { $_.Name -match 'lenovo|thinkpad|ibm' } |
  ForEach-Object { $targets += @{ ns = "root/$($_.Name)"; match = '.' } }
$classes = @()
foreach ($t in $targets) {
  $list = Get-CimClass -Namespace $t.ns | Where-Object {
    $_.CimClassName -notmatch '^(__|CIM_|MSFT_|Win32_Perf)' -and $_.CimClassName -match $t.match }
  foreach ($c in ($list | Select-Object -First 80)) {
    $item = [ordered]@{ ns = $t.ns; class = $c.CimClassName;
                        props = @($c.CimClassProperties.Name); instances = @() }
    $inst = Get-CimInstance -Namespace $t.ns -ClassName $c.CimClassName -OperationTimeoutSec 5
    foreach ($i in ($inst | Select-Object -First 4)) {
      $h = [ordered]@{}
      foreach ($p in $i.CimInstanceProperties) {
        if ($null -ne $p.Value) { $v = "$($p.Value)"; if ($v.Length -lt 160) { $h[$p.Name] = $v } }
      }
      $item.instances += $h
    }
    $classes += $item
  }
}
$services = @(Get-Service | Where-Object {
  $_.Name -match 'lenovo|ibmpm|tppwr|pwmif|imcontroller|tpfan|thinkpad' -or
  $_.DisplayName -match 'lenovo|thinkpad|power manager' } |
  ForEach-Object { "$($_.Name) | $($_.DisplayName) | $($_.Status)" })
$devices = @(Get-PnpDevice -PresentOnly | Where-Object {
  $_.FriendlyName -match 'lenovo|thinkpad|ibm|battery|batter|power' } |
  ForEach-Object { "$($_.Class) | $($_.FriendlyName) | $($_.InstanceId)" })
[ordered]@{ targets = @($targets | ForEach-Object { $_.ns }); classes = $classes;
            services = $services; devices = $devices } | ConvertTo-Json -Depth 6 -Compress
"""


def wmi_battery_diag():
    """執行 WMI 掃描，回傳 (文字行列表, 找到的溫度候選列表)。"""
    if not IS_WIN:
        return ["（Linux 沒有 WMI；電池溫度請用下方的「進階：掃描 EC 電池資料頁」）"
                if IS_LINUX else "（非 Windows，略過 WMI 掃描）"], []
    import base64
    enc = base64.b64encode(_WMI_DIAG_PS.encode("utf-16-le")).decode()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                            "Bypass", "-EncodedCommand", enc], capture_output=True,
                           timeout=180, creationflags=0x08000000)
        data = json.loads(r.stdout.decode("utf-8", "replace").strip() or "{}")
    except Exception as e:  # noqa: BLE001
        return [f"WMI 掃描失敗：{e}"], []
    lines, hits = [], []
    lines.append("掃描的命名空間：" + ", ".join(_as_list(data.get("targets"))))
    for c in _as_list(data.get("classes")):
        props = _as_list(c.get("props"))
        temp_props = [p for p in props if "temp" in str(p).lower()]
        mark = "★ " if temp_props else "  "
        insts = _as_list(c.get("instances"))
        lines.append(f"{mark}{c.get('ns')}:{c.get('class')}（{len(insts)} 筆）")
        if temp_props:
            lines.append(f"      溫度相關屬性：{', '.join(temp_props)}")
        for n, inst in enumerate(insts, 1):
            if not isinstance(inst, dict) or not inst:
                continue
            kv = ", ".join(f"{k}={v}" for k, v in inst.items() if k not in ("PSComputerName",))
            lines.append(f"      [{n}] {kv[:600]}")
            for p in temp_props:
                if p in inst:
                    hits.append(f"{c.get('ns')}:{c.get('class')}.{p} = {inst[p]}")
    lines.append("")
    lines.append("Lenovo 相關服務：")
    lines += ["  " + x for x in _as_list(data.get("services"))] or ["  （無）"]
    lines.append("相關裝置：")
    lines += ["  " + x for x in _as_list(data.get("devices"))] or ["  （無）"]
    return lines, hits


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def run_battery_diag(hw, battery, cfg):
    """產生電池溫度診斷報告（純讀取，不寫入任何硬體）。"""
    info = detect_model()
    out = [f"{APP_NAME} v{VERSION} 電池溫度診斷",
           f"時間：{time.strftime('%Y-%m-%d %H:%M:%S')}",
           f"機型：{model_name(info)}（{info.get('maker')} / {info.get('product')} / "
           f"{info.get('version')} / {info.get('family')}）",
           (f"Windows：{sys.getwindowsversion().build}" if IS_WIN
            else f"系統：{' '.join(os.uname()[0:3:2])}" if hasattr(os, "uname") else f"系統：{sys.platform}"),
           f"EC 存取：{hw.name}", ""]

    out.append("【1】Linux 電池資訊（/sys/class/power_supply）" if IS_LINUX
               else "【1】Windows 電池驅動（IOCTL BatteryTemperature）")
    if battery and hasattr(battery, "probe_temperature"):
        out += ["  " + x for x in battery.probe_temperature()]
    else:
        out.append("  （無法使用）")
    out.append("")

    out.append("【2】EC 溫度感測器（唯讀；目前電池溫度設定讀 "
               f"0x{cfg['battery_temp_ec_reg']:02X}）")
    if hasattr(hw, "read_raw"):
        raw = hw.read_raw(list(range(0x78, 0x80)) + list(range(0xC0, 0xC8)))
        for base in (0x78, 0xC0):
            vals = [raw.get(a) for a in range(base, base + 8)]
            out.append("  " + "  ".join(
                f"{base + i:02X}:{'??' if v is None else f'{v:3d}'}" for i, v in enumerate(vals)))
        out.append("  （0 或 128 以上通常代表沒有該感測器）")
    else:
        out.append("  （EC 未連線，略過）")
    out.append("")

    if IS_LINUX:
        out += linux_ec_report(hw)
    out.append("【3】WMI 掃描（★ = 有溫度相關屬性）")
    lines, hits = wmi_battery_diag()
    out += ["  " + x for x in lines]
    out.append("")
    out.append("【結果】")
    if hits:
        out.append("  找到可能的電池溫度來源：")
        out += ["   - " + h for h in hits]
    else:
        out.append("  WMI 中沒有找到電池溫度。")
    out.append("")
    out.append("請把這份報告（或 battery_diag.txt）提供給開發者，以便加入你機型的電池溫度讀取方式。")
    return "\n".join(out)


def analyze_battery_pages(orig, pages, ref):
    """把電池資料頁掃描結果整理成文字；標出像溫度的值，以及和 Windows 已知數值相符的欄位。"""
    lines = [f"掃描前頁碼 0x81 = {'??' if orig is None else f'0x{orig:02X}'}（掃描後已還原）",
             f"參考值（{'系統' if IS_LINUX else 'Windows'}）：" + ", ".join(f"{k}={v}" for k, v in ref.items() if v), ""]
    candidates = []
    for p in sorted(pages):
        data = pages[p]
        if data is None:
            lines.append(f"頁 {p:02X}：讀取不穩定（頁碼被系統改掉）")
            continue
        lines.append(f"頁 {p:02X}：" + " ".join(f"{b:02X}" for b in data))
        for i in range(0, 16, 2):
            w = data[i] | data[i + 1] << 8
            off = 0xA0 + i
            if 2880 <= w <= 3330:
                c = w / 10 - 273.15
                lines.append(f"      ★ 0x{off:02X} = {w} → {c:.1f}°C（0.1 K）")
                candidates.append(f"頁 {p:02X} 位址 0x{off:02X}：{c:.1f}°C（0.1 K 字組）")
            for name, val in ref.items():
                if not val:
                    continue
                for mul in (1, 10):
                    if abs(w * mul - val) <= max(3 * mul, val * 0.02):
                        lines.append(f"        0x{off:02X} = {w}{' ×10' if mul == 10 else ''} ≈ {name}")
                        break
        for i, b in enumerate(data):
            if i % 2 == 0 and 15 <= b <= 60 and data[i + 1] == 0:   # 小數值字組，可能是 °C
                candidates.append(f"頁 {p:02X} 位址 0x{0xA0 + i:02X}：{b}°C？（位元組）")
    lines.append("")
    lines.append("可能的電池溫度（請和 Lenovo 軟體顯示的溫度比對）：")
    lines += ["  " + c for c in candidates] or ["  （沒有找到）"]
    return lines


def linux_ec_report(hw):
    """Linux 診斷：ec_sys 與核心 lockdown 狀態，以及對應的解決方法。"""
    ld = linux_lockdown()
    loaded = os.path.exists(_sp("/sys/module/ec_sys"))
    status = getattr(hw, "ec_status", "")
    out = ["【2b】ec_sys 狀態（Linux 讀取電池溫度需要 ec_sys 寫入支援）",
           f"  ec_sys 模組：{'已載入' if loaded else '未載入'}"
           + (f"，write_support = {'Y（可寫入）' if ec_sys_writable() else 'N（唯讀）'}" if loaded else ""),
           f"  核心 lockdown：{ld or '無法判斷'}",
           f"  FanControl：{status or '可以讀寫 EC 電池資料頁'}"]
    if ld not in (None, "none"):
        out += ["  ⚠ 核心 lockdown 已啟用（通常是因為 Secure Boot），會禁止 ec_sys 寫入，",
                "    因此無法讀取電池溫度。要使用這個功能，請在 BIOS 關閉 Secure Boot。"]
    elif loaded and not ec_sys_writable():
        out += ["  ⚠ ec_sys 沒有開啟寫入。執行下列指令後重新開啟 FanControl：",
                "    sudo modprobe -r ec_sys && sudo modprobe ec_sys write_support=1",
                "    （linux/install.sh 已設定開機時自動開啟寫入，重新開機後也會生效）"]
    elif not loaded:
        out += ["  ⚠ ec_sys 未載入：sudo modprobe ec_sys write_support=1"]
    out.append("")
    return out


def save_diag_report(text):
    for d in (app_dir(), os.path.join(os.path.expanduser("~"), "Documents"),
              os.path.expanduser("~")):
        path = os.path.join(d, "battery_diag.txt")
        try:
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write(text)
            return path
        except OSError:
            continue
    return None
