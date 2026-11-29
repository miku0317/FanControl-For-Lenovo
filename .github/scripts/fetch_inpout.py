"""從 Highrez 官方網站下載 InpOut32/64，取出 inpoutx64.dll 並驗證 SHA-256。

* 期望的雜湊值記錄在 .github/inpoutx64.sha256。
* 該檔案不存在時：照常輸出 DLL，但標記 pinned=false（工作流程不會發佈 Release），
  並在 Actions 的註記中顯示雜湊值，供人工確認後寫入。
* 雜湊值不符時：直接失敗。
"""
import hashlib
import io
import os
import sys
import urllib.request
import zipfile

URL = "https://www.highrez.co.uk/scripts/download.asp?package=InpOutBinaries"
PIN_FILE = os.path.join(".github", "inpoutx64.sha256")


def output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (FanControl build)"})
with urllib.request.urlopen(req, timeout=60) as r:
    data = r.read()
zf = zipfile.ZipFile(io.BytesIO(data))
names = zf.namelist()
print("InpOutBinaries.zip contents:", names)

dll = [n for n in names if n.lower().endswith("inpoutx64.dll")]
if len(dll) != 1:
    print(f"::error::Expected exactly one inpoutx64.dll in the package, found {dll}")
    sys.exit(1)
blob = zf.read(dll[0])
with open("inpoutx64.dll", "wb") as f:
    f.write(blob)

docs = [n for n in names if n.lower().endswith(".txt") and ("readme" in n.lower() or "licen" in n.lower())]
if docs:
    with open("InpOut-ReadMe.txt", "wb") as f:
        for n in docs:
            f.write(zf.read(n) + b"\r\n")

digest = hashlib.sha256(blob).hexdigest()
output("sha256", digest)
pinned = None
if os.path.exists(PIN_FILE):
    with open(PIN_FILE, encoding="utf-8") as f:
        pinned = f.read().split()[0].lower()

if pinned is None:
    print(f"::notice title=InpOut not pinned::inpoutx64.dll sha256={digest} size={len(blob)} "
          f"zip_sha256={hashlib.sha256(data).hexdigest()} (release skipped until pinned)")
    output("pinned", "false")
elif pinned != digest:
    print(f"::error title=InpOut hash mismatch::expected {pinned}, got {digest}")
    sys.exit(1)
else:
    print(f"inpoutx64.dll sha256 verified: {digest}")
    output("pinned", "true")
