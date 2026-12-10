#!/usr/bin/env python3
"""外挂语言包：i18n/<lang>.json 提供 UI 字符串，新增语言=丢一个 json 文件进来。

语言偏好持久化在 ~/.config/micpick/config.json（"lang" 字段，缺省 auto=按系统
locale 探测）。缺失的 key 回落到英语，再回落到 key 本身。
"""

import json
import locale
import os

BASE = os.path.dirname(os.path.abspath(__file__))
I18N_DIR = os.path.join(BASE, "i18n")
CONFIG_DIR = os.path.expanduser("~/.config/micpick")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
FALLBACK = "en"


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def available():
    """扫描语言包 → {code: 显示名}。"""
    out = {}
    if os.path.isdir(I18N_DIR):
        for fn in sorted(os.listdir(I18N_DIR)):
            if not fn.endswith(".json"):
                continue
            code = fn[:-5]
            try:
                with open(os.path.join(I18N_DIR, fn), encoding="utf-8") as f:
                    out[code] = json.load(f).get("_name", code)
            except (OSError, json.JSONDecodeError):
                out[code] = code
    return out


def detect():
    langs = available()
    want = load_config().get("lang")
    if want in langs:
        return want
    try:
        syslang = locale.getlocale()[0] or ""
    except ValueError:
        syslang = ""
    syslang = syslang or os.environ.get("LANG", "")
    if syslang.lower().startswith("zh") and "zh_CN" in langs:
        return "zh_CN"
    return FALLBACK if FALLBACK in langs else next(iter(langs), FALLBACK)


class I18N:
    def __init__(self):
        self.lang = None
        self._dict = {}
        self._fb = {}
        self.set_lang(detect())

    def _load(self, lang):
        path = os.path.join(I18N_DIR, lang + ".json")
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            d.pop("_name", None)
            return d
        except (OSError, json.JSONDecodeError):
            return {}

    def set_lang(self, lang):
        self.lang = lang
        self._dict = self._load(lang)
        self._fb = self._load(FALLBACK) if lang != FALLBACK else {}
        cfg = load_config()
        cfg["lang"] = lang
        save_config(cfg)

    def t(self, key):
        return self._dict.get(key) or self._fb.get(key) or key
