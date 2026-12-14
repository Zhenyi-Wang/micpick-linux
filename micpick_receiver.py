#!/usr/bin/env python3
"""MicPick Linux receiver — 把 Android 手机当本机麦克风（蓝牙 RFCOMM，全离线）。

按 MahdiyDev/MicPick 仓库 protocol/PROTOCOL.md (wire protocol v1) 实现 PC 端：
BlueZ ProfileManager1 注册 SDP 服务 → 手机 MicPick APK 直接连入 → 音频帧
(PCM16LE) 经 FIFO 写入 PipeWire/PulseAudio 的 module-pipe-source 虚拟麦克风。

仅依赖 Python3 标准库 + python3-gi（GNOME 桌面自带），系统服务用 systemd --user 托管。
"""

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

import logging
import math
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
import zlib
from collections import deque

import micpick_hotkey
import micpick_version

log = logging.getLogger("micpick")

# ---------------------------------------------------------------- constants

SERVICE_UUID = "6d696370-6963-4b70-9c6b-1e2f7a4d8b53"
PROTOCOL_VERSION = 1
MAGIC = b"MP"
MAX_PAYLOAD = 4096
BT_CHANNEL = 22

T_HELLO = 0x01
T_HELLO_ACK = 0x02
T_STREAM_START = 0x03
T_STREAM_START_ACK = 0x04
T_STREAM_STOP = 0x05
T_CONTROL = 0x06
T_AUDIO = 0x10
T_PING = 0x20
T_PONG = 0x21
T_STATS = 0x30
T_BYE = 0x7E
T_ERROR = 0x7F

ST_OK = 0
ST_VERSION_UNSUPPORTED = 1
ST_BUSY = 2
ST_FORMAT_UNSUPPORTED = 3

CODEC_PCM16 = 0  # 只声明支持 PCM16；OPUS(1) 用 FORMAT_UNSUPPORTED 拒绝
RATE_MASK = 0b1111  # 16000/24000/44100/48000 全接
AUDIO_SOURCE_NAME = "MicPick"      # virtual-source 的源名（实际节点为 output.MicPick）
AUDIO_SINK_NAME = "MicPickSink"    # 喂音频的 null-sink
APP_VERSION = micpick_version.__version__  # 协议 HELLO / HELLO_ACK 报告的接收端版本

# 4 s 无有效帧判对端死亡；PING 每 1 s；STATS 每 1 s；HELLO 等 3 s
DEAD_AFTER = 4.0
PING_EVERY = 1.0
STATS_EVERY = 1.0
HELLO_TIMEOUT = 3.0
QUEUE_SECS = 0.25  # 喂 pacat 线程的积压上限，超出丢最老（同 A 端 200 ms 思路）

# ---------------------------------------------------------------- 帧层（PROTOCOL.md §2）


def encode_frame(mtype: int, payload: bytes = b"") -> bytes:
    assert len(payload) <= MAX_PAYLOAD
    body = struct.pack("<2sBBH", MAGIC, PROTOCOL_VERSION, mtype, len(payload)) + payload
    return body + struct.pack("<I", zlib.crc32(body) & 0xFFFFFFFF)


class FrameParser:
    """字节流 → (version, type, payload) 列表；按 §2 接收规则失步逐字节重同步。"""

    def __init__(self):
        self.buf = bytearray()
        self.skipped = 0  # 丢弃的非帧垃圾字节数

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                # 找不到完整魔数：只留可能是魔数首字节的尾部（跨包拆开的 'M'）
                keep = 1 if self.buf and self.buf[-1] == MAGIC[0] else 0
                drop = len(self.buf) - keep
                self.skipped += drop
                if drop:
                    del self.buf[:drop]
                return out
            if i:
                self.skipped += i
                del self.buf[:i]
            if len(self.buf) < 6:
                return out
            plen = struct.unpack_from("<H", self.buf, 4)[0]
            if plen > MAX_PAYLOAD:  # 头是假的：丢 1 字节重扫
                del self.buf[:1]
                self.skipped += 1
                continue
            total = 6 + plen + 4
            if len(self.buf) < total:
                return out
            frame = bytes(self.buf[:total])
            (crc,) = struct.unpack_from("<I", frame, 6 + plen)
            if zlib.crc32(frame[: 6 + plen]) & 0xFFFFFFFF != crc:
                del self.buf[:1]
                self.skipped += 1
                continue
            del self.buf[:total]
            out.append((frame[2], frame[3], frame[6 : 6 + plen]))

# ---------------------------------------------------------------- 消息层（§3）

def _r_str(payload: bytes, off: int):
    n = payload[off]
    return payload[off + 1 : off + 1 + n].decode("utf-8", "replace"), off + 1 + n


def _w_str(s: str) -> bytes:
    b = s.encode("utf-8")[:255]
    return bytes([len(b)]) + b


