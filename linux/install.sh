#!/bin/sh
# FanControl Linux 安裝腳本
# 用法：sudo ./install.sh
#
# 會做的事：
#   1. 安裝程式到 /opt/fancontrol，建立 fancontrol 指令與應用程式選單捷徑
#   2. 安裝 root 小幫手與 polkit 規則（登入中的使用者啟動小幫手時不需要輸入密碼）
#   3. 開啟 thinkpad_acpi 的風扇控制（fan_control=1）、ec_sys 寫入支援，並設定開機載入 msr、ec_sys
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "請用 sudo 執行：sudo ./install.sh"
    exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"

PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
    echo "需要 Python 3，請先安裝 python3。"
    exit 1
fi

# 發佈檔（FanControl-Linux.tar.gz）內附合併好的單一 fancontrol.py；
# 從原始碼（git）安裝時，先用 tools/build_single.py 合併 src/fancontrol/
SRC="$HERE/fancontrol.py"
if [ -f "$HERE/../tools/build_single.py" ] && [ -d "$HERE/../src/fancontrol" ]; then
    SRC="$(mktemp -d)/fancontrol.py"
    "$PY" "$HERE/../tools/build_single.py" "$SRC" >/dev/null
fi
if [ ! -f "$SRC" ]; then
    echo "找不到 fancontrol.py（請在解壓縮後的資料夾中執行）"
    exit 1
fi
if ! "$PY" -c "import tkinter" 2>/dev/null; then
    echo "缺少 Tkinter，請先安裝後再執行本腳本："
    echo "  Debian／Ubuntu／Mint：sudo apt install python3-tk"
    echo "  Fedora：               sudo dnf install python3-tkinter"
    echo "  Arch／Manjaro：        sudo pacman -S tk"
    echo "  openSUSE：             sudo zypper install python3-tk"
    exit 1
fi

echo "▶ 安裝通知列圖示需要的套件（AppIndicator，可選）"
if command -v apt-get >/dev/null 2>&1; then
    TRAY_PKGS="python3-gi gir1.2-ayatanaappindicator3-0.1 libnotify-bin"
    apt-get install -y $TRAY_PKGS >/dev/null 2>&1 || TRAY_FAIL=1
elif command -v dnf >/dev/null 2>&1; then
    TRAY_PKGS="python3-gobject libayatana-appindicator-gtk3 libnotify"
    dnf install -y $TRAY_PKGS >/dev/null 2>&1 || TRAY_FAIL=1
elif command -v pacman >/dev/null 2>&1; then
    TRAY_PKGS="python-gobject libayatana-appindicator libnotify"
    pacman -S --needed --noconfirm $TRAY_PKGS >/dev/null 2>&1 || TRAY_FAIL=1
elif command -v zypper >/dev/null 2>&1; then
    TRAY_PKGS="python3-gobject typelib-1_0-AyatanaAppIndicator3-0_1 libnotify-tools"
    zypper --non-interactive install $TRAY_PKGS >/dev/null 2>&1 || TRAY_FAIL=1
else
    TRAY_PKGS=""
    TRAY_FAIL=1
fi
if [ "${TRAY_FAIL:-0}" = 1 ]; then
    echo "  ⚠ 無法自動安裝（${TRAY_PKGS:-未知的套件管理工具}）。不影響其他功能，只是不會顯示通知列圖示。"
fi

echo "▶ 安裝程式到 /opt/fancontrol"
install -d -m 755 /opt/fancontrol
install -m 644 "$SRC" /opt/fancontrol/fancontrol.py

