"""從 CHANGELOG.md 取出指定版本的內容，加上下載說明，寫成 GitHub Release 說明。

用法：python release_notes.py 1.2.1 notes.md
"""
import re
import sys

version, out = sys.argv[1], sys.argv[2]
with open("CHANGELOG.md", encoding="utf-8") as f:
    log = f.read()
m = re.search(rf"^## v{re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", log, re.M | re.S)
changes = m.group(1).strip() if m else "（CHANGELOG 中沒有這個版本的紀錄）"

notes = f"""## 更新內容

{changes}

## 下載與安裝

1. 下載下方的 **FanControl.exe**（單一檔案即可使用），或 **FanControl.zip**（含說明文件與獨立的 `inpoutx64.dll`）。
2. 執行 `FanControl.exe`，同意系統管理員權限要求。

已內含 [InpOut32/64](https://www.highrez.co.uk/downloads/inpout32/)（Highrez 官方版本，建置時驗證 SHA-256），不需要另外下載。
**Linux**：下載 **FanControl-Linux.tar.gz**，解壓縮後執行 `sudo ./install.sh`（詳見 README 的「Linux」段落）。

風扇控制只支援 **Lenovo ThinkPad**；其他機種會自動改為只監控。

> **建議安裝 [PawnIO](https://pawnio.eu/)**（有數位簽章的硬體存取驅動）：風扇控制會改用 ThinkPad 專用 EC 介面，更穩定，也能使用 CPU 功率上限功能；也能避免 InpOut 被 Windows 11「記憶體完整性」擋下。

> PyInstaller 打包的 exe 偶爾會被 Windows Defender / SmartScreen 誤判，出現「Windows 已保護您的電腦」時，按「其他資訊 → 仍要執行」。
"""
with open(out, "w", encoding="utf-8") as f:
    f.write(notes)
print(f"已寫入 {out}".encode("ascii", "replace").decode())
