#!/usr/bin/env python3
"""MicPick 托盘 GUI（GTK3 + Ayatana AppIndicator）。

托盘常驻：断连=去色 logo、连接=彩色 logo。菜单/面板按服务状态切换动作；
停止服务≠退出：停止只暂停接收（GUI 存活），退出在托盘右键。
多语言：i18n/ 目录外挂语言包，面板底部可切换，偏好存 ~/.config/micpick/。
"""

import os

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import Gtk, GLib, AyatanaAppIndicator3  # noqa: E402

import i18n  # noqa: E402

ICON_IDLE = "micpick-idle"  # 灰度版（项目 assets/ 目录）
ICON_ON = "micpick"         # 原图

STATE_LABEL_KEYS = {
    "LISTENING": "state.LISTENING",
    "READY": "state.READY",
    "STREAMING": "state.STREAMING",
    "PAUSED": "state.PAUSED",
}


class TrayGUI:
    def __init__(self, recv):
        self.recv = recv
        self.i18n = i18n.I18N()
        self.t = self.i18n.t
        self._listen_toggling = False  # 防止程序化 set_active 误触发 toggled
        self._svc_toggling = False

        self.ind = AyatanaAppIndicator3.Indicator.new(
            "micpick", ICON_IDLE,
            AyatanaAppIndicator3.IndicatorCategory.HARDWARE)
        self.ind.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
        self.ind.set_title("MicPick")
        # 显式图标目录：不依赖系统主题扫描，图标文件就在项目 assets/ 里
        self.ind.set_icon_theme_path(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets"))
        self.ind.set_menu(self._build_menu())
        self.win = self._build_window()
        self.win.show_all()
        self._peak = 0.0  # 电平条峰值保持
        GLib.timeout_add_seconds(1, self._refresh)
        GLib.timeout_add(100, self._tick_level)

    # ---- 菜单 ----
    def _build_menu(self):
        m = Gtk.Menu()

        self.mi_panel = Gtk.MenuItem()
        self.mi_panel.connect("activate", lambda *_: self._show_win())
        m.append(self.mi_panel)

        m.append(Gtk.SeparatorMenuItem())

        self.mi_svc = Gtk.MenuItem()
        self.mi_svc.connect("activate", lambda *_: self.recv.toggle_service())
        m.append(self.mi_svc)

        self.mi_start = Gtk.MenuItem()
        self.mi_start.connect("activate", lambda *_: self.recv.start_mic())
        m.append(self.mi_start)

        self.mi_stop = Gtk.MenuItem()
        self.mi_stop.connect("activate", lambda *_: self.recv.stop_mic())
        m.append(self.mi_stop)

        m.append(Gtk.SeparatorMenuItem())

        self.mi_listen = Gtk.CheckMenuItem()
        self.mi_listen.set_active(False)
        self.mi_listen.connect("toggled", self._on_listen)
        m.append(self.mi_listen)

        m.append(Gtk.SeparatorMenuItem())

        self.mi_exit = Gtk.MenuItem()
        self.mi_exit.connect("activate", lambda *_: self.recv.quit_all())
        m.append(self.mi_exit)

        m.show_all()
        self._retranslate_menu()
        return m

    def _on_listen(self, mi):
        if self._listen_toggling:
            return
        on = mi.get_active()
        if not self.recv.set_listen(on):  # 失败回拨
            self._listen_toggling = True
            mi.set_active(not on)
            self._listen_toggling = False

    # ---- 状态窗口 ----
    def _build_window(self):
        w = Gtk.Window()
        w.set_default_size(380, 330)
        w.set_resizable(False)
        w.connect("delete-event", lambda *_: w.hide_on_delete() or True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                      margin_top=14, margin_bottom=14,
                      margin_start=16, margin_end=16)
        w.add(box)

        grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        box.add(grid)

        def row(i, name_key):
            k = Gtk.Label(halign=Gtk.Align.START)
            v = Gtk.Label(halign=Gtk.Align.START)
            v.get_style_context().add_class("dim-label")
            grid.attach(k, 0, i, 1, 1)
            grid.attach(v, 1, i, 1, 1)
            return k, v

        self.lbl_keys = {}
        self.lbl = {}
        for i, key in enumerate(("lbl.state", "lbl.device", "lbl.fmt",
                                 "lbl.packets", "lbl.latency", "lbl.listen")):
            k, v = row(i, key)
            self.lbl_keys[key] = k
            self.lbl[key] = v

        # 实时电平条（100ms 刷新，带峰值保持衰减）
        k = Gtk.Label(halign=Gtk.Align.START)
        self.lbl_keys["lbl.level"] = k
        self.lvlbar = Gtk.LevelBar(min_value=0.0, max_value=1.0)
        self.lvlbar.set_size_request(210, 10)
        self.lvlbar.set_hexpand(True)
        self.lvlbar.add_offset_value("low", 0.65)   # 65% 以上变橙
        self.lvlbar.add_offset_value("high", 0.88)  # 88% 以上变红（削波预警）
        grid.attach(k, 0, 6, 1, 1)
        grid.attach(self.lvlbar, 1, 6, 1, 1)

        # 服务开关：标签随状态切换（停止接收 ↔ 恢复接收），GUI 不退出
        self.btn_svc = Gtk.Button()
        self.btn_svc.set_tooltip_text("")
        self.btn_svc.connect("clicked", lambda *_: self.recv.toggle_service())
        box.add(self.btn_svc)

        # 语言切换：外挂语言包即插即用，改完即时生效并持久化
        lang_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                           halign=Gtk.Align.END)
        self.lbl_lang = Gtk.Label(halign=Gtk.Align.START)
        self.lang_combo = Gtk.ComboBoxText()
        for code, name in i18n.available().items():
            self.lang_combo.append(code, name)
        self.lang_combo.set_active_id(self.i18n.lang)
        self.lang_combo.connect("changed", self._on_lang_changed)
        lang_box.add(self.lbl_lang)
        lang_box.add(self.lang_combo)
        box.add(lang_box)

        self.win = w  # 先挂到 self 再翻译（_retranslate 需要设窗口标题）
        self._retranslate()
        return w

    def _on_lang_changed(self, combo):
        code = combo.get_active_id()
        if code and code != self.i18n.lang:
            self.i18n.set_lang(code)
            self._retranslate()

    def _retranslate(self):
        """语言切换/初始化时刷新窗口与菜单的所有静态文案。"""
        self.win.set_title(self.t("panel.title"))
        for key, widget in self.lbl_keys.items():
            widget.set_text(self.t(key))
        self.lbl_lang.set_text(self.t("lbl.lang"))
        self.btn_svc.set_tooltip_text(self.t("btn.stop_tip"))
        self._retranslate_menu()
        self._refresh_service_controls(self.recv.snapshot())

    def _retranslate_menu(self):
        """托盘菜单文案（菜单先于窗口构建，需可独立执行）。"""
        s = self.recv.snapshot()
        self.mi_svc.set_label(self.t("menu.service_start" if s["paused"]
                                     else "menu.service_stop"))
        self.mi_panel.set_label(self.t("menu.open_panel"))
        self.mi_start.set_label(self.t("menu.start_mic"))
        self.mi_stop.set_label(self.t("menu.stop_mic"))
        self.mi_listen.set_label(self.t("menu.listen"))
        self.mi_exit.set_label(self.t("menu.exit"))

    def _show_win(self):
        if self.win.get_visible():
            # Wayland 不允许客户端强制 raise 已映射窗口：先隐藏再重映射，
            # 新映射的窗口会被排到最前
            self.win.hide()
            GLib.idle_add(self.win.show_all)
            return
        self.win.show_all()
        self.win.present()

    # ---- 服务开关状态（按钮/菜单随状态切换） ----
    def _refresh_service_controls(self, s):
        paused = s["paused"]
        self.btn_svc.set_label(self.t("btn.start" if paused else "btn.stop"))
        ctx = self.btn_svc.get_style_context()
        for cls, want in (("destructive-action", not paused),
                          ("suggested-action", paused)):
            if want:
                ctx.add_class(cls)
            else:
                ctx.remove_class(cls)
        self.mi_svc.set_label(self.t("menu.service_start" if paused
                                     else "menu.service_stop"))

    # ---- 每秒刷新 ----
    def _refresh(self):
        s = self.recv.snapshot()
        paused = s["paused"]
        streaming = s["state"] == "STREAMING"
        connected = s["state"] in ("READY", "STREAMING")

        self.lbl["lbl.state"].set_text(self.t(STATE_LABEL_KEYS.get(
            s["state"], "state.none")))
        self.lbl["lbl.device"].set_text(s["device"] if connected else "—")
        self.lbl["lbl.fmt"].set_text(
            f'{s["rate"]} Hz · {s["ch"]} ch' if streaming else "—")
        self.lbl["lbl.packets"].set_text(
            f'{s["rx"]} / {s["lost"]}' if streaming else "—")
        lat = (self.t("state.measuring") if s["latency_ms"] < 0
               else f'{s["latency_ms"]} ms')
        self.lbl["lbl.latency"].set_text(
            f'{lat} / {s["rtt_ms"]} ms' if streaming else "—")
        self.lbl["lbl.listen"].set_text(
            self.t("listen.on") if s["listen"] else self.t("listen.off"))

        self._refresh_service_controls(s)
        self.mi_start.set_sensitive(connected)
        self.mi_stop.set_sensitive(connected)
        self.mi_listen.set_sensitive(not paused)

        self.ind.set_icon_full(ICON_ON if connected else ICON_IDLE, "MicPick")

        if s["listen"] != self.mi_listen.get_active():
            self._listen_toggling = True
            self.mi_listen.set_active(s["listen"])
            self._listen_toggling = False
        return GLib.SOURCE_CONTINUE

    # ---- 电平条（100ms，峰值保持自然回落） ----
    def _tick_level(self):
        lvl = self.recv.snapshot()["level"]
        self._peak = max(lvl, self._peak * 0.78)
        self.lvlbar.set_value(min(1.0, self._peak))
        return GLib.SOURCE_CONTINUE
