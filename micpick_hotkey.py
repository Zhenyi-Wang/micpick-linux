#!/usr/bin/env python3
"""手机按钮 → 系统快捷键桥接。

用 uinput 自建一个虚拟键盘，把手机推流的开始/停止翻译成一组按键的
按下/抬起。不依赖 ydotool：ydotool 创建的设备会被 voxtype 过滤
（设备名含 dotool 的注入键盘会被有意忽略），所以设备名必须干净。

设计要点：
- hold 模式：开始推流=按下，停止推流=抬起（匹配 push-to-talk）；
- tap 模式：开始推流=完整按一次（匹配 toggle 类软件）；
- 所有异常路径（断线/暂停/退出/超时）都必须抬起，避免修饰键卡住；
- 设备按需创建，关闭功能或退出时销毁。
"""

import ctypes
import fcntl
import json
import logging
import os
import struct
import threading
import time

log = logging.getLogger("micpick.hotkey")

CONFIG_PATH = os.path.expanduser("~/.config/micpick/config.json")

# /dev/uinput ioctl（linux/uinput.h）
UI_DEV_SETUP = 0x405C5503
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502

EV_SYN, EV_KEY = 0, 1

# linux/input-event-codes.h
KEYCODES = {
    "LEFTCTRL": 29, "RIGHTCTRL": 97, "LEFTSHIFT": 42, "RIGHTSHIFT": 54,
    "LEFTALT": 56, "RIGHTALT": 100, "LEFTMETA": 125, "RIGHTMETA": 126,
    "A": 30, "B": 48, "C": 46, "D": 32, "E": 18, "F": 33, "G": 34,
    "H": 35, "I": 23, "J": 36, "K": 37, "L": 38, "M": 50, "N": 49,
    "O": 24, "P": 25, "Q": 16, "R": 19, "S": 31, "T": 20, "U": 22,
    "V": 47, "W": 17, "X": 45, "Y": 21, "Z": 44,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8,
    "8": 9, "9": 10, "0": 11,
    "ESC": 1, "TAB": 15, "ENTER": 28, "SPACE": 57, "BACKSPACE": 14,
    "DELETE": 111, "INSERT": 110, "HOME": 102, "END": 107,
    "PAGEUP": 104, "PAGEDOWN": 109,
    "UP": 103, "DOWN": 108, "LEFT": 105, "RIGHT": 106,
    "MINUS": 12, "EQUAL": 13, "LEFTBRACE": 26, "RIGHTBRACE": 27,
    "BACKSLASH": 43, "SEMICOLON": 39, "APOSTROPHE": 40, "GRAVE": 41,
    "COMMA": 51, "DOT": 52, "SLASH": 53,
    "PRINTSCREEN": 99, "SCROLLLOCK": 70, "PAUSE": 119, "CAPSLOCK": 58,
    "F1": 59, "F2": 60, "F3": 61, "F4": 62, "F5": 63, "F6": 64,
    "F7": 65, "F8": 66, "F9": 67, "F10": 68, "F11": 87, "F12": 88,
}

MODIFIER_NAMES = {
    "LEFTCTRL", "RIGHTCTRL", "LEFTSHIFT", "RIGHTSHIFT",
    "LEFTALT", "RIGHTALT", "LEFTMETA", "RIGHTMETA",
}

# GDK keysym 名称 → evdev 键名（录制快捷键时用）
KEYSYM_MAP = {
    "Control_L": "LEFTCTRL", "Control_R": "RIGHTCTRL",
    "Shift_L": "LEFTSHIFT", "Shift_R": "RIGHTSHIFT",
    "Alt_L": "LEFTALT", "Alt_R": "RIGHTALT",
    "Super_L": "LEFTMETA", "Super_R": "RIGHTMETA",
    "Meta_L": "LEFTMETA", "Meta_R": "RIGHTMETA",
    "Escape": "ESC", "Return": "ENTER", "KP_Enter": "ENTER",
    "Tab": "TAB", "space": "SPACE", "BackSpace": "BACKSPACE",
    "Delete": "DELETE", "Insert": "INSERT", "Home": "HOME", "End": "END",
    "Page_Up": "PAGEUP", "Page_Down": "PAGEDOWN",
    "Up": "UP", "Down": "DOWN", "Left": "LEFT", "Right": "RIGHT",
    "minus": "MINUS", "equal": "EQUAL", "bracketleft": "LEFTBRACE",
    "bracketright": "RIGHTBRACE", "backslash": "BACKSLASH",
    "semicolon": "SEMICOLON", "apostrophe": "APOSTROPHE", "grave": "GRAVE",
    "comma": "COMMA", "period": "DOT", "slash": "SLASH",
    "Print": "PRINTSCREEN", "Scroll_Lock": "SCROLLLOCK", "Pause": "PAUSE",
    "Caps_Lock": "CAPSLOCK",
}

