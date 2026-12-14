# Changelog

本项目遵循[语义化版本](https://semver.org/lang/zh-CN/)，格式参考
[Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。
版本号在 `micpick_version.py` 中维护，发布流程见
[docs/releasing.md](docs/releasing.md)。

## [Unreleased]

### 文档

- 双语 README 增补「常见问题」：热键桥接对自行读取 `evdev` 的目标软件
  （voxtype、keyd 等）要求当前会话在 `input` 组，附排查命令与免重登做法。
- 热键桥接文档补充权限坑位：运行时新建的虚拟键盘没有会话 ACL，物理键盘
  正常会掩盖问题，`Groups:` 与 `Gid:` 的区别及验证方式。
- 双语 README 与移植踩坑实录补充：手机 Wi-Fi 工作在 2.4 GHz 时会与经典
  蓝牙共用射频，48 kHz 音频流的到达速率可跌到 96 KB/s 以下，表现为音频
  延迟、断续、尾部拖长；改用 5 GHz 或关闭手机 Wi-Fi 可恢复。

## [0.1.0] - 2026-12-14

首个正式版本。

### 新增

- 蓝牙 RFCOMM 接收端（BlueZ `ProfileManager1`）：手机端原版 MicPick APK
  无需修改，PCM16 音频经 `pacat` 写入 PipeWire 虚拟麦克风
  **MicPick Microphone**。
- 托盘 GUI 与状态面板：连接状态、音频格式、收包/丢包、延迟/RTT、
  实时电平、监听与启停控制。
- 手机按钮 → 系统快捷键桥接：手机点麦克风时经 uinput 虚拟键盘转发可配置
  按键（默认 `Ctrl+Super`），支持按住式/点按式，断线、暂停、退出与超时
  均会释放按键，避免修饰键卡住。
- 独立设置窗口：快捷键录制、模式、最长按住时长、启动时最小化、
  界面语言；改动即时生效并持久化。
- 设置窗口内检查更新与一键更新：比较远端 tag，工作区干净时执行
  `git pull --ff-only` 并重启服务。
- 多语言 UI（English / 简体中文），语言包外挂即插即用。
- 断线自动重连（同 session 顶替）；bluetoothd 重启后自动补注册。

### 修复

- 设置窗口补 `app_id` 与 `StartupWMClass`，修复 dock 图标关联。

### 文档

- 移植踩坑实录、手机按钮热键桥接说明、双语 README。
- 协议实现通过上游 13 个官方测试向量的字节级校验（运行时拉取向量）。

### 其他

- 以 MIT 许可发布；不包含上游代码，名称与商标归其所有者。