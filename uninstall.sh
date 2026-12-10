#!/usr/bin/env bash
# MicPick Linux receiver — 卸载（用户级，不动系统包）
set -euo pipefail
systemctl --user disable --now micpick-receiver 2>/dev/null || true
rm -f ~/.config/systemd/user/micpick-receiver.service
systemctl --user daemon-reload
rm -f ~/.local/share/applications/micpick.desktop
rm -f ~/.local/share/icons/hicolor/256x256/apps/micpick.png \
      ~/.local/share/icons/hicolor/256x256/apps/micpick-idle.png
gtk-update-icon-cache -f ~/.local/share/icons/hicolor 2>/dev/null || true
update-desktop-database ~/.local/share/applications 2>/dev/null || true
echo "已卸载（pactl 里的 MicPick 音频模块会随服务退出自动清理）。"