# 显示用短名
DISPLAY_NAMES = {
    "LEFTCTRL": "Ctrl", "RIGHTCTRL": "Ctrl",
    "LEFTSHIFT": "Shift", "RIGHTSHIFT": "Shift",
    "LEFTALT": "Alt", "RIGHTALT": "Alt",
    "LEFTMETA": "Super", "RIGHTMETA": "Super",
    "ESC": "Esc", "ENTER": "Enter", "SPACE": "Space",
    "BACKSPACE": "Backspace", "DELETE": "Del", "INSERT": "Ins",
    "PAGEUP": "PgUp", "PAGEDOWN": "PgDn",
    "UP": "↑", "DOWN": "↓", "LEFT": "←", "RIGHT": "→",
    "MINUS": "-", "EQUAL": "=", "LEFTBRACE": "[", "RIGHTBRACE": "]",
    "BACKSLASH": "\\", "SEMICOLON": ";", "APOSTROPHE": "'", "GRAVE": "`",
    "COMMA": ",", "DOT": ".", "SLASH": "/",
    "PRINTSCREEN": "PrtSc", "SCROLLLOCK": "ScrLk", "PAUSE": "Pause",
    "CAPSLOCK": "Caps",
}

DEVICE_NAME = b"MicPick Virtual Keyboard"
DEVICE_NAME_STR = DEVICE_NAME.decode()
DEFAULT_KEYS = ["LEFTCTRL", "LEFTMETA"]
DEFAULT_MAX_HOLD = 120.0


def keysym_to_evdev(name):
    """GDK keysym 名称 → evdev 键名；不支持返回 None。"""
    if not name:
        return None
    if name in KEYSYM_MAP:
        return KEYSYM_MAP[name]
    if len(name) == 1:
        up = name.upper()
        if up in KEYCODES:
            return up
    return None


def display_keys(keys):
    return " + ".join(DISPLAY_NAMES.get(k, k) for k in keys)


