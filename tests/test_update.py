import hashlib
import io
import os
import tarfile

import pytest

from fancontrol import update

PREFIX = update.UPDATE_URL_PREFIX


def release(version="9.9.9", **assets):
    return {"tag": f"v{version}", "version": update.parse_version(version), "url": PREFIX,
            "notes": "", "assets": {k: PREFIX + k for k in assets},
            "digests": {k: hashlib.sha256(v).hexdigest() for k, v in assets.items()}}


def tarball(version):
    buf = io.BytesIO()
    data = f'VERSION = "{version}"\nprint("hi")\n'.encode()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("FanControl-Linux/fancontrol.py")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_parse_version_and_compare():
    assert update.parse_version("v1.10.0") > update.parse_version("1.9.9")
    assert update.parse_version("garbage") == (0, 0, 0)


def test_download_rejects_unofficial_url_and_missing_digest():
    with pytest.raises(OSError, match="官方"):
        update.download_verified("https://example.com/x", "0" * 64)
    with pytest.raises(OSError, match="檢查碼"):
        update.download_verified(PREFIX + "x", None)


def test_download_checks_sha256(monkeypatch):
    payload = b"FanControl"

    class Resp(io.BytesIO):
        headers = {"Content-Length": str(len(payload))}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: Resp(payload))
    good = hashlib.sha256(payload).hexdigest()
    assert update.download_verified(PREFIX + "x", good) == payload
    with pytest.raises(OSError, match="不符"):
        update.download_verified(PREFIX + "x", "0" * 64)


def test_install_py_update_replaces_file_and_keeps_mode(tmp_path, monkeypatch):
    tb = tarball("9.9.9")
    monkeypatch.setattr(update, "download_verified", lambda url, d, p=None: tb)
    target = tmp_path / "fancontrol.py"
    target.write_text('VERSION = "1.0.0"\n')
    os.chmod(target, 0o640)
    assert update.install_py_update(str(target), release(**{"FanControl-Linux.tar.gz": tb})) == "v9.9.9"
    assert 'VERSION = "9.9.9"' in target.read_text()
    if os.name != "nt":
        assert os.stat(target).st_mode & 0o777 == 0o640


def test_install_py_update_rejects_version_mismatch(tmp_path, monkeypatch):
    tb = tarball("1.2.3")
    monkeypatch.setattr(update, "download_verified", lambda url, d, p=None: tb)
    target = tmp_path / "fancontrol.py"
    target.write_text("original\n")
    with pytest.raises(OSError, match="版本"):
        update.install_py_update(str(target), release(**{"FanControl-Linux.tar.gz": tb}))
    assert target.read_text() == "original\n"


def test_install_exe_update_swaps_files(tmp_path, monkeypatch):
    exe = tmp_path / "FanControl.exe"
    exe.write_bytes(b"OLD")
    monkeypatch.setattr(update.sys, "executable", str(exe))
    monkeypatch.setattr(update, "download_verified", lambda url, d, p=None: b"NEW")
    update.install_exe_update(release(**{"FanControl.exe": b"NEW"}))
    assert exe.read_bytes() == b"NEW" and (tmp_path / "FanControl.exe.old").read_bytes() == b"OLD"


def test_helper_updater_refuses_downgrade(tmp_path, monkeypatch):
    target = tmp_path / "fancontrol.py"
    target.write_text("x")
    monkeypatch.setattr(update, "LINUX_INSTALL_PATH", str(target))
    monkeypatch.setattr(update, "fetch_latest_release", lambda: release(version="0.0.1"))
    with pytest.raises(ValueError, match="最新"):
        update.LinuxUpdater().install_update()


def test_package_mode_never_auto_updates():
    assert update.update_method() is None
