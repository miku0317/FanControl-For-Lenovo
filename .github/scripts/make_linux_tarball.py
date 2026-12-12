"""產生 Linux 版發佈檔 FanControl-Linux.tar.gz。

用法：python make_linux_tarball.py build/fancontrol.py（tools/build_single.py 產生的單一檔案）
在 Windows 打包機上執行，因此明確設定檔案權限（腳本 755），並把換行轉成 LF。
v1.14.0 起的自動更新會從這個壓縮檔取出 FanControl-Linux/fancontrol.py，路徑不可變更。
"""
import io
import os
import sys
import tarfile
import time

SINGLE = sys.argv[1] if len(sys.argv) > 1 else "build/fancontrol.py"
FILES = [(SINGLE, 0o755), ("linux/install.sh", 0o755), ("linux/uninstall.sh", 0o755),
         ("README.md", 0o644), ("CHANGELOG.md", 0o644)]

with tarfile.open("FanControl-Linux.tar.gz", "w:gz") as tar:
    for path, mode in FILES:
        with open(path, "rb") as f:
            data = f.read()
        if path.endswith((".sh", ".py")):
            data = data.replace(b"\r\n", b"\n")
        info = tarfile.TarInfo("FanControl-Linux/" + os.path.basename(path))
        info.size, info.mode, info.mtime = len(data), mode, int(time.time())
        tar.addfile(info, io.BytesIO(data))
        print(f"  {info.name}  {oct(mode)}  {len(data)} bytes")
print("已產生 FanControl-Linux.tar.gz")