def decode_hello(p):
    session_id, codec_mask, rate_mask = struct.unpack_from("<QII", p)
    name, off = _r_str(p, 16)
    ver, _ = _r_str(p, off)
    return dict(session_id=session_id, codec_mask=codec_mask, rate_mask=rate_mask,
                device_name=name, app_version=ver)

def encode_hello(f):
    return (struct.pack("<QII", f["session_id"], f["codec_mask"], f["rate_mask"])
            + _w_str(f["device_name"]) + _w_str(f["app_version"]))

def decode_hello_ack(p):
    status, codec_mask, rate_mask = struct.unpack_from("<BII", p)
    name, off = _r_str(p, 9)
    ver, _ = _r_str(p, off)
    return dict(status=status, codec_mask=codec_mask, rate_mask=rate_mask,
                server_name=name, app_version=ver)

def encode_hello_ack(f):
    return (struct.pack("<BII", f["status"], f["codec_mask"], f["rate_mask"])
            + _w_str(f["server_name"]) + _w_str(f["app_version"]))

def decode_stream_start(p):
    stream_id, codec, channels, rate, frame_samples, bitrate, profile, src = \
        struct.unpack_from("<HBBIHIBB", p)
    return dict(stream_id=stream_id, codec=codec, channels=channels,
                sample_rate=rate, frame_samples=frame_samples, bitrate=bitrate,
                profile=profile, source=src)

def encode_stream_start(f):
    return struct.pack("<HBBIHIBB", f["stream_id"], f["codec"], f["channels"],
                       f["sample_rate"], f["frame_samples"], f["bitrate"],
                       f["profile"], f["source"])

def decode_stream_start_ack(p):
    stream_id, status = struct.unpack_from("<HB", p)
    return dict(stream_id=stream_id, status=status)

def encode_stream_start_ack(f):
    return struct.pack("<HB", f["stream_id"], f["status"])

def decode_stream_stop(p):
    stream_id, reason = struct.unpack_from("<HB", p)
    return dict(stream_id=stream_id, reason=reason)

def encode_stream_stop(f):
    return struct.pack("<HB", f["stream_id"], f["reason"])

def decode_control(p):
    cmd, arg = struct.unpack_from("<BB", p)
    return dict(command=cmd, arg=arg)

def encode_control(f):
    return struct.pack("<BB", f["command"], f["arg"])

def decode_audio(p):
    stream_id, seq, cap_ns, samples = struct.unpack_from("<HIQH", p)
    return dict(stream_id=stream_id, seq=seq, capture_time_ns=cap_ns,
                sample_count=samples, data=p[16:])

def encode_audio(f):
    return struct.pack("<HIQH", f["stream_id"], f["seq"], f["capture_time_ns"],
                       f["sample_count"]) + f["data"]

def decode_ping(p):
    ping_id, t1 = struct.unpack_from("<IQ", p)
    return dict(ping_id=ping_id, t1=t1)

def encode_ping(f):
    return struct.pack("<IQ", f["ping_id"], f["t1"])

def decode_pong(p):
    ping_id, t1, t2, t3 = struct.unpack_from("<IQQQ", p)
    return dict(ping_id=ping_id, t1=t1, t2=t2, t3=t3)

def encode_pong(f):
    return struct.pack("<IQQQ", f["ping_id"], f["t1"], f["t2"], f["t3"])

def decode_stats(p):
    stream_id, rx, lost, bps, lat, rtt, buf = struct.unpack_from("<HIIIiIH", p)
    return dict(stream_id=stream_id, packets_received=rx, packets_lost=lost,
                bytes_per_sec=bps, latency_us=lat, rtt_us=rtt, buffer_ms=buf)

def encode_stats(f):
    # rtt_us 在首个 PONG 前是 -1（未知），而 wire 上是 u32：发送时归零，
    # 否则 struct.pack 抛错会带崩整个读线程。
    return struct.pack("<HIIIiIH", f["stream_id"], f["packets_received"],
                       f["packets_lost"], f["bytes_per_sec"], f["latency_us"],
                       max(0, f["rtt_us"]), f["buffer_ms"])

def decode_bye(p):
    return dict(reason=p[0])

def encode_bye(f):
    return bytes([f["reason"]])

def decode_error(p):
    (code,) = struct.unpack_from("<H", p)
    msg, _ = _r_str(p, 2)
    return dict(code=code, message=msg)

def encode_error(f):
    return struct.pack("<H", f["code"]) + _w_str(f["message"])


DECODERS = {
    T_HELLO: decode_hello, T_HELLO_ACK: decode_hello_ack,
    T_STREAM_START: decode_stream_start, T_STREAM_START_ACK: decode_stream_start_ack,
    T_STREAM_STOP: decode_stream_stop, T_CONTROL: decode_control,
    T_AUDIO: decode_audio, T_PING: decode_ping, T_PONG: decode_pong,
    T_STATS: decode_stats, T_BYE: decode_bye, T_ERROR: decode_error,
}
ENCODERS = {
    T_HELLO: encode_hello, T_HELLO_ACK: encode_hello_ack,
    T_STREAM_START: encode_stream_start, T_STREAM_START_ACK: encode_stream_start_ack,
    T_STREAM_STOP: encode_stream_stop, T_CONTROL: encode_control,
    T_AUDIO: encode_audio, T_PING: encode_ping, T_PONG: encode_pong,
    T_STATS: encode_stats, T_BYE: encode_bye, T_ERROR: encode_error,
}

