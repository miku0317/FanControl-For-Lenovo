#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
發佈新版本：更新版本號 → 寫入 CHANGELOG → git commit → 建立標籤 → 推送到 GitHub

用法
  python release.py patch  "修正 xxx"               1.1.0 → 1.1.1
  python release.py minor  "新增 xxx" "改善 yyy"    1.1.0 → 1.2.0
  python release.py major  "大改版"                 1.1.0 → 2.0.0
  python release.py 1.4.2  "指定版本號"
  加上 --no-push 只在本機 commit 與建立標籤，不推送。

工作資料夾裡尚未 commit 的修改會一起包進這次的發佈 commit。
"""
import datetime
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
MAIN = os.path.join(ROOT, "src", "fancontrol", "version.py")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
VERSION_RE = re.compile(r'^VERSION = "(\d+)\.(\d+)\.(\d+)"', re.M)


def git(*args, check=True):
    r = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True)
    if check and r.returncode != 0:
        sys.exit(f"git {' '.join(args)} 失敗：\n{r.stderr.strip()}")
    return r.stdout.strip()


def main():
    for stream in (sys.stdout, sys.stderr):        # Windows 的管道預設不是 UTF-8，避免中文訊息出錯
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = [a for a in sys.argv[1:] if a != "--no-push"]
    push = "--no-push" not in sys.argv
    if len(args) < 2:
        sys.exit(__doc__)
    bump, notes = args[0], args[1:]

    src = open(MAIN, encoding="utf-8").read()
    m = VERSION_RE.search(src)
    if not m:
        sys.exit("在 src/fancontrol/version.py 找不到 VERSION")
    major, minor, patch = map(int, m.groups())
    old = f"{major}.{minor}.{patch}"
    if bump == "major":
        new = f"{major + 1}.0.0"
    elif bump == "minor":
        new = f"{major}.{minor + 1}.0"
    elif bump == "patch":
        new = f"{major}.{minor}.{patch + 1}"
    elif re.fullmatch(r"\d+\.\d+\.\d+", bump):
        new = bump
    else:
        sys.exit(f"無效的版本參數：{bump}")
    if tuple(map(int, new.split("."))) <= (major, minor, patch):
        sys.exit(f"新版本 {new} 必須大於目前的 {old}")
    if git("tag", "-l", f"v{new}"):
        sys.exit(f"標籤 v{new} 已存在")

    # 1. 版本號
    src = src[:m.start()] + f'VERSION = "{new}"' + src[m.end():]
    with open(MAIN, "w", encoding="utf-8", newline="") as f:
        f.write(src)

    # 2. CHANGELOG（插在第一個版本段落之前）
    today = datetime.date.today().isoformat()
    entry = f"## v{new} — {today}\n\n" + "".join(f"- {n}\n" for n in notes) + "\n"
    log = open(CHANGELOG, encoding="utf-8").read() if os.path.exists(CHANGELOG) else "# 更新紀錄\n\n"
    i = log.find("\n## ")
    log = log + entry if i < 0 else log[:i + 1] + entry + log[i + 1:]
    with open(CHANGELOG, "w", encoding="utf-8", newline="") as f:
        f.write(log)

    # 3. commit + 標籤
    git("add", "-A")
    msg = f"Release v{new}\n\n" + "\n".join(f"- {n}" for n in notes)
    git("commit", "-m", msg)
    git("tag", "-a", f"v{new}", "-m", f"v{new}\n\n" + "\n".join(notes))
    print(f"✔ v{old} → v{new}，已 commit 並建立標籤 v{new}")

    # 4. 推送
    if not push:
        print("（--no-push：未推送）")
        return
    if not git("remote", check=False):
        print("⚠ 尚未設定 git remote，未推送。設定方式：git remote add origin <網址>")
        return
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    git("push", "-u", "origin", branch)
    git("push", "origin", f"v{new}")
    print(f"✔ 已推送 {branch} 與標籤 v{new}")


if __name__ == "__main__":
    main()
