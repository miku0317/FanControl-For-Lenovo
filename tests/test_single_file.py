"""發佈用的單一 fancontrol.py（tools/build_single.py）必須能獨立執行，且 v1.14.0 的自動更新能辨識。"""
import importlib.util
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def single(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("single") / "fancontrol.py")
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "build_single.py"), out],
                   check=True, capture_output=True)
    return out


def test_has_version_line_for_old_updaters(single):
    from fancontrol.version import VERSION
    text = open(single, encoding="utf-8").read()
    # v1.14.0 的更新器檢查 f'VERSION = "{版本}"' 是否出現在檔案中
    assert f'VERSION = "{VERSION}"' in text
    assert re.search(r"^IS_SINGLE_FILE = True", text, re.M)
    assert "from ." not in text


def test_single_file_runs_standalone(single):
    pytest.importorskip("tkinter")
    spec = importlib.util.spec_from_file_location("fancontrol_single", single)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.IS_SINGLE_FILE and callable(mod.main) and callable(mod.helper_main)
    assert mod.validate_curve([[0, 1], [70, 5]]) == [[0, 1], [70, 5]]
    assert issubclass(mod.App, mod.CpuWindowMixin)


def test_release_script_finds_version():
    sys.path.insert(0, ROOT)
    import release
    text = open(release.MAIN, encoding="utf-8").read()
    assert release.VERSION_RE.search(text)
