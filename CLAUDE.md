# MicPick Linux 接收端 — 项目指令

把 Android 手机（原版 MicPick APK）当 Linux 桌面麦克风用：手机经蓝牙
RFCOMM 推 PCM16，接收端经 `pacat` 写入 PipeWire 虚拟麦克风
`MicPick Microphone`。协议由上游公开文档独立实现。

```
phone (MicPick APK) ──RFCOMM──▶ receiver ──pacat──▶ MicPickSink ──▶ output.MicPick ──▶ 应用
                                  (BlueZ Profile1)
```

## 文件结构

| 文件 | 职责 |
|---|---|
| `micpick_receiver.py` | 主程序：协议编解码、BlueZ `ProfileManager1`、音频管道、托盘启动、`--version` |
| `micpick_gui.py` | 托盘菜单、状态面板、独立设置窗口 |
| `micpick_hotkey.py` | 手机按钮 → 系统快捷键桥接（uinput 虚拟键盘） |
| `micpick_update.py` | 检查更新与一键更新（`git pull --ff-only` + 重启服务） |
| `micpick_version.py` | 版本号单一真相源 |
| `i18n.py`、`i18n/*.json` | 外挂语言包（`en`、`zh_CN`） |
| `test_protocol.py` | 上游 13 个官方向量的解码/重编码校验 |
| `install.sh` / `uninstall.sh` | 用户级安装：systemd 服务、图标、启动器 |
| `docs/` | 踩坑实录、发布流程 |

服务直接运行源码目录（`ExecStart=.../micpick_receiver.py`），**改完代码必须重启服务**：

```bash
systemctl --user restart micpick-receiver
journalctl --user -u micpick-receiver -f
```

## 常用命令

```bash
python3 micpick_receiver.py --version   # 当前版本
python3 test_protocol.py                # 协议回归（首次运行会拉取向量）
python3 -m py_compile micpick_*.py i18n.py
./install.sh / ./uninstall.sh
```

## 红线（违反必踩坑）

1. **版本号只改 `micpick_version.py`**。协议 `app_version`、面板标题、设置窗口、`--version` 全部引用它，禁止手写副本。
2. **虚拟键盘设备名不能含 `dotool` / `wtype` / `xdotool`**。voxtype 的热键实现会跳过名字命中这些子串的注入设备（issue #445），用 `ydotool` 注入将完全无效。设备名固定 `MicPick Virtual Keyboard`，自建 uinput，不依赖 ydotool。详见 `docs/2026-12-14_mobile-button-hotkey-bridge.md`。
3. **按键释放必须覆盖所有路径**：手机停止推流、断线、`_teardown`、暂停服务、进程退出、最长按住超时。新增任何会中断流的路径都要调 `hotkey.on_disconnect()` 或 `shutdown()`，否则修饰键卡住。
4. **i18n 键必须中英同步**。新增文案同时加到 `i18n/en.json` 和 `i18n/zh_CN.json`，键集合保持一致；缺失键回落英文。
5. **改协议帧/编解码后跑 `python3 test_protocol.py`**，13 个官方向量必须全部字节一致。
6. **Wayland 窗口置前用 hide + `GLib.idle_add(show_all)`**，不要依赖 `present()` 强 raise；desktop 文件的 `StartupWMClass` 与 `GLib.set_prgname` 必须一致，否则 dock 图标错乱。
7. **一键更新只允许 `git pull --ff-only`**，工作区不干净或非 git 仓库时拒绝；拉取失败绝不重启服务。
8. **配置只写 `~/.config/micpick/config.json`**：`lang`（i18n）、`hotkey_bridge`（快捷键桥接）、`start_minimized`（启动最小化）。不要再引入第二个配置文件。
9. **提交信息用 Conventional Commits**（`feat` / `fix` / `docs` / `refactor` / `test` / `chore`），按功能点分次提交；提交信息不得提及 AI 助手。

## 协议与音频要点

- 帧格式：`MP` + version + type + u16 len + payload + crc32；只支持 PCM16，OPUS 协商时拒绝。
- 音频链路：`pacat` 喂 `MicPickSink`（null-sink），再经 `module-remap-source` 暴露为 `output.MicPick`。改音频路径先读 `docs/2026-12-10_porting-pitfalls.md`。
- 快捷键桥接只在含麦克风的源触发（`source ∈ {0, 3}`），手机播放音频（`2`）不触发。

## 版本与发布

- 单一版本源：`micpick_version.py`。
- 变更记录：`CHANGELOG.md`（Keep a Changelog 中文格式），日常改动记在 `Unreleased`。
- 发布步骤与 tag 规则：`docs/releasing.md`（改版本 → 更新 CHANGELOG → 提交 → `git tag -a vX.Y.Z` → 推送）。

## 验证清单（开发收尾）

1. `python3 -m py_compile micpick_receiver.py micpick_gui.py micpick_hotkey.py micpick_update.py micpick_version.py i18n.py`
2. `python3 test_protocol.py`
3. `systemctl --user restart micpick-receiver`，日志无 Traceback，托盘正常。
4. GUI 改动：用假托盘/假接收端构造 `TrayGUI` 冒烟（见 `docs/2026-12-14_mobile-button-hotkey-bridge.md` 的测试写法），确认设置窗口、语言切换、版本显示。
5. 改动快捷键桥接：启用后确认 `voxtype status`（或目标软件）能被手机事件触发，且停止/断线后按键释放。

## 文档索引

- `docs/2026-12-10_porting-pitfalls.md` — BlueZ、PipeWire、Wayland 移植坑
- `docs/2026-12-14_mobile-button-hotkey-bridge.md` — 快捷键桥接设计、uinput、卡键兜底、GNOME 快捷键加载时机
- `docs/releasing.md` — 版本规则与发布流程
- `CHANGELOG.md` — 变更记录