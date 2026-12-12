"""機型偵測（SMBIOS：Windows 登錄檔、Linux /sys/class/dmi）。"""

from .platform import IS_LINUX, IS_WIN, _read


# ════════════════════════════════════════════════════════════════════
#  機型偵測（SMBIOS，透過登錄檔）
# ════════════════════════════════════════════════════════════════════
def detect_model():
    info = {"maker": "", "product": "", "version": "", "family": ""}
    if IS_LINUX:
        for key, name in (("maker", "sys_vendor"), ("product", "product_name"),
                          ("version", "product_version"), ("family", "product_family")):
            info[key] = _read(f"/sys/class/dmi/id/{name}", "") or ""
        return info
    if not IS_WIN:
        return info
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\BIOS") as k:
            for key, name in (("maker", "SystemManufacturer"), ("product", "SystemProductName"),
                              ("version", "SystemVersion"), ("family", "SystemFamily")):
                try:
                    info[key] = str(winreg.QueryValueEx(k, name)[0]).strip()
                except OSError:
                    pass
    except OSError:
        pass
    return info


def model_name(info):
    """Lenovo 把機型名稱（如 ThinkPad T430）放在 SystemVersion，型號代碼放在 SystemProductName。"""
    maker = info.get("maker", "")
    if "lenovo" in maker.lower():
        for key in ("version", "family"):
            v = info.get(key, "")
            if v and v.lower() not in ("lenovo", "none", "default string"):
                return v
        return f"Lenovo {info.get('product', '')}".strip()
    name = f"{maker} {info.get('product', '')}".strip()
    return name or "未知機型"


def is_thinkpad(info):
    text = " ".join(info.get(k, "") for k in ("version", "family", "product")).lower()
    return "thinkpad" in text