TYPE_NAMES = {
    T_HELLO: "HELLO", T_HELLO_ACK: "HELLO_ACK", T_STREAM_START: "STREAM_START",
    T_STREAM_START_ACK: "STREAM_START_ACK", T_STREAM_STOP: "STREAM_STOP",
    T_CONTROL: "CONTROL", T_AUDIO: "AUDIO", T_PING: "PING", T_PONG: "PONG",
    T_STATS: "STATS", T_BYE: "BYE", T_ERROR: "ERROR",
}

# ---------------------------------------------------------------- 虚拟麦克风（pacat → null-sink → virtual-source）


class AudioPipe:
    """AUDIO 帧 PCM → pacat（实时 paced 喂流）→ null-sink → virtual-source 虚拟麦克风。

    不用 module-pipe-source 的原因：PipeWire 1.4 的 pipe-tunnel 在生产者
    尚无数据时发生 underrun 后读 fd 直接消失（实测），写端会卡死。pacat
    是官方维护的喂流客户端，自带实时节拍，把这个环节交给它最稳。
    蓝牙读循环与音频写入经有界队列解耦：pacat 消费不及时丢最老，永不反压蓝牙。
    """

    def __init__(self):
        self.fmt = (48000, 1)  # 当前 pacat 的 (rate, channels)
        self.module_idx = {}   # "sink"/"source" → pactl 模块 index
        self.listen_idx = None  # 监听 loopback 模块 index（None=关）
        self.level = 0.0       # 最近一包的输入电平（RMS 归一化 0..1）
        self.last_audio = 0.0  # 最近收到音频的时刻（monotonic）
        self._proc = None      # pacat 子进程
        self._q = deque()
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._writer = threading.Thread(target=self._write_loop, daemon=True,
                                        name="micpick-feed")
        self._writer.start()

    # -- pactl 管理 --
    @staticmethod
    def _pactl(*args):
        try:
            r = subprocess.run(["pactl", *args], capture_output=True, text=True,
                               timeout=10)
            return r.returncode, r.stdout.strip(), r.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            log.error("pactl 执行失败: %s", e)
            return 1, "", str(e)

    def unload_stale(self):
        """清掉上次运行残留的 MicPick 相关模块和 pacat 进程。"""
        rc, out, _ = self._pactl("list", "modules", "short")
        if rc == 0:
            for line in out.splitlines():
                parts = line.split(None, 2)
                if len(parts) < 3:
                    continue
                name, arg = parts[1], parts[2]
                stale = (
                    (name == "module-pipe-source"
                     and f"source_name={AUDIO_SOURCE_NAME}" in arg)
                    or (name == "module-null-sink"
                        and f"sink_name={AUDIO_SINK_NAME}" in arg)
                    or (name == "module-virtual-source"
                        and f"source_name={AUDIO_SOURCE_NAME}" in arg)
                )
                if stale:
                    log.info("卸载残留音频模块 index=%s (%s)", parts[0], name)
                    self._pactl("unload-module", parts[0])
        try:
            subprocess.run(["pkill", "-f",
                            f"pacat .*-d {AUDIO_SINK_NAME}\\b"],
                           capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def ensure_modules(self):
        """加载 null-sink + virtual-source（启动时一次；格式变化只换 pacat）。"""
        rc, out, err = self._pactl(
            "load-module", "module-null-sink", f"sink_name={AUDIO_SINK_NAME}",
            'sink_properties=device.description="MicPick Feed"')
        if rc == 0:
            self.module_idx["sink"] = out.splitlines()[-1].strip()
            rc, out, err = self._pactl(
                "load-module", "module-virtual-source",
                f"source_name={AUDIO_SOURCE_NAME}",
                f"master={AUDIO_SINK_NAME}.monitor",
                'source_properties=device.description="MicPick Microphone"')
        if rc != 0:
            log.error("虚拟麦克风模块加载失败: %s", err or out)
            return False
        self.module_idx["source"] = out.splitlines()[-1].strip()
        log.info("虚拟麦克风就绪: %s（设备描述 MicPick Microphone，module %s/%s）",
                 AUDIO_SOURCE_NAME, self.module_idx["sink"],
                 self.module_idx["source"])
        return True

    def set_listen(self, on: bool) -> bool:
        """监听：把虚拟麦克风回放 到当前默认扬声器（外放有啸叫风险）。"""
        if on and self.listen_idx is None:
            rc, dsink, _ = self._pactl("get-default-sink")
            if rc != 0 or not dsink:
                log.error("监听失败：拿不到默认 sink")
                return False
            rc, out, err = self._pactl(
                "load-module", "module-loopback",
                f"source=output.{AUDIO_SOURCE_NAME}", f"sink={dsink}",
                "latency_msec=60")
            if rc != 0:
                log.error("监听 loopback 加载失败: %s", err or out)
                return False
            self.listen_idx = out.splitlines()[-1].strip()
            log.info("监听已开启 → %s", dsink)
        elif not on and self.listen_idx is not None:
            self._pactl("unload-module", self.listen_idx)
            self.listen_idx = None
            log.info("监听已关闭")
        return True

    def set_format(self, rate: int, channels: int):
        """STREAM_START 时对齐格式；变了就重启 pacat（虚拟声卡不动，应用无感）。"""
        if self.fmt == (rate, channels):
            return
        self._kill_proc()
        self.fmt = (rate, max(1, channels))
        log.info("pacat 喂流格式切换: %d Hz %d ch", rate, self.fmt[1])

    def write(self, pcm: bytes):
        # 输入电平：16bit PCM RMS 归一化（底噪≈0.005，正常说话≈0.3-0.8）
        n = len(pcm) // 2
        if n:
            try:
                s = struct.unpack_from(f"<{n}h", pcm)
                rms = math.sqrt(sum(x * x for x in s) / n)
                self.level = min(1.0, rms / 8000.0)
                self.last_audio = time.monotonic()
            except struct.error:
                pass
        with self._cv:
            cap = QUEUE_SECS * 2 * self.fmt[0] * self.fmt[1]
            while sum(len(b) for b in self._q) + len(pcm) > cap and self._q:
                self._q.popleft()
            self._q.append(pcm)
            self._cv.notify()

    def backlog_bytes(self):
        """待 pacat 消费的音频积压（字节）。"""
        with self._cv:
            return sum(len(b) for b in self._q)

    def _kill_proc(self):
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self._proc.kill()
                except OSError:
                    pass
        self._proc = None

    def _write_loop(self):
        while not self._stop.is_set():
            with self._cv:
                while not self._q and not self._stop.is_set():
                    self._cv.wait(timeout=0.5)
                data = self._q.popleft() if self._q else None
            if data is None:
                continue
            if self._proc is None or self._proc.poll() is not None:
                try:
                    self._proc = subprocess.Popen(
                        ["pacat", "-d", AUDIO_SINK_NAME, "--format", "s16",
                         "--rate", str(self.fmt[0]), "--channels", str(self.fmt[1]),
                         "--latency-msec=20"],
                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                    log.info("pacat 喂流进程已启动 (%d Hz %d ch)",
                             self.fmt[0], self.fmt[1])
                except OSError as e:
                    log.error("pacat 启动失败: %s", e)
                    time.sleep(1)
                    continue
            try:
                fd = self._proc.stdin.fileno()
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
            except (OSError, ValueError) as e:  # pacat 死了：换块重来
                log.warning("pacat 喂流断开，重启: %s", e)
                self._kill_proc()

    def shutdown(self):
        self._stop.set()
        with self._cv:
            self._cv.notify()
        self._kill_proc()
        if self.listen_idx is not None:
            self._pactl("unload-module", self.listen_idx)
        for name, idx in self.module_idx.items():
            self._pactl("unload-module", idx)

# ---------------------------------------------------------------- 蓝牙会话


class Session:
    def __init__(self, fd: int, dev_path: str, sink: "AudioPipe"):
        self.fd = fd
        self.dev_path = dev_path
        self.sink = sink
        self.parser = FrameParser()
        self.wlock = threading.Lock()
        self.state = "HANDSHAKING"  # HANDSHAKING / READY / STREAMING
        self.session_id = None
        self.device_name = "?"
        self.stream_id = None
        self.stream_rate = None
        self.stream_channels = None
        # 统计
        self.last_frame = time.monotonic()
        self.last_ping = time.monotonic()
        self.last_stats = time.monotonic()
        self.last_audio_log = 0.0  # 流统计日志节流（每 5 s 一行）
        self.ping_id = 0
        self.sent_pings = {}  # id -> t1（本地单调 ns）
        self.rx_packets = 0
        self.lost_packets = 0
        self.last_seq = None
        self.wire_bytes = deque()  # (t, n) 1s 滚动窗口
        self.latency_us = -1
        self.rtt_us = -1
        self.offset = None  # A 时钟 − 本地时钟
        self.rtts = deque()  # (rtt_ns, offset_ns) 保留最近 8 个

    # -- 收发 --
    def send(self, data: bytes):
        try:
            with self.wlock:
                if self.fd < 0:
                    raise OSError("链接已关闭")
                view = memoryview(data)
                while view:
                    view = view[os.write(self.fd, view):]
        except OSError as e:
            log.warning("发送失败（链接已断？）: %s", e)
            raise

    def update_rtt(self, rtt_ns, offset_ns):
        self.rtts.append((rtt_ns, offset_ns))
        if len(self.rtts) > 8:
            self.rtts.popleft()
        r, o = min(self.rtts, key=lambda x: x[0])  # §5: 取 RTT 最小样本
        self.rtt_us = max(0, r // 1000)
        self.offset = o

    def note_wire_bytes(self, n):
        now = time.monotonic()
        self.wire_bytes.append((now, n))
        while self.wire_bytes and now - self.wire_bytes[0][0] > 1.0:
            self.wire_bytes.popleft()

    def bytes_per_sec(self):
        return sum(n for _, n in self.wire_bytes)

    def close(self):
        fd, self.fd = self.fd, -1
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

# ---------------------------------------------------------------- 接收器主体


class Receiver:
    def __init__(self):
        self.bus = None
        self.profile_registered = False
        self.paused = False  # True=已停止接收（GUI 仍存活）
        self.sink = AudioPipe()
        self.current = None  # 当前 Session
        self.lock = threading.Lock()
        self.quit = threading.Event()
        # 手机按钮 → 系统快捷键桥接（默认关闭；配置在 config.json）
        self.hotkey = micpick_hotkey.HotkeyBridge()
        if not self.hotkey.apply_config(micpick_hotkey.load_saved()):
            log.warning("快捷键桥接未启用: %s", self.hotkey.last_error)

    # ---- BlueZ ProfileManager1（§ SDP 注册 + 连接分发） ----
    PROFILE_XML = """
    <node>
      <interface name='org.bluez.Profile1'>
        <method name='Release'/>
        <method name='NewConnection'>
          <arg type='o' direction='in'/>
          <arg type='h' direction='in'/>
          <arg type='a{sv}' direction='in'/>
        </method>
        <method name='RequestDisconnection'>
          <arg type='o' direction='in'/>
        </method>
      </interface>
    </node>
    """
    OBJ_PATH = "/org/micpick"

    def register_profile(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self._ensure_exported()
        self._call_register()
        self.profile_registered = True
        log.info("蓝牙服务已注册 UUID=%s channel=%d（等待手机连接）",
                 SERVICE_UUID, BT_CHANNEL)

    def _ensure_exported(self):
        if getattr(self, "_exported", False):
            return
        node = Gio.DBusNodeInfo.new_for_xml(self.PROFILE_XML)
        self.bus.register_object(self.OBJ_PATH, node.interfaces[0],
                                 self._on_dbus_call, None, None)
        self._exported = True

    def _call_register(self):
        opts = {
            # Channel 必须是 uint16（'q'）；BlueZ 对类型不符的选项会静默丢弃，
            # 用 'u'（uint32）会导致 SDP 记录缺 RFCOMM 条目、手机连不上
            "Channel": GLib.Variant("q", BT_CHANNEL),
            "Name": GLib.Variant("s", "MicPick Microphone"),
            "Role": GLib.Variant("s", "server"),
            "RequireAuthentication": GLib.Variant("b", False),
            "RequireAuthorization": GLib.Variant("b", False),
        }
        self.bus.call_sync(
            "org.bluez", "/org/bluez", "org.bluez.ProfileManager1",
            "RegisterProfile",
            GLib.Variant("(osa{sv})", (self.OBJ_PATH, SERVICE_UUID, opts)),
            None, Gio.DBusCallFlags.NONE, -1, None)

    def unregister_profile(self):
        if not self.profile_registered:
            return
        try:
            self.bus.call_sync(
                "org.bluez", "/org/bluez", "org.bluez.ProfileManager1",
                "UnregisterProfile",
                GLib.Variant("(o)", (self.OBJ_PATH,)),
                None, Gio.DBusCallFlags.NONE, -1, None)
        except GLib.Error as e:
            log.warning("UnregisterProfile: %s", e)
        self.profile_registered = False

    def _on_dbus_call(self, conn, sender, path, iface, method, params, invocation):
        try:
            if method == "NewConnection":
                dev_path, fd_index, _props = params.unpack()
                fd_list = invocation.get_message().get_unix_fd_list()
                if fd_list is None:
                    log.error("NewConnection 未带 fd（fd_list 为空），无法受理")
                    invocation.return_dbus_error(
                        "org.bluez.Error.Rejected", "no fd")
                    return
                fd = fd_list.get(fd_index)  # 蓝牙 socket 的本地 fd 副本
                log.info("bluetoothd 递入连接: dev=%s fd=%d", dev_path, fd)
                threading.Thread(target=self._handshake, args=(fd, dev_path),
                                 daemon=True, name="micpick-handshake").start()
                invocation.return_value(GLib.Variant("()", ()))
            elif method == "RequestDisconnection":
                (dev_path,) = params.unpack()
                with self.lock:
                    cur = self.current
                if cur and cur.dev_path == dev_path:
                    cur.close()  # 读线程自然退出并清理
                invocation.return_value(GLib.Variant("()", ()))
            elif method == "Release":
                invocation.return_value(GLib.Variant("()", ()))
        except Exception:
            log.error("DBus 调用处理异常:\n%s", traceback.format_exc())
            try:
                invocation.return_dbus_error(
                    "org.bluez.Error.Failed", "internal error")
            except Exception:
                pass

    # ---- 握手（§6.2：等 HELLO；同 session 顶替旧连接，异 session 回 BUSY） ----
    def _handshake(self, fd, dev_path):
        parser = FrameParser()
        hello = None
        raw = b""
        deadline = time.monotonic() + HELLO_TIMEOUT
        while hello is None and time.monotonic() < deadline and not self.quit.is_set():
            r, _, _ = select.select([fd], [], [], 0.2)
            if not r:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError as e:
                log.warning("握手读失败: %s", e)
                os.close(fd)
                return
            if not chunk:
                log.info("对端在握手阶段断开（未发 HELLO）")
                os.close(fd)
                return
            raw += chunk
            for ver, mtype, payload in parser.feed(raw):
                raw = b""
                if ver != PROTOCOL_VERSION:
                    try:
                        os.write(fd, encode_frame(T_HELLO_ACK, encode_hello_ack(
                            dict(status=ST_VERSION_UNSUPPORTED, codec_mask=1,
                                 rate_mask=RATE_MASK, server_name=HOSTNAME,
                                 app_version=APP_VERSION))))
                    except OSError:
                        pass
                    os.close(fd)
                    return
                if mtype == T_HELLO:
                    hello = decode_hello(payload)
                else:
                    os.close(fd)  # 首帧不是 HELLO，坏状态
                    return
        if hello is None:
            log.warning("%.0f s 内未收到 HELLO，断开（手机可能在低版本协议？）",
                        HELLO_TIMEOUT)
            os.close(fd)
            return
        if self.quit.is_set():
            os.close(fd)
            return

        sess = Session(fd, dev_path, self.sink)
        sess.session_id = hello["session_id"]
        sess.device_name = hello["device_name"]

        with self.lock:
            cur = self.current
            if cur is not None and cur.session_id != hello["session_id"]:
                log.info("拒绝第 2 台手机 %s（session 不同，回 BUSY）",
                         hello["device_name"])
                try:
                    sess.send(encode_frame(T_HELLO_ACK, encode_hello_ack(
                        dict(status=ST_BUSY, codec_mask=1, rate_mask=RATE_MASK,
                             server_name=HOSTNAME, app_version=APP_VERSION))))
                finally:
                    sess.close()
                return
            if cur is not None:  # 同 session：手机自动重连，顶掉旧链路
                log.info("同 session 重连，断开旧链路")
                try:
                    cur.send(encode_frame(T_BYE, encode_bye(dict(reason=3))))
                except OSError:
                    pass
                cur.close()
            self.current = sess

        sess.send(encode_frame(T_HELLO_ACK, encode_hello_ack(
            dict(status=ST_OK, codec_mask=1, rate_mask=RATE_MASK,
                 server_name=HOSTNAME, app_version=APP_VERSION))))
        sess.state = "READY"
        log.info("手机已连接: %s (session %d)", sess.device_name, sess.session_id)
        self._read_loop(sess)
        self._teardown(sess)

    def _teardown(self, sess):
        with self.lock:
            if self.current is sess:
                self.current = None
        self.hotkey.on_disconnect()  # 断开时务必抬键，防止修饰键卡住
        sess.close()
        log.info("链路关闭，回到监听（虚拟麦克风保留输出静音）")

    # ---- 读循环：组帧、派发、心跳、统计、4 s 判死 ----
    def _read_loop(self, sess):
        while not self.quit.is_set():
            if sess.fd < 0:  # 已被 RequestDisconnection 关闭
                return
            now = time.monotonic()
            if now - sess.last_frame > DEAD_AFTER:
                log.warning("%d s 无有效帧，断开", DEAD_AFTER)
                return
            if now - sess.last_ping >= PING_EVERY:
                sess.last_ping = now
                sess.ping_id += 1
                t1 = time.monotonic_ns()
                sess.sent_pings[sess.ping_id] = t1
                if len(sess.sent_pings) > 16:
                    sess.sent_pings.pop(next(iter(sess.sent_pings)))
                try:
                    sess.send(encode_frame(T_PING, encode_ping(
                        dict(ping_id=sess.ping_id, t1=t1))))
                except OSError:
                    return
            if sess.state == "STREAMING" and now - sess.last_stats >= STATS_EVERY:
                sess.last_stats = now
                try:
                    sess.send(encode_frame(T_STATS, encode_stats(dict(
                        stream_id=sess.stream_id,
                        packets_received=sess.rx_packets,
                        packets_lost=sess.lost_packets,
                        bytes_per_sec=sess.bytes_per_sec(),
                        latency_us=sess.latency_us,
                        rtt_us=sess.rtt_us,
                        buffer_ms=0))))
                except OSError:
                    return
                if now - sess.last_audio_log >= 5.0:
                    sess.last_audio_log = now
                    log.info("流统计: rx=%d lost=%d bps=%d lat=%dms rtt=%dms "
                             "积压=%dB", sess.rx_packets, sess.lost_packets,
                             sess.bytes_per_sec(), sess.latency_us // 1000,
                             max(0, sess.rtt_us) // 1000,
                             self.sink.backlog_bytes())

            r, _, _ = select.select([sess.fd], [], [], 0.2)
            if not r:
                continue
            try:
                chunk = os.read(sess.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            for ver, mtype, payload in sess.parser.feed(chunk):
                sess.last_frame = time.monotonic()
                if ver != PROTOCOL_VERSION:
                    try:
                        sess.send(encode_frame(T_HELLO_ACK, encode_hello_ack(
                            dict(status=ST_VERSION_UNSUPPORTED, codec_mask=1,
                                 rate_mask=RATE_MASK, server_name=HOSTNAME,
                                 app_version=APP_VERSION))))
                    except OSError:
                        pass
                    return
                sess.note_wire_bytes(len(payload) + 10)
                if not self._dispatch(sess, mtype, payload):
                    return

    def _dispatch(self, sess, mtype, payload) -> bool:
        """返回 False = 断开链接。"""
        try:
            if mtype == T_AUDIO:
                f = decode_audio(payload)
                if sess.state != "STREAMING" or f["stream_id"] != sess.stream_id:
                    return True  # 丢弃
                seq = f["seq"]
                if sess.last_seq is not None:
                    gap = (seq - sess.last_seq - 1) & 0xFFFFFFFF
                    sess.lost_packets += gap
                sess.last_seq = seq
                sess.rx_packets += 1
                if f["capture_time_ns"] and sess.offset is not None:
                    arrival = time.monotonic_ns()
                    lat_ns = arrival - (f["capture_time_ns"] - sess.offset)
                    sess.latency_us = max(0, lat_ns // 1000)
                if f["data"]:
                    self.sink.write(f["data"])
                return True

            if mtype == T_PING:
                f = decode_ping(payload)
                now = time.monotonic_ns()
                sess.send(encode_frame(T_PONG, encode_pong(
                    dict(ping_id=f["ping_id"], t1=f["t1"], t2=now, t3=now))))
                return True

            if mtype == T_PONG:
                f = decode_pong(payload)
                t1 = sess.sent_pings.pop(f["ping_id"], None)
                if t1 is not None:
                    t4 = time.monotonic_ns()
                    rtt = (t4 - t1) - (f["t3"] - f["t2"])
                    offset = ((f["t2"] - t1) + (f["t3"] - t4)) // 2
                    sess.update_rtt(rtt, offset)
                return True

            if mtype == T_STREAM_START:
                f = decode_stream_start(payload)
                if f["codec"] != CODEC_PCM16:
                    log.warning("拒绝非 PCM16 流 codec=%d", f["codec"])
                    sess.send(encode_frame(T_STREAM_START_ACK, encode_stream_start_ack(
                        dict(stream_id=f["stream_id"],
                             status=ST_FORMAT_UNSUPPORTED))))
                    return True
                sess.stream_id = f["stream_id"]
                sess.stream_rate = f["sample_rate"]
                sess.stream_channels = max(1, f["channels"])
                sess.rx_packets = sess.lost_packets = 0
                sess.last_seq = None
                sess.latency_us = -1
                self.sink.set_format(sess.stream_rate, sess.stream_channels)
                sess.state = "STREAMING"
                sess.last_stats = time.monotonic()
                log.info("开始收流: id=%d %d Hz %d ch (源=%s profile=%d)",
                         f["stream_id"], f["sample_rate"], f["channels"],
                         {0: "mic", 1: "test", 2: "phone-audio",
                          3: "mic+phone-audio"}.get(f["source"], f["source"]),
                         f["profile"])
                sess.send(encode_frame(T_STREAM_START_ACK, encode_stream_start_ack(
                    dict(stream_id=f["stream_id"], status=ST_OK))))
                # 手机端点了麦克风：按配置的快捷键（仅麦克风类源）
                self.hotkey.on_stream_start(f["source"])
                return True

            if mtype == T_STREAM_STOP:
                f = decode_stream_stop(payload)
                sess.state = "READY"
                self.hotkey.on_stream_stop()
                log.info("停止收流 id=%d reason=%d", f["stream_id"], f["reason"])
                return True

            if mtype == T_BYE:
                log.info("手机主动断开 reason=%d", decode_bye(payload)["reason"])
                return False

            if mtype == T_ERROR:
                f = decode_error(payload)
                log.warning("手机报错 code=%d msg=%s", f["code"], f["message"])
                return True

            # HELLO(重复)/HELLO_ACK/STATS/CONTROL/未知类型：忽略（前向兼容）
            return True
        except OSError:
            return False

    # ---- GUI / 控制接口（主线程调用） ----
    def snapshot(self):
        """给 GUI 的状态快照。"""
        fresh = time.monotonic() - self.sink.last_audio < 0.3
        level = self.sink.level if fresh else 0.0
        if self.paused:
            return dict(state="PAUSED", device="—", rate=0, ch=0, rx=0,
                        lost=0, latency_ms=-1, rtt_ms=-1, level=0.0,
                        listen=False, paused=True)
        with self.lock:
            cur = self.current
        if cur is None:
            return dict(state="LISTENING", device="—", rate=0, ch=0, rx=0,
                        lost=0, latency_ms=-1, rtt_ms=-1, level=level,
                        listen=self.sink.listen_idx is not None, paused=False)
        return dict(state=cur.state, device=cur.device_name,
                    rate=cur.stream_rate or 0, ch=cur.stream_channels or 0,
                    rx=cur.rx_packets, lost=cur.lost_packets,
                    latency_ms=cur.latency_us // 1000,
                    rtt_ms=cur.rtt_us // 1000, level=level,
                    listen=self.sink.listen_idx is not None, paused=False)

    def _send_control(self, command: int, name: str):
        with self.lock:
            cur = self.current
        if cur is None or cur.fd < 0:
            log.warning("%s：手机未连接", name)
            return
        try:
            cur.send(encode_frame(T_CONTROL, struct.pack("<BB", command, 0)))
            log.info("已发送 %s", name)
        except OSError:
            log.warning("%s 发送失败（链接已断）", name)

    def start_mic(self):
        self._send_control(1, "START_MIC")

    def stop_mic(self):
        self._send_control(2, "STOP_MIC")

    def toggle_service(self):
        if self.paused:
            self.resume_service()
        else:
            self.pause_service()

    def pause_service(self):
        """停止接收：断开手机、注销蓝牙服务；GUI/进程保持存活。"""
        self.paused = True
        self.hotkey.on_disconnect()
        with self.lock:
            cur = self.current
        if cur is not None:
            try:
                cur.send(encode_frame(T_BYE, encode_bye(dict(reason=0))))
            except OSError:
                pass
            cur.close()
            with self.lock:
                if self.current is cur:
                    self.current = None
        self.unregister_profile()
        log.info("服务已停止接收（GUI 保持运行）")

    def resume_service(self):
        """恢复接收：重新注册蓝牙服务，手机会自动重连。"""
        self.paused = False
        self._reregister_loop()
        log.info("服务已恢复接收")

    def set_listen(self, on: bool) -> bool:
        return self.sink.set_listen(on)

    def quit_all(self):
        self.quit.set()
        self.loop.quit()

    def _on_bluez_name_change(self, conn, sender, path, iface, signal, params):
        name, old, new = params.unpack()
        if new and new != old and not self.paused:  # org.bluez 重新上线
            log.info("检测到 bluetoothd 变更，重新注册服务")
            GLib.timeout_add_seconds(2, self._reregister_loop)
        return

    def _reregister_loop(self):
        if self.quit.is_set():
            return GLib.SOURCE_REMOVE
        try:
            self._call_register()
            self.profile_registered = True
            log.info("蓝牙服务已补注册 UUID=%s channel=%d",
                     SERVICE_UUID, BT_CHANNEL)
            return GLib.SOURCE_REMOVE
        except GLib.Error as e:
            log.info("补注册未就绪，2 s 后重试: %s", e)
            return GLib.SOURCE_CONTINUE

    # ---- 生命周期 ----
    def run(self):
        self.sink.unload_stale()
        if not self.sink.ensure_modules():
            log.error("音频不可用：只起蓝牙，手机连上也无声")
        tries = 0
        while True:
            try:
                self.register_profile()
                break
            except GLib.Error as e:
                tries += 1
                if tries >= 30:
                    log.error("注册蓝牙服务失败: %s", e)
                    raise SystemExit(1)
                log.info("bluetoothd 未就绪，2 s 后重试 (%d/30)", tries)
                time.sleep(2)

        self.loop = loop = GLib.MainLoop()

        # bluetoothd 重启会清掉我们的注册：监听 org.bluez 重新上线即补注册
        self.bus.signal_subscribe(
            None, "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", "org.bluez", 0,
            self._on_bluez_name_change)

        def on_term(*_):
            self.quit.set()
            loop.quit()
        signal.signal(signal.SIGINT, on_term)
        signal.signal(signal.SIGTERM, on_term)

        try:
            from micpick_gui import TrayGUI
            TrayGUI(self)
            log.info("托盘界面已启动")
        except Exception:
            log.warning("GUI 初始化失败，进入无界面模式:\n%s",
                        traceback.format_exc())
        try:
            loop.run()
        finally:
            self.unregister_profile()
            self.hotkey.shutdown()
            self.sink.shutdown()
            log.info("已退出")


HOSTNAME = os.uname().nodename.split(".")[0] or "micpick-linux"


def main():
    if "--version" in sys.argv[1:] or "-V" in sys.argv[1:]:
        print(f"micpick-receiver {micpick_version.__version__}")
        return
    # Wayland 下窗口 app_id 取自 prgname，须与 desktop 文件 id 一致才能让
    # dock 正确显示图标
    GLib.set_prgname("micpick")
    GLib.set_application_name("MicPick")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%m-%d %H:%M:%S")
    Receiver().run()


if __name__ == "__main__":
    main()
