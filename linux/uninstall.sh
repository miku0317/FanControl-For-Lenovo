#!/bin/sh
# FanControl Linux 解除安裝：sudo ./uninstall.sh
set -e
if [ "$(id -u)" -ne 0 ]; then
    echo "請用 sudo 執行：sudo ./uninstall.sh"
    exit 1
fi
# 先把風扇交回 BIOS 自動控制
if [ -w /proc/acpi/ibm/fan ]; then
    echo "level auto" > /proc/acpi/ibm/fan 2>/dev/null || true
fi
rm -f /usr/local/bin/fancontrol /usr/local/libexec/fancontrol-helper \
      /usr/share/polkit-1/actions/io.github.fancontrol.helper.policy \
      /usr/share/applications/fancontrol.desktop \
      /etc/modprobe.d/fancontrol.conf /etc/modules-load.d/fancontrol.conf
rm -rf /opt/fancontrol
echo "✔ 已移除 FanControl。"
echo "  使用者的設定（~/.config/fancontrol）與自動啟動捷徑（~/.config/autostart/fancontrol.desktop）沒有刪除，"
echo "  不需要的話可自行刪除。核心模組設定會在重新開機後恢復原狀。"
