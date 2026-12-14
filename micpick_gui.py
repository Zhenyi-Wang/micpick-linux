#!/usr/bin/env python3
"""MicPick 托盘 GUI（GTK3 + Ayatana AppIndicator）。

托盘常驻：断连=去色 logo、连接=彩色 logo。菜单/面板按服务状态切换动作；
停止服务≠退出：停止只暂停接收（GUI 存活），退出在托盘右键。
多语言：i18n/ 目录外挂语言包，面板底部可切换，偏好存 ~/.config/micpick/。
"""

import os
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import Gtk, Gdk, GLib, AyatanaAppIndicator3  # noqa: E402

import i18n  # noqa: E402
import micpick_hotkey  # noqa: E402
import micpick_update  # noqa: E402
import micpick_version  # noqa: E402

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

        self._ui_lock = False  # 防止程序化控件变更触发保存
        self.settings_win = None  # 独立设置窗口，首次打开时构建
        self._hotkey_keys = list(recv.hotkey.config["keys"])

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
        if not i18n.load_config().get("start_minimized", False):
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
        w.set_default_size(380, 300)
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

        # 底部：设置（齿轮）+ 服务开关；标签随状态切换（停止接收 ↔ 恢复接收）
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_settings = Gtk.Button()
        self.btn_settings.add(Gtk.Image.new_from_icon_name(
            "preferences-system", Gtk.IconSize.BUTTON))
        self.btn_settings.connect("clicked", lambda *_: self._show_settings())
        bottom.pack_start(self.btn_settings, False, False, 0)
        self.btn_svc = Gtk.Button()
        self.btn_svc.connect("clicked", lambda *_: self.recv.toggle_service())
        bottom.pack_end(self.btn_svc, False, False, 0)
        box.add(bottom)

        self.win = w  # 先挂到 self 再翻译（_retranslate 需要设窗口标题）
        self._retranslate()
        return w

    def _on_lang_changed(self, combo):
        if self._ui_lock:
            return
        code = combo.get_active_id()
        if code and code != self.i18n.lang:
            self.i18n.set_lang(code)
            self._retranslate()

    def _retranslate(self):
        """语言切换/初始化时刷新窗口与菜单的所有静态文案。"""
        self.win.set_title(
            f'{self.t("panel.title")} · v{micpick_version.__version__}')
        for key, widget in self.lbl_keys.items():
            widget.set_text(self.t(key))
        self.btn_settings.set_tooltip_text(self.t("btn.settings_tip"))
        self.btn_svc.set_tooltip_text(self.t("btn.stop_tip"))
        self._retranslate_menu()
        if self.settings_win is not None:
            self._retranslate_settings()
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

    # ---- 独立设置窗口 ----
    def _show_settings(self):
        if self.settings_win is None:
            self._build_settings()
        if self.settings_win.get_visible():
            self.settings_win.hide()
            GLib.idle_add(self.settings_win.show_all)
            return
        self._sync_hotkey_widgets()
        self.settings_win.show_all()
        self.settings_win.present()

    def _build_settings(self):
        w = Gtk.Window()
        w.set_default_size(400, 540)
        w.set_resizable(False)
        w.set_transient_for(self.win)
        w.connect("delete-event", lambda *_: w.hide_on_delete() or True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=16, margin_bottom=16,
                      margin_start=18, margin_end=18)
        w.add(box)

        self.set_lbl_section = Gtk.Label(xalign=0)
        self.set_lbl_section.get_style_context().add_class("heading")
        self.set_tip_icon = Gtk.Image.new_from_icon_name(
            "dialog-information-symbolic", Gtk.IconSize.MENU)
        section_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        section_row.pack_start(self.set_lbl_section, False, False, 0)
        section_row.pack_start(self.set_tip_icon, False, False, 0)
        box.add(section_row)

        grid = Gtk.Grid(column_spacing=14, row_spacing=10)
        box.add(grid)

        def label_row(i):
            lbl = Gtk.Label(xalign=0)
            grid.attach(lbl, 0, i, 1, 1)
            return lbl

        # 手机按钮 → 系统快捷键
        self.set_lbl_enabled = label_row(0)
        self.sw_enabled = Gtk.Switch(halign=Gtk.Align.START)
        self.sw_enabled.connect("notify::active", self._on_hotkey_toggle)
        grid.attach(self.sw_enabled, 1, 0, 1, 1)

        self.set_lbl_keys = label_row(1)
        keyrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_keys = Gtk.Button()
        self.btn_keys.connect("clicked", self._record_keys)
        self.btn_record = Gtk.Button()
        self.btn_record.connect("clicked", self._record_keys)
        keyrow.pack_start(self.btn_keys, False, False, 0)
        keyrow.pack_start(self.btn_record, False, False, 0)
        grid.attach(keyrow, 1, 1, 1, 1)

        self.set_lbl_mode = label_row(2)
        self.mode_combo = Gtk.ComboBoxText()
        self.mode_combo.connect("changed", self._on_hotkey_option)
        grid.attach(self.mode_combo, 1, 2, 1, 1)

        self.set_lbl_test = label_row(3)
        testrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_test = Gtk.Button()
        self.btn_test.connect("clicked", self._on_test)
        self.lbl_test_tip = Gtk.Label(xalign=0)
        self.lbl_test_tip.get_style_context().add_class("dim-label")
        testrow.pack_start(self.btn_test, False, False, 0)
        testrow.pack_start(self.lbl_test_tip, False, False, 0)
        grid.attach(testrow, 1, 3, 1, 1)

        self.lbl_perm_tip = Gtk.Label(xalign=0, wrap=True)
        self.lbl_perm_tip.get_style_context().add_class("dim-label")
        self.lbl_perm_tip.set_no_show_all(True)
        grid.attach(self.lbl_perm_tip, 0, 4, 2, 1)

        # 高级（默认折叠）
        self.exp_adv = Gtk.Expander()
        adv = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                      margin_start=14, margin_top=6)
        self.set_lbl_maxhold = Gtk.Label(xalign=0)
        self.spin_hold = Gtk.SpinButton.new_with_range(5, 600, 5)
        self.spin_hold.connect("value-changed", self._on_hotkey_option)
        self.lbl_secs = Gtk.Label(xalign=0)
        adv.pack_start(self.set_lbl_maxhold, False, False, 0)
        adv.pack_start(self.spin_hold, False, False, 0)
        adv.pack_start(self.lbl_secs, False, False, 0)
        self.exp_adv.add(adv)
        box.add(self.exp_adv)

        box.add(Gtk.Separator())

        # 界面：语言 + 启动时最小化
        ui_grid = Gtk.Grid(column_spacing=14, row_spacing=10)
        self.set_lbl_lang = Gtk.Label(xalign=0)
        self.lang_combo = Gtk.ComboBoxText()
        for code, name in i18n.available().items():
            self.lang_combo.append(code, name)
        self.lang_combo.connect("changed", self._on_lang_changed)
        ui_grid.attach(self.set_lbl_lang, 0, 0, 1, 1)
        ui_grid.attach(self.lang_combo, 1, 0, 1, 1)

        self.set_lbl_minimized = Gtk.Label(xalign=0)
        self.sw_minimized = Gtk.Switch(halign=Gtk.Align.START)
        self.sw_minimized.connect("notify::active", self._on_start_minimized)
        ui_grid.attach(self.set_lbl_minimized, 0, 1, 1, 1)
        ui_grid.attach(self.sw_minimized, 1, 1, 1, 1)
        box.add(ui_grid)

        # 错误提示（默认隐藏）
        self.lbl_err = Gtk.Label(xalign=0, wrap=True)
        self.lbl_err.get_style_context().add_class("error")
        self.lbl_err.set_no_show_all(True)
        box.add(self.lbl_err)

        box.add(Gtk.Separator())

        # 版本与更新
        upd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_version = Gtk.Label(xalign=0,
                                     label=f"MicPick v{micpick_version.__version__}")
        self.lbl_version.get_style_context().add_class("dim-label")
        self.btn_check = Gtk.Button()
        self.btn_check.connect("clicked", self._on_check_update)
        upd_row.pack_start(self.lbl_version, False, False, 0)
        upd_row.pack_end(self.btn_check, False, False, 0)
        box.add(upd_row)

        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_update = Gtk.Label(xalign=0, wrap=True)
        self.lbl_update.get_style_context().add_class("dim-label")
        self.btn_apply = Gtk.Button()
        self.btn_apply.connect("clicked", self._on_apply_update)
        self.btn_apply.set_no_show_all(True)
        act_row.pack_start(self.lbl_update, False, False, 0)
        act_row.pack_end(self.btn_apply, False, False, 0)
        box.add(act_row)

        self.btn_close = Gtk.Button(halign=Gtk.Align.END)
        self.btn_close.connect("clicked", lambda *_: w.hide())
        box.add(self.btn_close)

        self.settings_win = w
        self._retranslate_settings()
        self._sync_hotkey_widgets()

    def _retranslate_settings(self):
        if self.settings_win is None:
            return
        self.settings_win.set_title(self.t("settings.title"))
        self.set_lbl_section.set_text(self.t("settings.hotkey_section"))
        tip = self.t("settings.hotkey_section_tip")
        self.set_tip_icon.set_tooltip_text(tip)
        self.set_lbl_section.set_tooltip_text(tip)
        self.set_lbl_enabled.set_text(self.t("settings.enabled"))
        self.set_lbl_keys.set_text(self.t("settings.keys"))
        self.set_lbl_mode.set_text(self.t("settings.mode"))
        self.set_lbl_test.set_text(self.t("settings.test_row"))
        self.btn_record.set_label(self.t("settings.record"))
        self.btn_test.set_label(self.t("settings.test"))
        self.lbl_test_tip.set_text(self.t("settings.test_tip"))
        self.lbl_perm_tip.set_text(self.t("settings.perm_tip"))
        self.exp_adv.set_label(self.t("settings.advanced"))
        self.set_lbl_maxhold.set_text(self.t("settings.max_hold"))
        self.lbl_secs.set_text(self.t("settings.seconds"))
        self.set_lbl_lang.set_text(self.t("lbl.lang"))
        self.set_lbl_minimized.set_text(self.t("settings.start_minimized"))
        self.set_lbl_minimized.set_tooltip_text(
            self.t("settings.start_minimized_tip"))
        self.btn_close.set_label(self.t("settings.close"))
        self.btn_check.set_label(self.t("settings.check_update"))
        self.btn_apply.set_label(self.t("settings.update_now"))

        self._ui_lock = True
        try:
            mode = self.recv.hotkey.config["mode"]
            self.mode_combo.remove_all()
            self.mode_combo.append("hold", self.t("settings.mode.hold"))
            self.mode_combo.append("tap", self.t("settings.mode.tap"))
            self.mode_combo.set_active_id(mode)
            self.lang_combo.set_active_id(self.i18n.lang)
        finally:
            self._ui_lock = False
        self._update_keys_button()

    def _sync_hotkey_widgets(self):
        cfg = self.recv.hotkey.config
        self._ui_lock = True
        try:
            self._hotkey_keys = list(cfg["keys"])
            self.sw_enabled.set_active(bool(cfg["enabled"]))
            self.mode_combo.set_active_id(cfg["mode"])
            self.spin_hold.set_value(float(cfg["max_hold_secs"]))
            self.sw_minimized.set_active(
                bool(i18n.load_config().get("start_minimized", False)))
        finally:
            self._ui_lock = False
        self._update_keys_button()
        self._update_hotkey_sensitive()
        self._update_perm_tip()
        self._set_error(self.recv.hotkey.last_error)

    def _update_perm_tip(self):
        """设备可读性提示：只对自行读 /dev/input 的目标软件有意义。"""
        lbl = getattr(self, "lbl_perm_tip", None)
        if lbl is None:
            return
        show = (bool(self.recv.hotkey.config["enabled"])
                and self.recv.hotkey.session_can_read() is False)
        lbl.set_text(self.t("settings.perm_tip"))
        lbl.set_visible(show)

    def _update_keys_button(self):
        text = micpick_hotkey.display_keys(self._hotkey_keys)
        self.btn_keys.set_label(text or self.t("settings.keys.empty"))

    def _update_hotkey_sensitive(self):
        on = self.sw_enabled.get_active()
        for widget in (self.btn_keys, self.btn_record, self.mode_combo,
                       self.btn_test):
            widget.set_sensitive(on)

    def _set_error(self, text):
        self.lbl_err.set_text(text or "")
        self.lbl_err.set_visible(bool(text))

    def _on_hotkey_toggle(self, switch, _pspec):
        if self._ui_lock:
            return
        if not self._apply_hotkey_config():
            self._ui_lock = True
            switch.set_active(False)
            self._ui_lock = False
        self._update_hotkey_sensitive()

    def _on_hotkey_option(self, *_):
        if self._ui_lock:
            return
        self._apply_hotkey_config()

    def _on_start_minimized(self, switch, _pspec):
        if self._ui_lock:
            return
        cfg = i18n.load_config()
        cfg["start_minimized"] = bool(switch.get_active())
        i18n.save_config(cfg)

    def _apply_hotkey_config(self):
        cfg = {
            "enabled": self.sw_enabled.get_active(),
            "keys": list(self._hotkey_keys),
            "mode": self.mode_combo.get_active_id() or "hold",
            "max_hold_secs": int(self.spin_hold.get_value()),
        }
        ok = self.recv.hotkey.apply_config(cfg)
        if ok:
            saved = i18n.load_config()
            saved["hotkey_bridge"] = cfg
            i18n.save_config(saved)
            self._set_error("")
        else:
            self._set_error(self.recv.hotkey.last_error)
        return ok

    def _on_test(self, *_):
        if self.recv.hotkey.test():
            self._set_error("")
        else:
            self._set_error(self.recv.hotkey.last_error
                            or self.t("settings.error.test"))

    def _record_keys(self, *_):
        d = Gtk.Dialog(title=self.t("settings.rec.title"))
        d.set_transient_for(self.settings_win)
        d.set_modal(True)
        d.set_default_size(380, 150)
        d.add_button(self.t("settings.rec.cancel"), Gtk.ResponseType.CANCEL)
        d.add_button(self.t("settings.rec.ok"), Gtk.ResponseType.OK)
        # 不让 Enter 落到默认按钮上：Enter 用来确认当前捕获的组合
        for btn in d.get_action_area().get_children():
            btn.set_can_default(False)
            btn.set_receives_default(False)

        hint = Gtk.Label(label=self.t("settings.rec.hint"), xalign=0, wrap=True)
        show = Gtk.Label(label=micpick_hotkey.display_keys(self._hotkey_keys))
        show.get_style_context().add_class("title-2")
        d.vbox.pack_start(hint, False, False, 8)
        d.vbox.pack_start(show, False, False, 8)
        d.vbox.show_all()

        state = {"held": [], "last": list(self._hotkey_keys)}

        def on_press(_w, ev):
            kv = ev.keyval
            if kv == Gdk.KEY_Escape:
                d.response(Gtk.ResponseType.CANCEL)
                return True
            if kv in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if state["last"]:
                    d.response(Gtk.ResponseType.OK)
                return True
            name = micpick_hotkey.keysym_to_evdev(Gdk.keyval_name(kv))
            if name and name not in state["held"]:
                state["held"].append(name)
                state["last"] = list(state["held"])
                show.set_text(micpick_hotkey.display_keys(state["last"]))
            return True

        def on_release(_w, ev):
            name = micpick_hotkey.keysym_to_evdev(Gdk.keyval_name(ev.keyval))
            if name in state["held"]:
                state["held"].remove(name)
            return True

        d.connect("key-press-event", on_press)
        d.connect("key-release-event", on_release)
        resp = d.run()
        d.destroy()
        if resp == Gtk.ResponseType.OK and state["last"]:
            self._hotkey_keys = state["last"]
            self._update_keys_button()
            self._apply_hotkey_config()

    # ---- 版本检查与更新 ----
    def _on_check_update(self, *_):
        self.btn_check.set_sensitive(False)
        self.btn_apply.set_visible(False)
        self.lbl_update.set_text(self.t("settings.checking"))
        threading.Thread(target=self._check_worker, daemon=True).start()

    def _check_worker(self):
        try:
            latest = micpick_update.latest_tag()
        except Exception:
            GLib.idle_add(self._check_done, None, True)
            return
        GLib.idle_add(self._check_done, latest, False)

    def _check_done(self, latest, failed):
        self.btn_check.set_sensitive(True)
        if failed:
            self.lbl_update.set_text(self.t("settings.check_failed"))
            return
        cur = micpick_version.__version__
        if latest is None:
            self.lbl_update.set_text(self.t("settings.no_tags"))
            return
        if micpick_update.compare(latest, cur) > 0:
            self.lbl_update.set_text(self.t("settings.new_version") % latest)
            self.btn_apply.set_visible(True)
        else:
            self.lbl_update.set_text(self.t("settings.latest") % cur)

    def _on_apply_update(self, *_):
        d = Gtk.MessageDialog(transient_for=self.settings_win, modal=True,
                              message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.OK_CANCEL)
        d.set_title(self.t("settings.update_confirm_title"))
        d.set_text(self.t("settings.update_confirm_body"))
        resp = d.run()
        d.destroy()
        if resp != Gtk.ResponseType.OK:
            return
        self.btn_check.set_sensitive(False)
        self.btn_apply.set_sensitive(False)
        self.lbl_update.set_text(self.t("settings.updating"))
        threading.Thread(target=self._update_worker, daemon=True).start()

    def _update_worker(self):
        ok, detail = micpick_update.pull()
        if not ok:
            GLib.idle_add(self._update_failed, detail)
            return
        GLib.idle_add(self._update_restart)

    def _update_failed(self, detail):
        self.btn_check.set_sensitive(True)
        self.btn_apply.set_sensitive(True)
        if detail == "not_git":
            self.lbl_update.set_text(self.t("settings.update_not_git"))
        elif detail == "dirty":
            self.lbl_update.set_text(self.t("settings.update_dirty"))
        else:
            self.lbl_update.set_text(self.t("settings.update_failed") % detail)

    def _update_restart(self):
        self.lbl_update.set_text(self.t("settings.update_done"))
        if not micpick_update.restart_service():
            self.lbl_update.set_text(self.t("settings.update_failed")
                                     % "systemctl --user restart")
        return False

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
