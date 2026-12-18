#!/usr/bin/env python3
"""把 src/fancontrol/ 套件合併成單一個 fancontrol.py（發佈用）。

用法：python tools/build_single.py [輸出檔，預設 build/fancontrol.py]

為什麼需要：Windows exe（PyInstaller）、Linux 安裝腳本與自動更新都以「單一個 fancontrol.py」
為單位；v1.14.0 起的自動更新也只會取代這一個檔案，所以發佈版必須維持單一檔案。

做法：
  1. 依模組之間的 `from .xxx import ...` 排出相依順序（被依賴的在前）。
  2. 移除這些套件內的 import；所有標準函式庫的 import 集中放在檔案開頭。
  3. 檢查各模組的頂層名稱沒有重複（否則合併後會互相覆蓋）。
  4. 把 IS_SINGLE_FILE 設為 True（只有發佈版才會自動更新），並在結尾呼叫 main()。
"""
import ast
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "src", "fancontrol")
REL_IMPORT = re.compile(r"^from \.(\w+) import .+$")
STD_IMPORT = re.compile(r"^(import \S+( as \w+)?|from (?!\.)\S+ import .+)$")


def load_modules():
    mods = {}
    for f in sorted(os.listdir(PKG)):
        if f.endswith(".py") and not f.startswith("__"):
            with open(os.path.join(PKG, f), encoding="utf-8") as fh:
                mods[f[:-3]] = fh.read()
    return mods


def split_module(src):
    """回傳 (docstring, 標準庫 import 列表, 相依模組集合, 本體程式碼)。"""
    tree = ast.parse(src)
    lines = src.splitlines()
    doc = ast.get_docstring(tree) or ""
    body_start = 0
    std, deps = [], set()
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) \
                and node is tree.body[0]:
            body_start = node.end_lineno
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            line = "\n".join(lines[node.lineno - 1:node.end_lineno])
            m = REL_IMPORT.match(line)
            if m:
                deps.add(m.group(1))
            elif isinstance(node, ast.ImportFrom) and node.level:
                raise SystemExit(f"不支援的相對 import（請寫成單行）：{line}")
            else:
                std.append(line)
            body_start = node.end_lineno
            continue
        break
    body = "\n".join(lines[body_start:]).strip("\n")
    # 函式內不可以有套件內 import（合併後不存在該模組）
    for x in ast.walk(tree):
        if isinstance(x, ast.ImportFrom) and x.level and x.col_offset > 0:
            raise SystemExit(f"函式內不可使用相對 import（第 {x.lineno} 行）")
    return doc, std, deps, body


def top_names(src):
    names = set()
    for n in ast.parse(src).body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            names |= {x.id for t in n.targets for x in ast.walk(t) if isinstance(x, ast.Name)}
    return names


def order(mods, deps):
    done, out = set(), []

    def visit(m, stack):
        if m in done:
            return
        if m in stack:
            raise SystemExit(f"模組循環相依：{' → '.join(stack + [m])}")
        for d in sorted(deps[m]):
            visit(d, stack + [m])
        done.add(m)
        out.append(m)
    for m in sorted(mods):
        visit(m, [])
    return out


def build(out_path):
    mods = load_modules()
    parts = {m: split_module(src) for m, src in mods.items()}
    deps = {m: p[2] for m, p in parts.items()}
    owner = {}
    for m, src in mods.items():
        for nm in top_names(src):
            if nm in owner and nm not in ("__all__",):
                raise SystemExit(f"頂層名稱重複：{nm}（{owner[nm]} 與 {m}），合併後會互相覆蓋")
            owner[nm] = m
    seq = order(mods, deps)
    std = []
    for m in seq:
        for line in parts[m][1]:
            if line not in std:
                std.append(line)
    plain = sorted(x for x in std if x.startswith("import "))
    froms = sorted(x for x in std if x.startswith("from "))
    with open(os.path.join(PKG, "__init__.py"), encoding="utf-8") as fh:
        pkg_doc = ast.get_docstring(ast.parse(fh.read())) or ""
    out = ["#!/usr/bin/env python3", "# -*- coding: utf-8 -*-",
           '"""' + pkg_doc + "\n\n此檔案由 tools/build_single.py 自動產生，請勿直接修改；"
           '原始碼在 src/fancontrol/。\n"""', ""] + plain + froms + [""]
    for m in seq:
        doc, _, _, body = parts[m]
        bar = "# " + "═" * 70
        summary = doc.strip().splitlines()[0] if doc.strip() else ""   # 多行說明只取第一行（註解必須單行）
        out += ["", "", bar, f"#  模組 {m}：{summary}", bar, body]
    out += ["", "", 'if __name__ == "__main__":', "    main()", ""]
    text = "\n".join(out)
    text, n = re.subn(r"^IS_SINGLE_FILE = False", "IS_SINGLE_FILE = True", text, flags=re.M)
    if n != 1:
        raise SystemExit("找不到 IS_SINGLE_FILE = False")
    if not re.search(r'^VERSION = "\d+\.\d+\.\d+"', text, re.M):
        raise SystemExit("找不到 VERSION 行（自動更新需要它來確認版本）")
    compile(text, out_path, "exec")                       # 語法檢查
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return seq, len(text.splitlines())


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):        # Windows 的管道預設不是 UTF-8，避免中文訊息出錯
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "fancontrol.py")
    seq, n = build(target)
    print(f"已產生 {target}（{n} 行）")
    print("模組順序：" + " → ".join(seq))
