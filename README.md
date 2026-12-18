# FanControl-For-Lenovo

Lenovo ThinkPad 的風扇控制與系統監控程式（Windows 10 / 11 與 Linux，圖形介面）。

[![最新版本](https://img.shields.io/github/v/release/miku0317/fancontrol-for-lenovo?label=%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC&style=for-the-badge)](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest)
[![下載 FanControl.zip](https://img.shields.io/badge/%E4%B8%8B%E8%BC%89-FanControl.zip-e2231a?style=for-the-badge&logo=windows)](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl.zip)

## ⬇ 快速下載

- **[下載最新版 FanControl.zip](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl.zip)**（exe + 說明文件，建議）
- [只下載 FanControl.exe](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl.exe)
- **[Linux 版 FanControl-Linux.tar.gz](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl-Linux.tar.gz)**（安裝方式見下方「Linux」）
- [所有版本與更新說明](https://github.com/miku0317/fancontrol-for-lenovo/releases)

`FanControl.exe` 已內含所需的驅動元件，**下載單一 exe 就能直接使用**。

**建議另外安裝 [PawnIO](https://pawnio.eu/)**（免費、有數位簽章的硬體存取驅動，LibreHardwareMonitor、OpenRGB 等軟體也使用它）：裝了之後，風扇控制會改用 ThinkPad 專用的 EC 介面（不和 Windows 搶同一組 EC 埠，更穩定），也能使用「CPU 效能」的功率上限功能。沒裝 PawnIO 時會自動改用內附的 InpOut。

![FanControl 介面](screenshot.png)

## 支援機型

| 機種 | 風扇控制 | 監控 |
|---|---|---|
| **ThinkPad**（T / X / W / P / L / E 等系列，例如 T430、T480、X230、X1 Carbon） | ✅ | ✅ |
| IdeaPad、Legion、Yoga、ThinkBook 等其他 Lenovo 機種 | ❌ 自動停用 | ✅ CPU、電池 |
| 其他品牌 | ❌ 自動停用 | ✅ CPU、電池 |

風扇控制使用 ThinkPad 標準的內嵌控制器（EC）介面（風扇暫存器 `0x2F`，與 Linux `thinkpad_acpi` 相同）。這是 ThinkPad 系列的設計，**不是所有 Lenovo 電腦都通用**：IdeaPad、Legion 等機種的 EC 配置完全不同，寫入同一個位址可能造成無法預期的結果，所以程式啟動時會讀取機型（SMBIOS），不是 ThinkPad 就只提供監控。

如果你確定自己的機型相容，可以用 `--force-ec` 參數啟動，或在設定檔設定 `"force_ec": true` 強制啟用（風險自負）。

以 ThinkPad T430 為主要目標開發。其他 ThinkPad 機型應可使用，但 EC 溫度感測器的對應可能不同；雙風扇機種（例如 P50/P70、X1 Extreme）的轉速只會顯示第一顆風扇。歡迎回報測試結果。

## 功能

| 類別 | 項目 | 資料來源 |
|---|---|---|
| 風扇控制 | BIOS 自動／智慧溫控曲線／手動等級 0–7／全速 | EC 暫存器 `0x2F` |
| 監控 | 風扇轉速（RPM） | EC `0x84`/`0x85` |
| 監控 | CPU 溫度、其他 EC 溫度感測器 | EC `0x78`–`0x7F` |
| 監控 | CPU 使用率 | Windows `GetSystemTimes` |
| 監控 | 電池電量、剩餘／充滿時間、容量 Wh | Windows 電池驅動 IOCTL |
| 監控 | 電池健康度（滿充 ÷ 設計容量）、循環次數 | Windows 電池驅動 IOCTL |
| 監控 | 充放電速度（W）、電壓（V）、電流（A） | Windows 電池驅動 IOCTL |
| 監控 | 電池溫度、循環次數 | ThinkPad EC 電池資料頁（頁 1：`0xA8` 溫度、`0xA4` 循環次數），或 Windows 電池驅動（若支援） |
| 圖表 | CPU 溫度、使用率、風扇轉速歷史曲線 | — |

最小化／系統匣：
- 按右上角「最小化到系統匣」，或按視窗本身的最小化鈕，視窗會縮到系統匣（右下角通知區域），**風扇控制和監控會繼續在背景執行**。
- 系統匣圖示是**去背的 CPU 溫度數字**（類似 Core Temp），數字顏色依溫度變化：綠 < 60 °C、黃 < 75 °C、橘 < 85 °C、紅 ≥ 85 °C。工作列為淺色主題時會自動改用較深的顏色。
- 滑鼠移到圖示上，會顯示 CPU 溫度／使用率、風扇轉速、目前模式、電池電量與充放電功率。
- **左鍵**點一下圖示：還原視窗。**右鍵**：顯示主視窗、一鍵切換風扇模式（BIOS 自動／智慧溫控：安靜、平衡、效能／手動）、結束。
- 過熱保護啟動時，會跳出 Windows 通知。
- 在「安全與設定」可勾選：
  - 最小化時縮到系統匣（預設開啟）
  - 按 X 關閉時縮到系統匣，不結束程式
  - 啟動時最小化（也可以用 `--minimized` 參數啟動）
- **登入時自動啟動**：在「安全與設定」勾選後，會在 Windows 工作排程器建立「FanControl」工作，登入時以系統管理員權限自動啟動並縮到系統匣，不會跳出 UAC 確認（電池供電時也會啟動）。取消勾選即移除。
- 程式只會同時執行一個；再次開啟時會叫出已在執行的視窗。
- 如果 Windows 把圖示收進「^」隱藏區，可以在 *設定 → 個人化 → 工作列 → 其他系統匣圖示* 把它設成永遠顯示。

CPU 效能（標題列「CPU 效能」按鈕）：
- **Turbo Boost 開關**與**最大處理器狀態**：使用 Windows 電源計畫設定，不需要額外驅動。關閉 Turbo 可明顯降低溫度、噪音與耗電。可選擇與安靜／平衡／效能連動（安靜 = 關閉 Turbo）。
- **實際 CPU 頻率**：顯示在 CPU 使用率卡片與 CPU 效能視窗。
- **功率上限 PL1／PL2（進階）**：可讀取與調整 CPU 功率上限、顯示即時 CPU 功耗與降頻原因（溫度／PROCHOT／功率上限）。需要安裝 **[PawnIO](https://pawnio.eu/)**（程式已內含 PawnIO 的 IntelMSR 模組）。也支援舊的 WinRing0，但它有已知安全漏洞（CVE-2020-14979）、會被 Windows Defender 封鎖，不建議使用，本專案也不提供下載。BIOS 鎖定時無法修改；設定在重新開機後會被 BIOS 還原，可勾選「程式啟動時自動套用」。
- **Turbo 倍頻（超頻）**：顯示並調整 1／2／3／4 核心的 Turbo 倍頻上限（需要 PawnIO，且 BIOS 允許調整，例如刷過 1vyrain 並開啟超頻）。每個值最多比原廠高 4，核心越多倍頻需相同或越低；套用後會讀回 CPU 實際接受的值。重新開機會恢復原廠值，可勾選「程式啟動時自動套用」；若自動套用後 3 分鐘內當機，下次啟動會自動略過，避免開機當機循環。i7-3720QM 原廠為 36／35／34／34，網友回報 +2 左右可穩定。
- **降壓**：ThinkPad T430 等第三代 Intel CPU（Ivy Bridge）沒有軟體電壓偏移介面（從第四代才有），因此無法降壓；真正的超頻也只有 XM 極致版 CPU 才能調倍頻。

檢查更新：
- 標題列的「檢查更新」按鈕（Windows 也可從系統匣右鍵選單）會向 GitHub 查詢最新版本；有新版時顯示更新內容，可直接下載（Windows：FanControl.exe；Linux：FanControl-Linux.tar.gz）、查看發佈頁或略過這個版本。
- 預設啟動時自動檢查（每天最多一次），可在更新視窗中關閉。只會連到 GitHub 的公開 API，不會送出任何個人資料。
- **一鍵更新**：更新視窗中的「立即更新」會自動下載、比對 GitHub 提供的 SHA-256 檢查碼並安裝，完成後自動重新啟動（設定會保留）。也可以勾選「有新版時自動下載並安裝」，讓程式在啟動檢查到新版時直接更新。
  - Windows（exe）：舊檔改名為 `.old`、新檔放回原位（檔名不變，登入時自動啟動仍有效），`.old` 下次啟動時刪除。
  - Linux（用 install.sh 安裝）：由 root 小幫手更新 `/opt/fancontrol/fancontrol.py`。小幫手只會從程式內固定的官方 GitHub 網址下載比自己新的版本，並驗證檢查碼，不接受任何外部指定的網址。
  - v1.14.0 以前的版本沒有這個功能，請手動更新一次到 v1.14.0（Linux 請重新執行 `sudo ./install.sh`），之後就能自動更新。

安全機制：
- **過熱保護**：在智慧或手動模式下，CPU 溫度達到設定值（預設 85 °C）會強制全速，降到該值減 5 °C 以下才解除。
- 連續 3 次讀不到 CPU 溫度，會自動交回 BIOS 控制。
- **關閉程式、登出或關機時，會自動把風扇交回 BIOS 自動模式。**
- 監控執行緒發生意外錯誤時，也會交回 BIOS 控制。
- **風扇故障偵測**：程式指定了等級 1 以上，但轉速持續為 0 超過 15 秒，會判定風扇可能故障（例如卡灰、損壞），交回 BIOS 控制並跳出通知。重新選擇任一模式即可再試一次。BIOS 模式下不偵測（BIOS 在低溫時本來就可能讓風扇停止）。
- **守護程序**：程式啟動時會另外開一個很小的背景程序。主程式若當掉、被工作管理員結束，或超過 20 秒沒有回應，它會立刻把風扇交回 BIOS 自動模式，避免風扇卡在低轉速或停止。

## 安裝

**一般使用者**：
1. （建議）安裝 [PawnIO](https://pawnio.eu/)。
2. 從上方「快速下載」取得 `FanControl.exe`，雙擊執行並同意系統管理員權限即可。

標題列會顯示目前使用的驅動，例如「EC 已連線（PawnIO・ThinkPad EC 介面）」。

程式存取 EC 的優先順序：PawnIO・ThinkPad EC 介面（0x1600）→ PawnIO・標準 ACPI EC（0x62/0x66）→ InpOut → WinRing0。

**從原始碼執行**：

1. 安裝 [Python 3.8 以上版本](https://www.python.org/downloads/windows/)（64 位元），安裝時勾選 *Add python.exe to PATH*。Tkinter 已內建，**不需要安裝其他套件**。
2. 下載 [**InpOut32/64**](https://www.highrez.co.uk/downloads/inpout32/)（Highrez 的 *InpOutBinaries*），把壓縮檔裡 `x64` 資料夾中的 **`inpoutx64.dll`** 複製到 `fancontrol.py` 同一個資料夾（原始碼結構見下方「開發」）。
   - 或安裝 PawnIO，並把 [PawnIO.Modules 0.2.12](https://github.com/namazso/PawnIO.Modules/releases/tag/0.2.12) 中的 `LpcThinkpadEC.bin`、`LpcACPIEC.bin`、`IntelMSR.bin` 放到同一個資料夾。
3. 雙擊 `run.bat`（或 `python fancontrol.py`），同意 UAC 的系統管理員權限要求。

> 如果沒有放 DLL，或沒有系統管理員權限，程式仍會啟動，但只有**監控**功能（CPU 溫度改由 ACPI 熱區讀取），風扇控制會停用。

### 打包成 exe（選用）

執行 `build_exe.bat`，會產生 `dist\FanControl.exe`（雙擊時自動要求管理員權限）。如果資料夾裡有 `inpoutx64.dll`，會自動內嵌進 exe。

## Linux

Linux 版和 Windows 版是同一支程式、同樣的介面與功能，但改用核心的正式介面存取硬體：

| 功能 | Linux 使用的介面 |
|---|---|
| 風扇控制、EC 溫度感測器 | `thinkpad_acpi`（`/proc/acpi/ibm/fan`、`thermal`），需要 `fan_control=1` |
| 程式當掉時的保護 | `thinkpad_acpi` 看門狗：程式停止回應 30 秒，風扇自動交回 BIOS |
| 電池電量／健康度／充放電 | `/sys/class/power_supply/BAT*` |
| 電池溫度、循環次數 | `ec_sys`（經由核心 EC 驅動讀取 EC 電池資料頁，與 ACPI 同步） |
| Turbo、最大處理器狀態、頻率 | cpufreq（`intel_pstate` 或 `acpi-cpufreq`） |
| 功率上限、Turbo 倍頻、CPU 功耗 | `msr` 核心模組 |

**安裝**

1. 下載並解壓縮 [FanControl-Linux.tar.gz](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl-Linux.tar.gz)：

   ```bash
   tar xzf FanControl-Linux.tar.gz && cd FanControl-Linux
   ```

2. 執行安裝腳本：

   ```bash
   sudo ./install.sh
   ```

   腳本會安裝程式到 `/opt/fancontrol`、建立 `fancontrol` 指令與選單捷徑、安裝 root 小幫手的 polkit 規則，並設定 `thinkpad_acpi fan_control=1`、`ec_sys write_support=1` 與開機載入 `msr`、`ec_sys`。需要先安裝 Tkinter（Debian／Ubuntu：`sudo apt install python3-tk`；Fedora：`sudo dnf install python3-tkinter`；Arch：`sudo pacman -S tk`）。
3. 重新開機（讓核心設定生效），從選單開啟「FanControl」，或執行 `fancontrol`。

**權限設計**：圖形介面以一般使用者執行；需要 root 的硬體操作交給 `fancontrol --helper`（由 `pkexec` 啟動的 root 小幫手），它只接受白名單內的操作（風扇、溫度、電池資料頁、CPU 設定）。安裝腳本的 polkit 規則讓登入中的使用者不必輸入密碼；沒用安裝腳本時，啟動時會跳出一次密碼視窗。取消授權則只提供監控。

**注意**

- **電池溫度讀不到**：點「電池溫度」卡片看診斷報告的「ec_sys 狀態」。若 `ec_sys` 已載入但沒開寫入（例如安裝前就已載入），FanControl 會自動以寫入模式重新載入；也可以手動執行 `sudo modprobe -r ec_sys && sudo modprobe ec_sys write_support=1`。
- 啟用 Secure Boot 時，核心 lockdown 會禁止存取 MSR 與 `ec_sys` 寫入：功率上限、Turbo 倍頻、電池溫度無法使用，風扇控制不受影響。
- **通知列圖示**：和 Windows 版的系統匣相同，顯示彩色的溫度數字，右鍵選單可顯示主視窗、切換風扇模式（BIOS／安靜／平衡／效能／手動）、檢查更新或結束；最小化與按 X 也可以縮到通知列。使用 AppIndicator（StatusNotifierItem），支援 KDE、Ubuntu、XFCE、Cinnamon 等桌面；需要 `python3-gi` 與 AyatanaAppIndicator3（`install.sh` 會自動安裝）。其他 GNOME 發行版（例如 Fedora）需要另外安裝「AppIndicator and KStatusNotifierItem Support」擴充套件。沒有通知列時，最小化會縮到工作列。
- 登入時自動啟動使用 `~/.config/autostart`。
- 設定檔存在 `~/.config/fancontrol/fancontrol_config.json`。
- 解除安裝：`sudo ./uninstall.sh`。

## ⚠ 驅動程式被 Windows 封鎖時

存取 EC 需要能讀寫 I/O port 的核心驅動。Windows 11 的 **核心隔離 → 記憶體完整性（HVCI）**，以及「易受攻擊的驅動程式封鎖清單」，可能會擋下 InpOut／WinRing0 的驅動，Windows Defender 也會把 WinRing0 判定為威脅。這種情況下程式會提示「EC 驅動無法啟動」，並以僅監控模式執行。

**解決方法：安裝 [PawnIO](https://pawnio.eu/)**。它有正式的數位簽章，只允許經過簽章的模組存取特定硬體（例如 ThinkPad EC 模組只能存取 0x1600–0x161F），不會被上述機制封鎖。

要不要關閉這些保護請自行評估：這類驅動允許任何有管理員權限的程式直接存取硬體，有一定的安全風險。

## 使用說明

- **BIOS 自動**：原廠行為，程式只負責監控。
- **安靜／平衡／效能**：三組內建的智慧曲線，可在曲線面板按鈕或系統匣右鍵一鍵切換。
  - 安靜：50 °C 以下風扇停止，升速較晚。
  - 平衡：預設曲線。
  - 效能：較早、較積極地升速。
  - 自行修改曲線並按「套用曲線」後會顯示為「自訂」。
- **智慧溫控曲線**：依 CPU 溫度查表決定風扇等級，使用最近 N 秒的**平均溫度**（「溫度平滑」，預設 5 秒，0 = 關閉），避免瞬間升溫讓風扇忽快忽慢；過熱保護仍使用即時溫度。最多 8 個點，溫度 ≥ 門檻就用該點的等級（等級 8 = 全速／disengaged）。降速時有遲滯（預設 4 °C），避免風扇忽快忽慢。溫度越高，等級必須相同或越高。
- **手動固定等級**：拖動滑桿，等級 0（停止）到 7，8 = 全速。拖動滑桿會自動切換到手動模式。
- **EC 溫度感測器**卡片列出 `0x78`–`0x7F` 的原始讀數（`--` 表示沒有該感測器）。

### 設定檔 `fancontrol_config.json`

設定會自動存在程式同一個資料夾，可以直接編輯：

```json
{
  "mode": "smart",
  "manual_level": 3,
  "curve": [[0,1],[50,2],[58,3],[65,4],[70,5],[75,7],[80,8]],
  "hysteresis": 4,
  "critical_temp": 85,
  "poll_interval": 1.0,
  "battery_temp_ec_reg": 124,
  "minimize_to_tray": true,
  "close_to_tray": false,
  "start_minimized": false,
  "force_ec": false,
  "battery_ec_page": true,
  "smoothing": 5,
  "fan_fault_check": true,
  "fan_fault_seconds": 15,
  "turbo_link_presets": false,
  "pl_apply_on_start": false
}
```

- `poll_interval`：更新間隔（0.5–5 秒）。
- `battery_temp_ec_reg`：Windows 電池驅動不提供溫度時，用哪一個 EC 感測器當作電池溫度（十進位，`124` = `0x7C`）。各機型的感測器對應沒有官方文件，請對照「EC 溫度感測器」卡片確認。
- `force_ec`：非 ThinkPad 也強制啟用 EC 存取與風扇控制（風險自負）。
- `battery_ec_page`：是否從 EC 電池資料頁讀取電池溫度與循環次數（只在 ThinkPad 上生效）。
- 從 v1.1 升級時，舊的 `t430fan_config.json` 會被自動讀取。

## 已知限制

- **電池溫度**：ThinkPad 的 Windows 電池驅動通常不提供溫度，所以程式每 10 秒會切換到 EC 的電池資料頁 1（選頁暫存器 `0x81`）讀取溫度與循環次數，讀完立即還原頁碼。這個方法與 Lenovo 電源管理驅動讀的是同一份資料，已在 ThinkPad T430 上與 Lenovo 軟體比對確認；其他 ThinkPad 機型應相同，若數值不對請用下方的診斷回報，或在設定檔設 `"battery_ec_page": false` 關閉。
  - **電池溫度診斷**：點主視窗的「電池溫度」卡片，程式會讀取所有可能的來源（Windows 電池驅動、EC 感測器、WMI 與 Lenovo 命名空間、Lenovo 相關服務與裝置，全部唯讀），產生報告並存成 `battery_diag.txt`。把報告提供給開發者，就能加入你機型的電池溫度讀取方式。
- **EC 存取競爭**：Windows 的 ACPI 驅動也會使用同一組 EC port。程式有等待閒置、逾時重試，而且只在需要時才寫入風扇暫存器，但無法和系統驅動完全互斥（TPFanControl 等同類工具也一樣）。偶爾出現的異常讀數會被過濾。
- 不要同時執行 TPFanControl、Lenovo 的風扇工具或其他會寫入 EC 的程式。
- 如果程式被強制結束，守護程序會把風扇交回 BIOS；但若連守護程序一起結束（例如工作管理員的「結束處理程序樹狀目錄」），風扇會停在最後設定的等級，直到重新開啟本程式或重新開機。
- 測試介面：在非 Windows 系統，或加上 `--demo` 參數執行時，會以模擬資料執行。


## 開發

程式只使用 Python 標準函式庫。原始碼拆成 `src/fancontrol/` 底下的模組；**發佈時**由 `tools/build_single.py` 合併成單一個 `fancontrol.py`，Windows exe、Linux 安裝檔與自動更新都使用這個合併檔（v1.14.0 起的自動更新只會取代這一個檔案，所以發佈版必須維持單一檔案）。

```
fancontrol.py          開發用啟動程式（python fancontrol.py、run.bat）
src/fancontrol/
  version.py           程式名稱與版本號（release.py 會更新）
  platform.py          平台判斷、程式路徑、系統檔案讀寫、系統管理員權限
  config.py            設定檔、智慧曲線預設組合
  model.py             機型偵測
  ec.py                EC 協定、PawnIO、InpOut／WinRing0、風扇暫存器
  hardware.py          Windows EC 硬體後端、展示模式
  winsys.py            Windows：CPU 使用率、電池、電源計畫、CPU 頻率
  cpupower.py          CPU 功率上限、Turbo 倍頻
  linux.py             Linux：thinkpad_acpi、ec_sys、sysfs、msr、cpufreq
  rpc.py               Linux root 小幫手（pkexec、白名單 JSON 呼叫）
  control.py           風扇控制邏輯、監控執行緒
  diag.py              電池溫度診斷
  update.py            檢查更新、自動更新
  tray.py              Windows 系統匣
  widgets.py           介面共用元件
  gui.py               主視窗
  gui_cpu.py           CPU 效能視窗
  gui_diag.py          電池診斷視窗
  gui_update.py        更新視窗
  system.py            開機自動啟動、單一執行個體、Windows 守護程序
  app.py               主程式
tools/build_single.py  合併成單一 fancontrol.py
tests/                 自動測試（pytest）
linux/                 Linux 安裝／解除安裝腳本
run.bat、build_exe.bat Windows 啟動與本機打包
release.py             發佈新版本（版本號、CHANGELOG、git 標籤、推送）
```

**執行測試**（需要 `pip install pytest`；Linux 上有圖形顯示時也會跑介面測試）：

```bash
python -m pytest -q
```

**產生發佈用的單一檔案**：

```bash
python tools/build_single.py build/fancontrol.py
```

測試涵蓋風扇控制邏輯（曲線、遲滯、平滑、過熱保護、故障偵測）、EC 協定與 PawnIO 後端選擇、Linux 後端（以模擬的 `/proc`、`/sys` 執行）、root 小幫手（實際啟動子程序）、自動更新（檢查碼、替換檔案、拒絕降級）、CPU 功率與倍頻、系統匣圖示繪製、電池診斷，以及合併後的單一檔案。GitHub 會在每次推送時於 Linux 與 Windows 上執行測試，發佈前也必須通過測試才會打包。

## 第三方元件

- **InpOut32/64**（`inpoutx64.dll`）：由 Highrez（Phil Gibbons）維護，原作者 Logix4u，以免費軟體形式提供。版權屬原作者所有。發佈版的 exe／zip 內含的是建置時從 [Highrez 官方網站](https://www.highrez.co.uk/downloads/inpout32/) 下載的原始檔案，並以 SHA-256（記錄於 `.github/inpoutx64.sha256`）驗證未被竄改。本專案的原始碼不包含這個 DLL。
- **PawnIO 模組**（`IntelMSR.bin`、`LpcThinkpadEC.bin`、`LpcACPIEC.bin`）：來自 [namazso/PawnIO.Modules](https://github.com/namazso/PawnIO.Modules) 0.2.12 版的官方簽章檔，授權為 LGPL-2.1（全文見發佈檔中的 `PawnIO-Modules-COPYING.txt`）。建置時從官方 Release 下載，並以 SHA-256（記錄於 `.github/pawnio_modules.sha256`）驗證。PawnIO 驅動本身需由使用者自行從 [pawnio.eu](https://pawnio.eu/) 安裝。
