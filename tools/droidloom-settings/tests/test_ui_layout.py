"""Offscreen PySide6 layout, status bar, resize grip, and wrapping tests."""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6 import QtCore, QtGui, QtWidgets

from droidloom_settings.backend.apk_parser import ApkMetadata
from droidloom_settings.ui.apk_install_dialog import (
    ApkInstallDialog,
    format_install_success,
    parse_install_progress,
    translate_install_progress,
)
from droidloom_settings.ui.main_window import MainWindow
from droidloom_settings.ui.widgets import (
    BusyProgressBar,
    CollapsibleSection,
    DragResizeHandle,
    LoadingSpinner,
    StatusIndicator,
    apply_window_theme,
    wait_all_workers,
    wrap_resizable,
)


def _get_app() -> QtWidgets.QApplication:
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(["test"])
    return app


class UiLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _get_app()

    def test_status_indicator_has_no_pill_background(self) -> None:
        ind = StatusIndicator("运行中", "ok")
        self.assertEqual(ind.text(), "运行中")
        self.assertEqual(ind.tone(), "ok")
        ss = ind.label().styleSheet()
        self.assertIn("background: transparent", ss)
        self.assertNotIn("border-radius", ss)
        ind.set_status("异常", "err")
        self.assertEqual(ind.text(), "异常")
        self.assertEqual(ind.tone(), "err")
        pm = ind.grab()
        self.assertFalse(pm.isNull())

    def test_main_window_bottom_status_bar_and_resize(self) -> None:
        win = MainWindow()
        try:
            win.show()
            self.app.processEvents()
            self.assertFalse(hasattr(win, "top_state_pill"))
            self.assertEqual(win.page_overview.findChildren(QtWidgets.QFrame, "statTile"), [])
            sb = win.statusBar()
            self.assertIsNotNone(sb)
            self.assertTrue(sb.isSizeGripEnabled())

            win._on_status_updated(
                "running",
                {
                    "ready": True,
                    "android_version": "17",
                    "memory_bytes": 1024 * 1024 * 512,
                    "processes": 42,
                    "app_processes": 5,
                    "adb_ok": True,
                },
            )
            self.app.processEvents()
            self.assertEqual(win.status_indicator.text(), "运行中")
            self.assertIn("Android 17", win.status_detail_lbl.full_text())
            self.assertIn("ADB 已连接", win.status_detail_lbl.full_text())

            win._on_status_updated("stopped", {"adb_ok": False})
            self.assertEqual(win.status_indicator.text(), "已停止")
            self.assertIn("容器未运行", win.status_detail_lbl.full_text())

            for w, h in ((560, 420), (1380, 900)):
                win.resize(w, h)
                self.app.processEvents()
                self.assertEqual(win.width(), w)
                self.assertEqual(win.height(), h)

            for i in range(win.nav.count()):
                win.nav.setCurrentRow(i)
                self.app.processEvents()
        finally:
            win.close()
            wait_all_workers(3000)
            self.app.processEvents()

    def test_network_mode_hint_wraps_without_clipping(self) -> None:
        win = MainWindow(initial_page="network")
        try:
            win.show()
            for width, height in ((1100, 760), (560, 640)):
                win.resize(width, height)
                self.app.processEvents()
                for mode in ("nat", "bridge", "host", "offline"):
                    idx = win.page_network.net_mode_combo.findData(mode)
                    self.assertGreaterEqual(idx, 0)
                    win.page_network.net_mode_combo.setCurrentIndex(idx)
                    self.app.processEvents()
                    lbl = win.page_network.mode_hint_lbl
                    self.assertTrue(lbl.isVisible())
                    self.assertTrue(len(lbl.text()) > 0)
                    need_h = lbl.heightForWidth(max(80, lbl.width()))
                    self.assertGreaterEqual(
                        lbl.height(),
                        need_h - 1,
                        f"mode_hint_lbl clipped for mode={mode} at width={width}: height={lbl.height()} < need={need_h}",
                    )
        finally:
            win.close()
            wait_all_workers(3000)
            self.app.processEvents()

    def test_network_mode_controls_and_bridge_dhcp_ui(self) -> None:
        win = MainWindow(initial_page="network")
        try:
            win.show()
            win.resize(1100, 760)
            self.app.processEvents()
            net = win.page_network

            for mode in ("nat", "offline"):
                net.net_mode_combo.setCurrentIndex(net.net_mode_combo.findData(mode))
                self.app.processEvents()
                self.assertTrue(net.apply_live_rules_btn.isVisible())
                self.assertTrue(net.apply_live_rules_btn.isEnabled())
                self.assertTrue(net.cell_ip_edit.isVisible())

            net.net_mode_combo.setCurrentIndex(net.net_mode_combo.findData("host"))
            self.app.processEvents()
            self.assertFalse(net.apply_live_rules_btn.isVisible())
            self.assertFalse(net.cell_ip_edit.isVisible())

            net.net_mode_combo.setCurrentIndex(net.net_mode_combo.findData("bridge"))
            self.app.processEvents()
            self.assertFalse(net.bridge_combo.isEditable())
            self.assertFalse(net.apply_live_rules_btn.isVisible())
            self.assertFalse(net.cell_ip_edit.isVisible())
            self.assertTrue(net.bridge_dhcp_lbl.isVisible())
            self.assertIn("DHCP", net.bridge_dhcp_lbl.text())
            self.assertFalse(net.bridge_static_ip_chk.isChecked())
            self.assertFalse(net.bridge_adb_ip_edit.isVisible())

            net.bridge_static_ip_chk.setChecked(True)
            self.app.processEvents()
            self.assertTrue(net.bridge_adb_ip_edit.isVisible())
        finally:
            win.close()
            wait_all_workers(3000)
            self.app.processEvents()

    def test_drag_resize_handle_and_wrap_resizable(self) -> None:
        table = QtWidgets.QTableWidget(2, 2)
        box = wrap_resizable(table, default_height=150, min_height=88, max_height=500)
        box.resize(400, 220)
        box.show()
        self.app.processEvents()

        handle: DragResizeHandle = box.resize_handle  # type: ignore[attr-defined]
        self.assertEqual(table.minimumHeight(), 150)
        self.assertEqual(table.maximumHeight(), 150)
        self.assertFalse(handle.grab().isNull())

        # Simulate vertical drag +70px
        press = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonPress,
            QtCore.QPointF(390, 8),
            QtCore.QPointF(390, 8),
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        move = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove,
            QtCore.QPointF(390, 78),
            QtCore.QPointF(390, 78),
            QtCore.Qt.MouseButton.NoButton,
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        release = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonRelease,
            QtCore.QPointF(390, 78),
            QtCore.QPointF(390, 78),
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.MouseButton.NoButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        handle.mousePressEvent(press)
        handle.mouseMoveEvent(move)
        handle.mouseReleaseEvent(release)
        self.assertEqual(table.minimumHeight(), 150 + 70)
        self.assertEqual(table.maximumHeight(), 150 + 70)

        # Double-click resets back to default_height
        dbl = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonDblClick,
            QtCore.QPointF(390, 8),
            QtCore.QPointF(390, 8),
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        handle.mouseDoubleClickEvent(dbl)
        self.assertEqual(table.minimumHeight(), 150)
        self.assertEqual(table.maximumHeight(), 150)
        box.close()

    def test_apk_install_dialog_instantiates_and_resizes(self) -> None:
        dlg = ApkInstallDialog([])
        try:
            dlg.show()
            dlg.resize(420, 360)
            self.app.processEvents()
            self.assertTrue(dlg.isSizeGripEnabled())
        finally:
            dlg.close()
            wait_all_workers(3000)

    def test_loading_spinner_busy_progress_and_disabled_qss(self) -> None:
        host = QtWidgets.QWidget()
        try:
            apply_window_theme(host)
            qss = host.styleSheet()
            self.assertNotIn("opacity:", qss)
            self.assertIn('QPushButton[role="primary"]:disabled', qss)

            lay = QtWidgets.QVBoxLayout(host)
            spinner = LoadingSpinner(16, host)
            bar = BusyProgressBar(host)
            lay.addWidget(spinner)
            lay.addWidget(bar)
            host.resize(260, 120)
            host.show()
            self.app.processEvents()

            spinner.start()
            bar.set_busy(True)
            self.app.processEvents()
            self.assertTrue(spinner.is_running())
            self.assertTrue(spinner._timer.isActive())
            self.assertTrue(bar.is_busy())
            self.assertTrue(bar._timer.isActive())
            self.assertFalse(spinner.grab().isNull())
            self.assertFalse(bar.grab().isNull())

            bar.set_busy(False)
            bar.set_tone("ok")
            bar.set_progress(42, active=True)
            self.app.processEvents()
            self.assertFalse(bar.is_busy())
            self.assertTrue(bar._timer.isActive())
            self.assertEqual(bar.value(), 42)
            self.assertFalse(bar.grab().isNull())

            bar.set_progress(100, active=False)
            self.app.processEvents()
            self.assertFalse(bar._timer.isActive())
            self.assertFalse(bar.grab().isNull())

            section = CollapsibleSection("详情", summary="摘要", expanded=False, parent=host)
            section.body_layout().addWidget(QtWidgets.QLabel("内部内容"))
            lay.addWidget(section)
            self.app.processEvents()
            self.assertFalse(section.is_expanded())
            section.set_expanded(True)
            self.app.processEvents()
            self.assertTrue(section.is_expanded())
            self.assertTrue(section._body.isVisible())

            host.hide()
            self.app.processEvents()
            self.assertFalse(spinner._timer.isActive())
            self.assertFalse(bar._timer.isActive())
            spinner.stop()
        finally:
            host.close()

    def test_apk_install_dialog_loading_progress_states(self) -> None:
        self.assertEqual(
            parse_install_progress("Writing APK to Android: 42% (25.2 / 60.0 MiB)"),
            ("正在写入安装包...", "已传输 25.2 / 60.0 MiB", 42),
        )
        self.assertEqual(
            parse_install_progress("APK transferred; Android is verifying and installing... (75%)"),
            ("正在校验并安装...", "安装包已写入完成，Android 正在校验与编译优化...", 75),
        )
        self.assertEqual(
            translate_install_progress("Android is ready. Installing the APK (up to 115 seconds)..."),
            ("正在安装应用...", "Android 已就绪，正在传输并安装 APK..."),
        )
        self.assertIn("应用安装成功", format_install_success("APK installed successfully; ..."))

        dlg = ApkInstallDialog([])
        try:
            dlg.current_meta = ApkMetadata(
                path=Path("/tmp/demo.apk"),
                file_size=60 * 1024 * 1024,
                valid_zip=True,
                package="com.example.demo",
                label="Demo App",
                version_name="2.0",
                version_code=200,
                permissions=[
                    "android.permission.CAMERA",
                    "android.permission.INTERNET",
                    "com.example.demo.permission.MIPUSH_RECEIVE",
                ],
            )
            dlg._perm_infos = [
                info
                for info in __import__(
                    "droidloom_settings.backend.permissions", fromlist=["describe_permissions"]
                ).describe_permissions(dlg.current_meta.permissions)
            ]
            dlg._render_permissions()
            dlg._set_perm_title(f"应用权限 ({len(dlg._perm_infos)})")

            dlg.show()
            dlg.resize(560, 440)
            self.app.processEvents()
            self.assertFalse(dlg.progress_card.isVisible())
            self.assertFalse(dlg.details_section.is_expanded())
            self.assertFalse(dlg.permissions_section.is_expanded())

            # Plain-language permission names by default; raw names only when toggled on
            self.assertIn("拍摄照片和录制视频", dlg.perm_view.toPlainText())
            self.assertNotIn("android.permission.CAMERA", dlg.perm_view.toPlainText())
            dlg.show_raw_perm_chk.setChecked(True)
            self.app.processEvents()
            self.assertIn("android.permission.CAMERA", dlg.perm_view.toPlainText())

            dlg._begin_install_ui()
            self.app.processEvents()
            self.assertTrue(dlg.progress_card.isVisible())
            self.assertTrue(dlg.spinner.isVisible())
            self.assertTrue(dlg.spinner.is_running())
            self.assertTrue(dlg.progress_bar.isVisible())
            self.assertEqual(dlg.progress_bar.value(), 2)
            self.assertEqual(dlg.percent_label.text(), "2%")
            self.assertFalse(dlg.install_btn.isEnabled())
            self.assertEqual(dlg.install_btn.text(), "正在安装...")
            self.assertFalse(dlg.close_btn.isEnabled())

            dlg._on_progress("Preparing APK install... (5%)")
            self.assertEqual(dlg.progress_bar.value(), 5)
            self.assertEqual(dlg.percent_label.text(), "5%")

            dlg._on_progress("Writing APK to Android: 42% (25.2 / 60.0 MiB)")
            self.assertEqual(dlg.progress_bar.value(), 42)
            self.assertEqual(dlg.percent_label.text(), "42%")
            self.assertIn("25.2 / 60.0 MiB", dlg.status_label.text())

            dlg._on_progress("APK transferred; Android is verifying and installing... (75%)")
            dlg._install_started_at = time.monotonic() - 6.0
            dlg._on_elapsed_tick()
            self.app.processEvents()
            self.assertEqual(dlg.progress_bar.value(), 75)
            self.assertEqual(dlg.percent_label.text(), "75%")
            self.assertEqual(dlg.stage_label.text(), "正在校验并安装...")
            self.assertIn("Play 保护机制", dlg.status_label.text())
            self.assertIn("已用时", dlg.elapsed_label.text())

            # Verify progress_card and labels are never clipped even with both sections expanded at min size
            dlg.details_section.set_expanded(True)
            dlg.permissions_section.set_expanded(True)
            for size in ((560, 440), (480, 360)):
                dlg.resize(*size)
                self.app.processEvents()
                self.assertGreaterEqual(
                    dlg.progress_card.height(),
                    dlg.progress_card.minimumSizeHint().height() - 1,
                )
                self.assertGreaterEqual(
                    dlg.stage_label.height(),
                    dlg.stage_label.minimumSizeHint().height() - 1,
                )
                self.assertGreaterEqual(
                    dlg.status_label.height(),
                    dlg.status_label.heightForWidth(max(80, dlg.status_label.width())) - 1,
                )

            dlg._on_install_ok(SimpleNamespace(message="APK installed successfully"))
            self.app.processEvents()
            self.assertFalse(dlg.spinner.is_running())
            self.assertFalse(dlg.spinner.isVisible())
            self.assertFalse(dlg.progress_bar.is_busy())
            self.assertEqual(dlg.progress_bar.value(), 100)
            self.assertEqual(dlg.percent_label.text(), "100%")
            self.assertTrue(dlg.install_btn.isEnabled())
            self.assertTrue(dlg.close_btn.isEnabled())
            self.assertTrue(dlg.launch_btn.isVisible())
            self.assertEqual(dlg.stage_label.text(), "安装完成")

            dlg._begin_install_ui()
            dlg._on_install_err("INSTALL_FAILED")
            self.app.processEvents()
            self.assertFalse(dlg.spinner.is_running())
            self.assertFalse(dlg.progress_bar.isVisible())
            self.assertEqual(dlg.percent_label.text(), "")
            self.assertEqual(dlg.stage_label.text(), "安装失败")
            self.assertEqual(dlg.status_label.text(), "INSTALL_FAILED")
            self.assertEqual(dlg.install_btn.text(), "重试安装")
            self.assertTrue(dlg.install_btn.isEnabled())
            self.assertTrue(dlg.close_btn.isEnabled())
        finally:
            dlg.close()
            wait_all_workers(3000)

    def test_integration_hardware_and_storage_controls_layout(self) -> None:
        win = MainWindow(initial_page="integration")
        try:
            win.show()
            for width, height in ((1100, 760), (560, 640)):
                win.resize(width, height)
                self.app.processEvents()
                integ = win.page_integration
                self.assertGreaterEqual(integ.clipboard_sync_combo.count(), 3)
                self.assertGreaterEqual(integ.host_brightness_combo.count(), 3)
                for lbl in (integ.clipboard_hint_lbl, integ.bridge_hint_lbl):
                    self.assertTrue(lbl.isVisible())
                    need_h = lbl.heightForWidth(max(80, lbl.width()))
                    self.assertGreaterEqual(lbl.height(), need_h - 1)

            hw = win.page_hardware
            self.assertGreaterEqual(hw.audio_volume_mode_combo.count(), 4)
            self.assertEqual(hw.cpu_quota_spin.specialValueText(), "不限")
            self.assertEqual(hw.swap_max_spin.specialValueText(), "不限")
            self.assertEqual(hw.cpu_weight_spin.value(), 100)
            self.assertEqual(hw.io_weight_spin.value(), 100)
            hw._apply_effective_limits_to_ui(
                {
                    "MemoryHigh": "13276307456",
                    "MemoryMax": "16595382272",
                    "MemorySwapMax": "infinity",
                    "TasksMax": "8192",
                    "CPUQuotaPerSecUSec": "infinity",
                    "AllowedCPUs": "",
                    "CPUWeight": "[not set]",
                    "IOWeight": "[not set]",
                }
            )
            self.assertEqual(hw.mem_high_spin.value(), 12661)
            self.assertEqual(hw.mem_max_spin.value(), 15827)
            self.assertEqual(hw.tasks_max_spin.value(), 8192)

            disp = win.page_display
            disp._highlight_rotation("lock", 1)
            self.assertEqual(disp.rot_buttons[1].property("role"), "primary")
            self.assertEqual(disp.rot_buttons[0].property("role"), "")
            self.assertEqual(disp.free_rot_btn.property("role"), "")
            disp._highlight_rotation("free", 0)
            self.assertEqual(disp.free_rot_btn.property("role"), "primary")
            self.assertTrue(all(b.property("role") == "" for b in disp.rot_buttons.values()))

            st = win.page_storage
            self.assertFalse(hasattr(st, "share_user_chk"))
            self.assertFalse(hasattr(st, "xdg_table"))
            self.assertEqual(st.add_recommended_btn.text(), "添加推荐目录")
        finally:
            win.close()
            wait_all_workers(3000)
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
