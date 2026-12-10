#!/usr/bin/env bash
# MicPick Linux receiver — user-level installer (no root needed).
# Installs: systemd user service, tray icons, desktop launcher entry.
set -euo pipefail
cd "$(dirname "$0")"
cd "$(dirname "$0")"

fail() { echo "缺少依赖: $1" >&2; exit 1; }

command -v python3 >/dev/null || fail "python3"
python3 -c "import gi" 2>/dev/null || fail "python3-gi (PyGObject, GNOME 桌面一般自带)"
python3 -c "import gi; gi.require_version('AyatanaAppIndicator3','0.1')" 2>/dev/null \
    || echo "提示: gir1.2-ayatanaappindicator3-0.1 未安装，托盘图标将不可用（apt 安装该包）"
command -v pactl >/dev/null || fail "pulseaudio-utils (pactl/pacat)"
command -v bluetoothctl >/dev/null || fail "bluez"

# 1) systemd 用户服务
mkdir -p ~/.config/systemd/user
cp micpick-receiver.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now micpick-receiver

# 2) 图标
mkdir -p ~/.local/share/icons/hicolor/256x256/apps
cp assets/micpick.png assets/micpick-idle.png ~/.local/share/icons/hicolor/256x256/apps/
gtk-update-icon-cache -f ~/.local/share/icons/hicolor 2>/dev/null || true

# 3) 启动器入口
mkdir -p ~/.local/share/applications
cp micpick.desktop.in ~/.local/share/applications/micpick.desktop
update-desktop-database ~/.local/share/applications 2>/dev/null || true

echo
echo "安装完成。托盘图标应已出现（若顶栏没有，请检查 AppIndicator 扩展）。"
echo "手机操作：与电脑蓝牙配对 → MicPick app → Connect → Start mic。"
echo "卸载: ./uninstall.sh"
