#!/usr/bin/env python3
"""用上游官方测试向量（protocol/test-vectors/）验证协议实现的解码与编码。

(a) 逐个 .bin 解码，字段值与 vectors.txt 一致；
(b) 用解码出的字段重新编码，字节与 .bin 完全相同；
(c) 帧同步：垃圾字节 + 完整帧，能重同步且正确跳过垃圾。

向量文件不在仓库内（属上游资产，上游未附许可证）：首次运行时自动从
GitHub 拉取到本地 vectors/（已被 .gitignore 忽略）。
"""

import struct
import sys
import urllib.request
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from micpick_receiver import (  # noqa: E402
    DECODERS, ENCODERS, MAGIC, FrameParser, encode_frame)

VDIR = Path(__file__).parent / "vectors"
VECTOR_BASE = ("https://raw.githubusercontent.com/MahdiyDev/MicPick/main/"
               "protocol/test-vectors")
VECTOR_FILES = [
    "vectors.txt", "hello.bin", "hello_utf8.bin", "hello_ack.bin",
    "stream_start.bin", "stream_start_ack.bin", "stream_stop.bin",
    "control.bin", "audio.bin", "ping.bin", "pong.bin", "stats.bin",
    "bye.bin", "error.bin",
]


def ensure_vectors():
    if (VDIR / "vectors.txt").exists():
        return True
    VDIR.mkdir(parents=True, exist_ok=True)
    print("首次运行：从上游仓库拉取官方测试向量…")
    try:
        for name in VECTOR_FILES:
            urllib.request.urlretrieve(f"{VECTOR_BASE}/{name}", VDIR / name)
        return True
    except OSError as e:
        print(f"拉取失败（离线可手动放置 vectors/*.bin 与 vectors.txt）: {e}")
        return False


def load_vectors():
    vectors = {}
    for line in (VDIR / "vectors.txt").read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 2)
        name, ttype = parts[0], int(parts[1], 16)
        fields = {}
        if len(parts) > 2:
            cur_key = None
            for token in parts[2].split():
                if "=" in token:
                    k, v = token.split("=", 1)
                    cur_key = k
                    fields[k] = v
                elif cur_key:  # 值里的空格（如 device_name=Pixel 8 Pro）
                    fields[cur_key] += " " + token
            for k, v in fields.items():
                if v.startswith("hex:"):
                    fields[k] = bytes.fromhex(v[4:])
                else:
                    try:
                        fields[k] = int(v)
                    except ValueError:
                        pass  # 保持字符串
        vectors[name] = (ttype, fields)
    return vectors


def parse_frame(data: bytes):
    assert data[:2] == MAGIC, "magic 不符"
    assert data[2] == 1, "version 不符"
    mtype = data[3]
    (plen,) = struct.unpack_from("<H", data, 4)
    payload = data[6 : 6 + plen]
    (crc,) = struct.unpack_from("<I", data, 6 + plen)
    assert crc == zlib.crc32(data[: 6 + plen]) & 0xFFFFFFFF, "CRC 不符"
    assert len(data) == 10 + plen, "帧长不符"
    return mtype, payload


def main():
    if not ensure_vectors():
        return 1
    vectors = load_vectors()
    failures = []

    for name, (ttype, fields) in sorted(vectors.items()):
        data = (VDIR / f"{name}.bin").read_bytes()

        # (a) 解码
        mtype, payload = parse_frame(data)
        if mtype != ttype:
            failures.append(f"{name}: type {mtype:#x} != {ttype:#x}")
            continue
        if ttype not in DECODERS:
            failures.append(f"{name}: 未实现的 type {ttype:#x}")
            continue
        got = DECODERS[ttype](payload)

        # data 字段：向量文件里 data 只到 sample_count，编码器需要补齐字段再编码
        want = dict(fields)
        for k in list(want):
            if isinstance(want[k], int):
                got[k] = got.get(k, None)
        mismatch = []
        for k, v in want.items():
            gv = got.get(k)
            if isinstance(gv, int) and isinstance(v, int):
                if gv != v:
                    mismatch.append(f"{k}: got {gv}, want {v}")
            elif gv != v:
                mismatch.append(f"{k}: got {gv!r}, want {v!r}")
        if mismatch:
            failures.append(f"{name} 解码不符: " + "; ".join(mismatch))

        # (b) 重编码字节一致（编码器需要的缺失字段用解码值，本就来自 .bin）
        try:
            re_enc = encode_frame(ttype, ENCODERS[ttype](got))
        except Exception as e:
            failures.append(f"{name} 编码异常: {e}")
            continue
        if re_enc != data:
            failures.append(f"{name} 重编码字节不符:\n  got  {re_enc.hex()}\n  want {data.hex()}")

    # (c) 重同步测试
    hello = (VDIR / "hello.bin").read_bytes()
    junk = bytes(range(256)) + b"\x4d\x50\xff" + b"junkjunk" + hello
    parser = FrameParser()
    frames = parser.feed(junk)
    ok = (len(frames) == 1 and frames[0][1] == 0x01
          and frames[0][2] == parse_frame(hello)[1] and parser.skipped == len(junk) - len(hello))
    if not ok:
        failures.append(f"重同步失败: frames={len(frames)} skipped={parser.skipped}")

    # 分片喂入（模拟字节流）
    parser2 = FrameParser()
    frames2 = []
    for i in range(len(hello)):
        frames2 += parser2.feed(hello[i : i + 1])
    if len(frames2) != 1 or frames2[0][2] != parse_frame(hello)[1]:
        failures.append("逐字节喂入解析失败")

    if failures:
        print("FAIL")
        for f in failures:
            print(" -", f)
        return 1
    print(f"PASS: {len(vectors)} 个官方向量解码+重编码全部字节一致，"
          "重同步与分片解析正常")
    return 0


if __name__ == "__main__":
    sys.exit(main())