def load_saved():
    """读取配置文件里的 hotkey_bridge 段；失败返回空字典。"""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        section = data.get("hotkey_bridge")
        return section if isinstance(section, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


class _InputId(ctypes.Structure):
    _fields_ = [("bustype", ctypes.c_uint16), ("vendor", ctypes.c_uint16),
                ("product", ctypes.c_uint16), ("version", ctypes.c_uint16)]


class _UInputSetup(ctypes.Structure):
    _fields_ = [("id", _InputId), ("name", ctypes.c_char * 80),
                ("ff_effects_max", ctypes.c_uint32)]


class HotkeyBridge:
    """手机推流事件 → 虚拟键盘按键。线程安全：读循环与 GUI 共用。"""

    def __init__(self):
        self._lock = threading.RLock()
        self.cfg = {
            "enabled": False,
            "keys": list(DEFAULT_KEYS),
            "mode": "hold",
            "max_hold_secs": DEFAULT_MAX_HOLD,
        }
        self.pressed = []          # 当前按下的 keycode，抬起时逆序释放
        self.last_error = ""
        self._fd = -1
        self._timer = None

    # ---- 对外接口 ----
    @property
    def config(self):
        with self._lock:
            return dict(self.cfg)

    def apply_config(self, raw):
        """应用配置；启用时顺带创建设备验证权限。返回是否成功。"""
        raw = raw if isinstance(raw, dict) else {}
        keys = [k for k in (raw.get("keys") or DEFAULT_KEYS)
                if isinstance(k, str) and k in KEYCODES]
        keys = list(dict.fromkeys(keys))[:4] or list(DEFAULT_KEYS)
        mode = raw.get("mode") if raw.get("mode") in ("hold", "tap") else "hold"
        try:
            max_hold = float(raw.get("max_hold_secs") or DEFAULT_MAX_HOLD)
        except (TypeError, ValueError):
            max_hold = DEFAULT_MAX_HOLD
        max_hold = min(max(max_hold, 5.0), 600.0)
        enabled = bool(raw.get("enabled", False))

        with self._lock:
            self._release_locked()
            self.cfg = {"enabled": enabled, "keys": keys,
                        "mode": mode, "max_hold_secs": max_hold}
            if not enabled:
                self._close_locked()
                self.last_error = ""
                return True
            try:
                self._ensure_locked()
            except OSError as e:
                self.cfg["enabled"] = False
                self._close_locked()
                self.last_error = str(e)
                log.warning("虚拟键盘创建失败: %s", e)
                return False
            self.last_error = ""
            log.info("快捷键桥接已启用: %s (%s)", display_keys(keys), mode)
            return True

    def on_stream_start(self, source):
        """手机开始推流。只在含麦克风的源上触发（0=mic, 3=mic+手机音频）。"""
        with self._lock:
            if not self.cfg["enabled"] or source not in (0, 3):
                return
            self._release_locked()
            try:
                self._ensure_locked()
            except OSError as e:
                self.last_error = str(e)
                log.warning("虚拟键盘不可用: %s", e)
                return
            if self.cfg["mode"] == "tap":
                self._press_locked(self.cfg["keys"])
                self._release_locked()
            else:
                self._press_locked(self.cfg["keys"])
                self._timer = threading.Timer(self.cfg["max_hold_secs"],
                                              self._hold_timeout)
                self._timer.daemon = True
                self._timer.start()

    def on_stream_stop(self):
        with self._lock:
            self._release_locked()

    def on_disconnect(self):
        """链路断开/暂停服务：释放按键，防止修饰键卡住。"""
        with self._lock:
            self._release_locked()

    def test(self, hold_ms=300):
        """真实按一次当前组合，供设置界面验证。"""
        with self._lock:
            if not self.cfg["keys"]:
                return False
            self._release_locked()
            try:
                self._ensure_locked()
            except OSError as e:
                self.last_error = str(e)
                return False
            self._press_locked(self.cfg["keys"])
            self._timer = threading.Timer(hold_ms / 1000.0, self._hold_timeout)
            self._timer.daemon = True
            self._timer.start()
            self.last_error = ""
            return True

    def shutdown(self):
        with self._lock:
            self._release_locked()
            self._close_locked()

    def event_node(self):
        """本虚拟键盘对应的 /dev/input/eventN；设备未创建时返回 None。

        虚拟键盘节点是 root:input 0660，且运行时新建的设备不会像物理键盘
        那样带登录会话的 ACL——自行读取 /dev/input 的目标软件（voxtype 等）
        只有在当前会话含 input 组时才读得到。
        """
        try:
            with open("/proc/bus/input/devices", encoding="utf-8",
                      errors="replace") as f:
                blocks = f.read().split("\n\n")
        except OSError:
            return None
        for block in reversed(blocks):
            if f'Name="{DEVICE_NAME_STR}"' not in block:
                continue
            for line in block.splitlines():
                if line.startswith("H:"):
                    for token in line.split():
                        if token.startswith("event"):
                            return "/dev/input/" + token
        return None

    def session_can_read(self):
        """None=设备未创建；True/False=当前会话能否读取该节点。"""
        node = self.event_node()
        if node is None:
            return None
        return os.access(node, os.R_OK)

    # ---- 内部：按键注入 ----
    def _ensure_locked(self):
        if self._fd >= 0:
            return
        fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_SYN)
            for code in sorted(set(KEYCODES.values())):
                fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            setup = _UInputSetup()
            setup.id.bustype = 0x03  # BUS_USB
            setup.id.vendor, setup.id.product, setup.id.version = 0x1234, 0x5678, 1
            setup.name = DEVICE_NAME
            fcntl.ioctl(fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, UI_DEV_CREATE)
        except OSError:
            os.close(fd)
            raise
        self._fd = fd
        time.sleep(0.2)  # 等 udev/libinput 把设备枚举出来
        log.info("虚拟键盘已创建（uinput）")

    def _close_locked(self):
        if self._fd < 0:
            return
        try:
            fcntl.ioctl(self._fd, UI_DEV_DESTROY)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = -1

    def _emit(self, code, value):
        os.write(self._fd, struct.pack("llHHi", 0, 0, EV_KEY, code, value))

    def _syn(self):
        os.write(self._fd, struct.pack("llHHi", 0, 0, EV_SYN, 0, 0))

    def _ordered(self, keys):
        """修饰键先按，主键后按；抬起时由调用方逆序。"""
        mods = [k for k in keys if k in MODIFIER_NAMES]
        rest = [k for k in keys if k not in MODIFIER_NAMES]
        return mods + rest

    def _press_locked(self, keys):
        self.pressed = []
        try:
            for name in self._ordered(keys):
                code = KEYCODES[name]
                self._emit(code, 1)
                self.pressed.append(code)
            self._syn()
        except OSError as e:
            self.last_error = str(e)
            log.warning("按键注入失败: %s", e)
            self._release_locked()

    def _release_locked(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self.pressed or self._fd < 0:
            self.pressed = []
            return
        try:
            for code in reversed(self.pressed):
                self._emit(code, 0)
            self._syn()
        except OSError as e:
            self.last_error = str(e)
        self.pressed = []

    def _hold_timeout(self):
        with self._lock:
            if self.pressed:
                log.info("按住超过 %.0f s，自动释放", self.cfg["max_hold_secs"])
            self._release_locked()