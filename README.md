# FanControl-For-Lenovo

Lenovo ThinkPad 的風扇控制與系統監控程式（Windows 10 / 11，圖形介面）。

[![最新版本](https://img.shields.io/github/v/release/miku0317/fancontrol-for-lenovo?label=%E6%9C%80%E6%96%B0%E7%89%88%E6%9C%AC&style=for-the-badge)](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest)
[![下載 FanControl.zip](https://img.shields.io/badge/%E4%B8%8B%E8%BC%89-FanControl.zip-e2231a?style=for-the-badge&logo=windows)](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl.zip)

## ⬇ 快速下載

- **[下載最新版 FanControl.zip](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl.zip)**（exe + 說明文件，建議）
- [只下載 FanControl.exe](https://github.com/miku0317/fancontrol-for-lenovo/releases/latest/download/FanControl.exe)
- [所有版本與更新說明](https://github.com/miku0317/fancontrol-for-lenovo/releases)

`FanControl.exe` 已內含 [InpOut32/64](https://www.highrez.co.uk/downloads/inpout32/) 驅動（`inpoutx64.dll`），**下載單一 exe 就能直接使用**，不需要另外下載任何東西。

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
| 監控 | 電池溫度 | 電池驅動（若支援），否則用 EC 感測器 `0x7C` |
| 圖表 | CPU 溫度、使用率、風扇轉速歷史曲線 | — |

最小化／系統匣：
- 按右上角「最小化到系統匣」，或按視窗本身的最小化鈕，視窗會縮到系統匣（右下角通知區域），**風扇控制和監控會繼續在背景執行**。
- 系統匣圖示會直接**顯示 CPU 溫度數字**，底色依溫度變化：綠 < 60 °C、黃 < 75 °C、橘 < 85 °C、紅 ≥ 85 °C。
- 滑鼠移到圖示上，會顯示 CPU 溫度／使用率、風扇轉速、目前模式、電池電量與充放電功率。
- **左鍵**點一下圖示：還原視窗。**右鍵**：顯示主視窗、切換風扇模式（BIOS／智慧／手動）、結束。
- 過熱保護啟動時，會跳出 Windows 通知。
- 在「安全與設定」可勾選：
  - 最小化時縮到系統匣（預設開啟）
  - 按 X 關閉時縮到系統匣，不結束程式
  - 啟動時最小化（也可以用 `--minimized` 參數啟動）
- 如果 Windows 把圖示收進「^」隱藏區，可以在 *設定 → 個人化 → 工作列 → 其他系統匣圖示* 把它設成永遠顯示。

安全機制：
- **過熱保護**：在智慧或手動模式下，CPU 溫度達到設定值（預設 85 °C）會強制全速，降到該值減 5 °C 以下才解除。
- 連續 3 次讀不到 CPU 溫度，會自動交回 BIOS 控制。
- **關閉程式、登出或關機時，會自動把風扇交回 BIOS 自動模式。**
- 監控執行緒發生意外錯誤時，也會交回 BIOS 控制。

## 安裝

**一般使用者**：從上方「快速下載」取得 `FanControl.exe`，雙擊執行並同意系統管理員權限即可。

**從原始碼執行**：

1. 安裝 [Python 3.8 以上版本](https://www.python.org/downloads/windows/)（64 位元），安裝時勾選 *Add python.exe to PATH*。Tkinter 已內建，**不需要安裝其他套件**。
2. 下載 [**InpOut32/64**](https://www.highrez.co.uk/downloads/inpout32/)（Highrez 的 *InpOutBinaries*），把壓縮檔裡 `x64` 資料夾中的 **`inpoutx64.dll`** 複製到 `fancontrol.py` 同一個資料夾。
   - 也可以改用 `WinRing0x64.dll` 加 `WinRing0x64.sys`（程式會自動偵測）。
3. 雙擊 `run.bat`（或 `python fancontrol.py`），同意 UAC 的系統管理員權限要求。

> 如果沒有放 DLL，或沒有系統管理員權限，程式仍會啟動，但只有**監控**功能（CPU 溫度改由 ACPI 熱區讀取），風扇控制會停用。

### 打包成 exe（選用）

執行 `build_exe.bat`，會產生 `dist\FanControl.exe`（雙擊時自動要求管理員權限）。如果資料夾裡有 `inpoutx64.dll`，會自動內嵌進 exe。

## ⚠ 驅動程式被 Windows 封鎖時

存取 EC 需要能讀寫 I/O port 的核心驅動。Windows 11 的 **核心隔離 → 記憶體完整性（HVCI）**，以及「易受攻擊的驅動程式封鎖清單」，可能會擋下 InpOut／WinRing0 的驅動，Windows Defender 也可能把 WinRing0 判定為威脅。這種情況下程式會提示「EC 驅動無法啟動」，並以僅監控模式執行。

要不要關閉這些保護請自行評估：這類驅動允許任何有管理員權限的程式直接存取硬體，有一定的安全風險。

## 使用說明

- **BIOS 自動**：原廠行為，程式只負責監控。
- **智慧溫控曲線**：依 CPU 溫度查表決定風扇等級。最多 8 個點，溫度 ≥ 門檻就用該點的等級（等級 8 = 全速／disengaged）。降速時有遲滯（預設 4 °C），避免風扇忽快忽慢。溫度越高，等級必須相同或越高。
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
  "force_ec": false
}
```

- `poll_interval`：更新間隔（0.5–5 秒）。
- `battery_temp_ec_reg`：Windows 電池驅動不提供溫度時，用哪一個 EC 感測器當作電池溫度（十進位，`124` = `0x7C`）。各機型的感測器對應沒有官方文件，請對照「EC 溫度感測器」卡片確認。
- `force_ec`：非 ThinkPad 也強制啟用 EC 存取與風扇控制（風險自負）。
- 從 v1.1 升級時，舊的 `t430fan_config.json` 會被自動讀取。

## 已知限制

- **電池溫度**：ThinkPad 的 Windows ACPI 電池驅動通常不提供溫度，這時會改讀 EC 感測器 `0x7C`（多數 ThinkPad 為主電池感測器）。如果該值不存在，會顯示「--」。
- **EC 存取競爭**：Windows 的 ACPI 驅動也會使用同一組 EC port。程式有等待閒置、逾時重試，而且只在需要時才寫入風扇暫存器，但無法和系統驅動完全互斥（TPFanControl 等同類工具也一樣）。偶爾出現的異常讀數會被過濾。
- 不要同時執行 TPFanControl、Lenovo 的風扇工具或其他會寫入 EC 的程式。
- 如果程式被強制結束（例如工作管理員結束），風扇會停在最後設定的等級，直到重新開啟本程式、切回 BIOS 模式，或重新開機。
- 測試介面：在非 Windows 系統，或加上 `--demo` 參數執行時，會以模擬資料執行。

## 發佈新版本

版本號寫在 `fancontrol.py` 的 `VERSION`，更新紀錄在 [CHANGELOG.md](CHANGELOG.md)。用 `release.py` 一次完成更新版本號、寫入 CHANGELOG、git commit、建立 `vX.Y.Z` 標籤並推送到 GitHub：

```bash
python release.py patch "修正 xxx"
```

```bash
python release.py minor "新增 xxx" "改善 yyy"
```

推送到 `main` 後，GitHub Actions 會自動打包 exe 並建立該版本的 Release（含標籤），「快速下載」連結就會指向新版本。進度可在 GitHub 的 *Actions* 分頁查看。

`patch` 是 1.1.0 → 1.1.1，`minor` 是 → 1.2.0，`major` 是 → 2.0.0，也可以直接寫版本號，例如 `1.4.2`。加上 `--no-push` 則只在本機 commit，不推送。

## 檔案

```
fancontrol.py     主程式（單一檔案，只用標準函式庫）
run.bat           啟動
build_exe.bat     打包成 exe
release.py        發佈新版本（版本號、CHANGELOG、git 標籤、推送）
CHANGELOG.md      更新紀錄
```

## 第三方元件

- **InpOut32/64**（`inpoutx64.dll`）：由 Highrez（Phil Gibbons）維護，原作者 Logix4u，以免費軟體形式提供。版權屬原作者所有。發佈版的 exe／zip 內含的是建置時從 [Highrez 官方網站](https://www.highrez.co.uk/downloads/inpout32/) 下載的原始檔案，並以 SHA-256（記錄於 `.github/inpoutx64.sha256`）驗證未被竄改。本專案的原始碼不包含這個 DLL。