echo "▶ 建立 fancontrol 指令與 root 小幫手"
install -d -m 755 /usr/local/bin /usr/local/libexec
cat > /usr/local/bin/fancontrol <<EOF
#!/bin/sh
exec "$PY" /opt/fancontrol/fancontrol.py "\$@"
EOF
chmod 755 /usr/local/bin/fancontrol
cat > /usr/local/libexec/fancontrol-helper <<EOF
#!/bin/sh
# FanControl 的 root 小幫手：只接受白名單內的硬體操作（風扇、溫度、電池資料頁、CPU 設定）
exec "$PY" /opt/fancontrol/fancontrol.py --helper "\$@"
EOF
chmod 755 /usr/local/libexec/fancontrol-helper

echo "▶ 安裝 polkit 規則"
install -d -m 755 /usr/share/polkit-1/actions
cat > /usr/share/polkit-1/actions/io.github.fancontrol.helper.policy <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC "-//freedesktop//DTD PolicyKit Policy Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/PolicyKit/1/policyconfig.dtd">
<policyconfig>
  <action id="io.github.fancontrol.helper">
    <description>Run the FanControl hardware helper</description>
    <message>FanControl 需要 root 權限來控制 ThinkPad 風扇與 CPU 設定</message>
    <defaults>
      <allow_any>auth_admin</allow_any>
      <allow_inactive>auth_admin</allow_inactive>
      <allow_active>yes</allow_active>
    </defaults>
    <annotate key="org.freedesktop.policykit.exec.path">/usr/local/libexec/fancontrol-helper</annotate>
  </action>
</policyconfig>
EOF

echo "▶ 建立應用程式選單捷徑"
install -d -m 755 /usr/share/applications
cat > /usr/share/applications/fancontrol.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=FanControl
Comment=ThinkPad 風扇控制與系統監控
Exec=/usr/local/bin/fancontrol
Icon=utilities-system-monitor
Categories=System;Monitor;
Terminal=false
EOF

echo "▶ 設定核心模組（thinkpad_acpi fan_control=1、ec_sys write_support=1、開機載入 msr／ec_sys）"
install -d -m 755 /etc/modprobe.d /etc/modules-load.d
cat > /etc/modprobe.d/fancontrol.conf <<'EOF'
# FanControl：允許控制 ThinkPad 風扇，並允許經由 ec_sys 讀寫 EC（電池溫度）
options thinkpad_acpi fan_control=1
options ec_sys write_support=1
EOF
cat > /etc/modules-load.d/fancontrol.conf <<'EOF'
# FanControl：CPU 功率上限／倍頻（msr）、電池溫度（ec_sys）
msr
ec_sys
EOF

# 盡量立即生效（失敗的話重新開機後就會生效）
modprobe msr 2>/dev/null || true
modprobe ec_sys write_support=1 2>/dev/null || true
NEED_REBOOT=0
if ! grep -q "commands:" /proc/acpi/ibm/fan 2>/dev/null; then
    if modprobe -r thinkpad_acpi 2>/dev/null && modprobe thinkpad_acpi 2>/dev/null \
            && grep -q "commands:" /proc/acpi/ibm/fan 2>/dev/null; then
        echo "  thinkpad_acpi 已重新載入，風扇控制已啟用"
    else
        NEED_REBOOT=1
    fi
fi
if [ -r /sys/module/ec_sys/parameters/write_support ] && \
        ! grep -qi "^y" /sys/module/ec_sys/parameters/write_support; then
    NEED_REBOOT=1
fi

echo
echo "✔ 安裝完成。從應用程式選單開啟「FanControl」，或在終端機執行：fancontrol"
if [ "$NEED_REBOOT" = 1 ]; then
    echo "⚠ 部分核心設定要重新開機後才會生效（風扇控制／電池溫度）。"
fi
if command -v mokutil >/dev/null 2>&1 && mokutil --sb-state 2>/dev/null | grep -qi enabled; then
    echo "ℹ 偵測到 Secure Boot 已啟用：核心 lockdown 會禁止存取 CPU MSR 與 ec_sys 寫入，"
    echo "  CPU 功率上限、Turbo 倍頻與電池溫度可能無法使用；風扇控制不受影響。"
fi
