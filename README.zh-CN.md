# MicPick Linux 接收端

[English](README.md)

> 当前版本：**v0.1.0**，变更见 [CHANGELOG.md](CHANGELOG.md)。

把 Android 手机当 Linux 桌面的**真实麦克风**用——蓝牙连接、全离线。这是
[MicPick](https://github.com/MahdiyDev/MicPick)（官方只有 Windows 版）的
**非官方** Linux 接收端：手机端用原版 MicPick APK 不动，PC 端按其公开的
[通信协议](https://github.com/MahdiyDev/MicPick/blob/main/protocol/PROTOCOL.md)
独立实现。

```
手机 (MicPick APK) ──蓝牙 RFCOMM──▶ 接收端 ──▶ pacat ──▶ null-sink ──▶ virtual-source ──▶ 应用
                                    (BlueZ Profile1)       MicPickSink  "MicPick Microphone"
```

![状态面板](docs/screenshots/panel.png)

> **ℹ️ 本项目由 AI 主导开发。** 人工仅参与了功能性测试，可能没有能力
> 处理 issue 或审阅 PR；开发与调试经验已沉淀在
> [docs/2026-12-10_porting-pitfalls.md](docs/2026-12-10_porting-pitfalls.md)。
> 遇到问题时，建议先 fork 本仓库、用你的 AI 助手协助排查，再考虑提 issue。

## 功能

- 系统级虚拟麦克风 **MicPick Microphone**：浏览器、Discord、OBS 等直接选用。
- **手机按钮联动系统快捷键**：手机点麦克风时转发一组可配置按键（默认
  `Ctrl+Super`），把任何支持热键的工具（如语音输入）变成“手机遥控”；
  设置里可开关、录制快捷键、选按住式/点按式。
- 手机麦克风 / 手机播放音频 / 混合立体声三种源，PCM 16–48 kHz。
- 托盘图标 + 状态面板：实时输入电平、收包/丢包、延迟与 RTT。
- 托盘菜单：远程启动/停止手机麦克风、监听到扬声器、暂停/恢复服务。
- 断线自动重连（同 session 顶替）；bluetoothd 重启后秒级自愈补注册。
- 多语言界面（简体中文、English），语言包外挂即插即用。
- 协议实现经上游官方 13 个测试向量字节级校验（向量首次跑测试时按需拉取）。

## 环境要求

- **实测环境**：Debian 13 (trixie) / GNOME 48 / Wayland / PipeWire 1.4。
- 理论可用：任意带 BlueZ 5、PipeWire 或 PulseAudio、托盘
  （AppIndicator/KStatusNotifierItem）和经典蓝牙适配器的 Linux 桌面。
- Python 3.11+ 与 PyGObject（`python3-gi`）、
  `gir1.2-ayatanaappindicator3-0.1`、`pulseaudio-utils`。无 pip 依赖。
- GNOME 需启用 AppIndicator 扩展（Ubuntu 预装；原版 GNOME 需安装
  `gnome-shell-extension-appindicator`）。
- 手机：Android 8+，装官方 MicPick APK。

## 安装 / 卸载

```bash
git clone https://github.com/<you>/micpick-linux.git
cd micpick-linux
./install.sh      # 用户级安装：systemd 服务 + 图标 + 启动器入口
./uninstall.sh    # 卸载
```

## 使用

1. 手机与电脑蓝牙配对（一次性，GNOME 设置 → 蓝牙）。
2. 手机 MicPick app：**Connect** → **Start mic**。
3. 应用里选输入设备 **MicPick Microphone**。

托盘图标：彩色 logo = 已连接，灰色 = 待连接。右键菜单可打开状态面板
（状态、格式、收包/丢包、延迟、实时电平）、启停服务；"停止服务"只暂停
接收（GUI 保留），真正退出在"退出 MicPick"。面板上齿轮按钮打开设置
（快捷键联动 + 界面语言）；新增语言 = 往 `i18n/` 丢一个 json。

## 更新

设置窗口底部可检查新版本；发现新版本后可一键更新。更新要求当前是
git 仓库且工作区干净，会执行 `git pull --ff-only` 并重启服务
（手机麦克风会短暂断开）。

手动更新：

```bash
git pull
systemctl --user restart micpick-receiver
```

## 文档

- [移植踩坑实录](docs/2026-12-10_porting-pitfalls.md)——BlueZ
  `RegisterProfile` 的 uint16 通道号坑、配对 agent、bluetoothd 重启处理、
  PipeWire `module-pipe-source` 的坑、Wayland 置顶/定位限制等。
- [手机按钮热键桥接](docs/2026-12-14_mobile-button-hotkey-bridge.md)——
  为何不能借 ydotool（voxtype 会过滤注入设备）、uinput 自建设计、
  卡键兜底，以及 GNOME 自定义快捷键的加载时机坑。

## 常见问题

**手机按键在目标软件里没反应（如 voxtype、keyd）。**
热键桥接通过运行时新建的 uinput 键盘（`MicPick Virtual Keyboard`，
`root:input 0660`）注入按键。直接读 `/dev/input` 的工具要求运行用户属于
`input` 组才能打开它——物理键盘通常没事，因为登录会话给了它们 ACL，
而运行时新建的虚拟设备拿不到。把自己加入组并**彻底注销重登**（只重启
服务不够，旧会话的组不会更新）：

```bash
sudo usermod -aG input "$USER"
```

之后用 `voxtype doctor`（"Input: N of N input devices readable"）或
`test -r /dev/input/event*` 验证。走合成器全局快捷键（GNOME/KDE）的
工具不受影响。排查细节和免重登的临时做法见
[热键桥接笔记](docs/2026-12-14_mobile-button-hotkey-bridge.md)。

**声音来得很晚、一段一段，说完还要拖约两倍时间才结束。**
手机只有一个 2.4 GHz 射频同时服务 Wi-Fi 和经典蓝牙。手机连在拥挤的
2.4G 网络上时，蓝牙数据流会掉到 48 kHz 单声道 PCM 所需的约 96 KB/s
以下，音频一阵一阵到达、收尾很慢。推流时把手机连到 5 GHz Wi-Fi，或
临时关掉手机 Wi-Fi 即可；这是手机侧射频共用，与接收端、PipeWire 和
电脑网络无关。

## 测试

```bash
python3 test_protocol.py
```

对上游全部 13 个官方向量做解码 + 字节级重编码校验，外加乱码重同步与
分片解析测试（向量首次运行时自动下载）。

## 已知限制

- 仅 PCM16；协商时会拒绝 OPUS（手机自动回落 PCM）。
- 无 Windows 版的语音处理（隆隆声滤波/增益），为直通。
- 接收端按协议 Phase 2 语义实现：只做统计，无抖动缓冲/PLC（内部有界
  队列积压时丢最老）。
- 快捷键联动（按住式）：手机推流期间组合键保持按下，请避免同时敲物理
  键盘；漏释放由最长按住时长兜底（默认 120 秒）。

## 许可与致谢

本项目代码以 [MIT License](LICENSE) 发布。它是按 MicPick 公开协议文档
的独立实现，不包含上游代码（上游仓库无许可证，因此测试向量改为运行时
拉取而非随仓库分发，图标为本项目原创绘制）。MicPick 名称与商标归其所有
者；本项目非官方、与原作者无关联。
