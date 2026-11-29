# 更新紀錄

## v1.5.0 — 2026-11-29

- 新增電池溫度診斷：點「電池溫度」卡片即可讀取所有可能的來源（Windows 電池驅動、EC、WMI、Lenovo 服務與裝置，全部唯讀）並產生報告

## v1.4.0 — 2026-11-29

- 系統匣圖示改為去背、只顯示溫度數字（類似 Core Temp），字體盡量放大且同位數大小一致
- 數字顏色依溫度變化；淺色工作列自動改用較深的顏色

## v1.3.0 — 2026-11-29

- 發佈版內含 InpOut（inpoutx64.dll），下載單一 FanControl.exe 即可使用
- 建置時從 Highrez 官方下載 InpOut，並以固定的 SHA-256 驗證檔案未被更動
- build_exe.bat 偵測到 inpoutx64.dll 時自動內嵌進 exe

## v1.2.1 — 2026-11-29

- 新增快速下載：README 提供「下載最新版」連結與徽章
- 新增 GitHub Actions：版本號變更後自動打包 FanControl.exe 並建立 Release（含版本標籤）

## v1.2.0 — 2026-11-29

- 支援所有 Lenovo ThinkPad 機種（不再限定 T430）
- 啟動時偵測機型；非 ThinkPad（IdeaPad、Legion、Yoga、ThinkBook 等）自動停用風扇控制，只提供監控
- 新增 --force-ec 參數與 force_ec 設定，可強制啟用 EC（風險自負）
- 標題列顯示偵測到的機型
- 主程式改名為 fancontrol.py，設定檔改為 fancontrol_config.json（自動讀取舊設定檔）

## v1.1.0 — 2026-11-29

- 程式名稱改為 FanControl（視窗標題、系統匣、打包的 exe 名稱）
- 新增最小化到系統匣：系統匣圖示顯示 CPU 溫度，左鍵還原，右鍵可切換模式或結束
- 系統匣提示文字顯示 CPU、風扇、電池資訊；過熱保護啟動時跳出通知
- 新增設定：最小化時縮到系統匣、按 X 縮到系統匣、啟動時最小化（`--minimized`）
- 新增 release.py：一鍵更新版本號、CHANGELOG、git 標籤並推送

## v1.0.0 — 2026-11-29

- 第一版：ThinkPad T430 風扇控制（BIOS 自動／智慧曲線／手動／全速）
- 監控 CPU 使用率與溫度、風扇轉速、EC 溫度感測器
- 監控電池電量、健康度、溫度、充放電功率、電壓與電流
- 過熱保護，關閉程式時自動交回 BIOS 控制
