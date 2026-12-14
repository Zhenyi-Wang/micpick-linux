# 手机按钮 → 系统快捷键桥接（2026-12-14）

## 需求

手机点 MicPick 麦克风按钮时，让电脑执行一个可配置的**系统快捷键**，
而不是调用某个软件的私有命令。这样触发对象完全解耦：绑定
`Ctrl+Super` 的语音输入、截图工具或任何支持热键的程序都能用，换软件
只需改对方快捷键设置。

## 实现结构

- `micpick_hotkey.py`
  - `HotkeyBridge`：读配置、管理虚拟键盘、按下/抬起、超时与异常释放。
  - 用 ctypes 直接操作 `/dev/uinput`，不依赖 ydotool/dotool，无 pip 依赖。
- `micpick_receiver.py`
  - `_dispatch` 的 `T_STREAM_START` / `T_STREAM_STOP` 分支触发按下/抬起；
  - 仅在 `source ∈ {0, 3}`（含麦克风）时触发，手机播放音频（2）不触发；
  - `_teardown` / `pause_service` / 进程退出时强制释放。
- `micpick_gui.py`
  - 主面板齿轮按钮 → 独立设置窗口；
  - 设置项：启用开关、快捷键录制、按住式/点按式、最大按住时长、界面语言。
- 配置：`~/.config/micpick/config.json` 的 `hotkey_bridge` 段：
  ```json
  {"enabled": false, "keys": ["LEFTCTRL", "LEFTMETA"],
   "mode": "hold", "max_hold_secs": 120}
  ```

## 关键坑

### 1. ydotool 的设备会被 voxtype 故意忽略

voxtype 的 evdev 热键实现（`src/hotkey/evdev_listener.rs`）有一个
`is_injection_keyboard()`：设备名含 `dotool` / `wtype` / `xdotool` 的虚拟
键盘直接跳过（防止把自己输出文字的按键读回来，issue #445）。
`ydotoold virtual device` 正好命中，所以拿 ydotool 注入 Ctrl+Super 时
voxtype 毫无反应。

解法：MicPick 自己创建虚拟键盘，设备名固定为
`MicPick Virtual Keyboard`，并声明常规键位（A/Z/Enter 等），voxtype 会
按普通键盘打开并匹配热键。

### 2. uinput 权限

`/dev/uinput` 是 `root:input 0660`，运行用户需在 `input` 组。systemd
用户服务继承登录会话的组，实测可创建。失败时设置窗口会显示错误并把
开关弹回关闭。

### 3. GNOME 自定义快捷键的加载时机

- 已加载的自定义快捷键改 `binding`/`command` 会即时生效；
- 但**新追加**到 `custom-keybindings` 列表的条目不会被 gsd-media-keys
  拾取（`org.gnome.SettingsDaemon.MediaKeys.service` 配置为拒绝手动
  重启），需要重新登录。排查时别误判成“虚拟键盘不触发系统快捷键”。

### 4. 卡键兜底

按住式下组合键处于按下状态，任何遗漏的释放路径都会让修饰键卡住。
当前覆盖：手机停止推流、蓝牙断线、暂停服务、退出信号、最大按住时长
（默认 120 秒）。进程崩溃时内核会随 uinput 设备销毁自动释放。

## 验证

```bash
# 桥接单测（会真实按键：按下后立刻 cancel 掉 voxtype 的录音）
python3 - <<'PY'
import subprocess, time, micpick_hotkey as mh
b = mh.HotkeyBridge()
b.apply_config({"enabled": True, "keys": ["LEFTCTRL", "LEFTMETA"],
                "mode": "hold", "max_hold_secs": 10})
b.on_stream_start(0); time.sleep(1)
print(subprocess.run(["voxtype", "status"], capture_output=True, text=True).stdout)
subprocess.run(["voxtype", "record", "cancel"], capture_output=True)
b.on_stream_stop(); b.shutdown()
PY
```

预期：按下时 `voxtype status` 输出 `recording`，释放后 `idle`。