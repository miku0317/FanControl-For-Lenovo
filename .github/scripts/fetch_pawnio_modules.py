"""從 PawnIO.Modules 官方 GitHub Release 下載已簽章的模組，並驗證 SHA-256。

* 需要的模組：IntelMSR.bin（CPU 功率上限）、LpcThinkpadEC.bin（ThinkPad 專用 EC 介面）、
  LpcACPIEC.bin（標準 ACPI EC）。另外下載 COPYING（LGPL-2.1 授權全文）一起發佈。
* 期望的雜湊值記錄在 .github/pawnio_modules.sha256（每行「雜湊  檔名」）。
* 該檔案不存在或缺少某個模組時：照常輸出檔案，但標記 pinned=false（不發佈 Release），
  並在 Actions 註記中顯示雜湊值，供人工確認後寫入。
* 雜湊值不符時：直接失敗。
"""
import hashlib
import io
import json
import os
import sys
import time
import urllib.request
import zipfile

REPO = "namazso/PawnIO.Modules"
TAG = "0.2.12"                      # LpcThinkpadEC 從這一版開始提供
NEEDED = ["IntelMSR.bin", "LpcThinkpadEC.bin", "LpcACPIEC.bin"]
PIN_FILE = os.path.join(".github", "pawnio_modules.sha256")


def output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def get(url, accept=None):
    headers = {"User-Agent": "FanControl-build"}
    token = os.environ.get("GH_TOKEN")
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    if accept:
        headers["Accept"] = accept
    last = None
    for i in range(3):                       # 網路暫時失敗時重試
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"::warning title=Download failed::{url}（第 {i + 1} 次）：{e}")
            time.sleep(5 * (i + 1))
    raise last


release = json.loads(get(f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"))
found = {}
for asset in release.get("assets", []):
    name = asset["name"]
    print("release asset:", name, asset["size"])
    if not (name.lower().endswith(".zip") or name in NEEDED):
        continue
    data = get(asset["url"], accept="application/octet-stream")
    if name in NEEDED:
        found.setdefault(name, data)
        continue
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for member in zf.namelist():
            base = member.replace("\\", "/").rsplit("/", 1)[-1]
            if base in NEEDED and base not in found:
                found[base] = zf.read(member)
                print(f"  {base} <- {name}:{member}")

missing = [n for n in NEEDED if n not in found]
if missing:
    print(f"::error::PawnIO.Modules {TAG} 中找不到：{', '.join(missing)}")
    sys.exit(1)

for name, data in found.items():
    with open(name, "wb") as f:
        f.write(data)
with open("PawnIO-Modules-COPYING.txt", "wb") as f:
    f.write(get(f"https://raw.githubusercontent.com/{REPO}/{TAG}/COPYING"))

pins = {}
if os.path.exists(PIN_FILE):
    with open(PIN_FILE, encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) >= 2:
                pins[parts[1]] = parts[0].lower()

pinned = True
for name in NEEDED:
    digest = hashlib.sha256(found[name]).hexdigest()
    if name not in pins:
        print(f"::notice title=PawnIO module not pinned::{digest}  {name} "
              f"({len(found[name])} bytes, {REPO} {TAG})")
        pinned = False
    elif pins[name] != digest:
        print(f"::error title=PawnIO module hash mismatch::{name}: expected {pins[name]}, got {digest}")
        sys.exit(1)
    else:
        print(f"{name} sha256 verified: {digest}")
output("pinned", "true" if pinned else "false")
