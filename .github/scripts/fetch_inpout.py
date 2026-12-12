"""取得 InpOut32/64 的 inpoutx64.dll 並驗證 SHA-256。

* 來源一：Highrez 官方網站（失敗會重試 3 次）。
* 來源二（備援）：本專案上一版 GitHub Release 的 FanControl.zip 中的 inpoutx64.dll。
  只有在已記錄檢查碼時才會使用，而且檔案必須與記錄的檢查碼完全一致，因此不會降低安全性；
  用途是避免 Highrez 網站暫時無法連線時整個發佈流程失敗。
* 期望的雜湊值記錄在 .github/inpoutx64.sha256。
  - 該檔案不存在時：照常輸出 DLL，但標記 pinned=false（工作流程不會發佈 Release），
    並在 Actions 的註記中顯示雜湊值，供人工確認後寫入。
  - 雜湊值不符時：直接失敗。
"""
import hashlib
import io
import os
import sys
import time
import urllib.request
import zipfile

URL = "https://www.highrez.co.uk/scripts/download.asp?package=InpOutBinaries"
PIN_FILE = os.path.join(".github", "inpoutx64.sha256")
REPO = os.environ.get("GITHUB_REPOSITORY", "miku0317/FanControl-For-Lenovo")
FALLBACK_URL = f"https://github.com/{REPO}/releases/latest/download/FanControl.zip"


def output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def download(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (FanControl build)"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            print(f"::warning title=Download failed::{url}（第 {i + 1} 次）：{e}")
            time.sleep(5 * (i + 1))
    raise last


def extract(data, label):
    """從 zip 取出 inpoutx64.dll 與說明檔。回傳 (dll 內容, 說明檔內容或 None)。"""
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = zf.namelist()
    print(f"{label} contents:", names)
    dll = [n for n in names if n.lower().endswith("inpoutx64.dll")]
    if len(dll) != 1:
        raise ValueError(f"預期只有一個 inpoutx64.dll，找到 {dll}")
    docs = [n for n in names if n.lower().endswith(".txt")
            and ("readme" in n.lower() or "licen" in n.lower() or "inpout" in n.lower())]
    readme = b"\r\n".join(zf.read(n) for n in docs) if docs else None
    return zf.read(dll[0]), readme


pinned = None
if os.path.exists(PIN_FILE):
    with open(PIN_FILE, encoding="utf-8") as f:
        pinned = f.read().split()[0].lower()

blob = readme = None
source = None
try:
    data = download(URL)
    blob, readme = extract(data, "InpOutBinaries.zip")
    source = "Highrez"
except Exception as e:  # noqa: BLE001
    print(f"::warning title=Highrez unavailable::無法從 Highrez 取得 InpOut：{e}")
    if pinned is None:
        print("::error title=InpOut::Highrez 無法使用，且尚未記錄檢查碼，不能使用備援來源")
        sys.exit(1)
    try:
        blob, readme = extract(download(FALLBACK_URL), "上一版 FanControl.zip")
        source = "上一版 GitHub Release（備援）"
    except Exception as e2:  # noqa: BLE001
        print(f"::error title=InpOut::備援來源也失敗：{e2}")
        sys.exit(1)

with open("inpoutx64.dll", "wb") as f:
    f.write(blob)
if readme:
    with open("InpOut-ReadMe.txt", "wb") as f:
        f.write(readme)

digest = hashlib.sha256(blob).hexdigest()
output("sha256", digest)
if pinned is None:
    print(f"::notice title=InpOut not pinned::inpoutx64.dll sha256={digest} size={len(blob)} "
          f"(release skipped until pinned)")
    output("pinned", "false")
elif pinned != digest:
    print(f"::error title=InpOut hash mismatch::來源 {source}：expected {pinned}, got {digest}")
    sys.exit(1)
else:
    print(f"inpoutx64.dll sha256 verified ({source}): {digest}")
    if source != "Highrez":
        print(f"::notice title=InpOut source::Highrez 無法連線，改用{source}，檢查碼已驗證一致")
    output("pinned", "true")
