#!/usr/bin/env python3
"""FanControl 開發用啟動程式（python fancontrol.py、run.bat）。

原始碼在 src/fancontrol/。發佈版（Windows exe、Linux 安裝檔、自動更新）使用由
tools/build_single.py 合併而成的單一 fancontrol.py，功能完全相同。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from fancontrol.app import main  # noqa: E402

if __name__ == "__main__":
    main()
