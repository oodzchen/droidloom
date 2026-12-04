"""Standalone compact APK Installer dialog used when opening .apk files from desktop/file manager."""

from __future__ import annotations

import html
import re
import time
from pathlib import Path

from PySide6 import QtCore, QtWidgets

from ..backend.apk_parser import ApkMetadata, inspect_apk
from ..backend.control_client import ControlClient, ControlError
from ..backend.host_runtime import start_droidloom
from ..backend.permissions import (
    PermissionInfo,
    describe_permissions,
    summarize_permissions,
)
from .widgets import (
    BusyProgressBar,
    CollapsibleSection,
    ElidingLabel,
    LoadingSpinner,
    StatusIndicator,
    WorkerThread,
    WrappingLabel,
    apply_window_theme,
    compute_theme_tokens,
    format_bytes,
    make_form_layout,
    pixmap_from_bytes,
    set_button_role,
    set_pill_tone,
    wait_all_workers,
)

_PLAY_PROTECT_HINT = "（Android 正在校验与编译优化；如弹出 Play 保护机制窗口请前往确认）"
_PERCENT_RE = re.compile(r"(\d{1,3})%")
_BYTES_PARENS_RE = re.compile(r"\(([^()]+/[^()]+)\)")


def parse_install_progress(raw: str) -> tuple[str, str, int | None]:
    """Parse droidloomd/runtime progress string into (stage_title, detail_text, percent)."""
    text = raw.strip()
    lower = text.lower()

    pct: int | None = None
    m_pct = _PERCENT_RE.search(text)
    if m_pct:
        pct = max(0, min(100, int(m_pct.group(1))))

    if "checking android runtime" in lower or "preparing apk install" in lower:
        return "准备安装...", "正在校验安装包与 Android 运行时...", pct if pct is not None else 5
    if "writing apk to android" in lower:
        m_bytes = _BYTES_PARENS_RE.search(text)
        detail = f"已传输 {m_bytes.group(1)}" if m_bytes else "正在将安装包写入 Android..."
        return "正在写入安装包...", detail, pct
    if "apk transferred" in lower or "verifying and installing" in lower:
        return (
            "正在校验并安装...",
            "安装包已写入完成，Android 正在校验与编译优化...",
            pct if pct is not None else 75,
        )
    if "waiting for android" in lower or "android boot phase" in lower:
        return "正在启动 Android...", text, pct if pct is not None else 3
    if "未运行" in text or "启动" in text:
        return "正在启动 Droidloom...", text, pct if pct is not None else 2
    if "installing the apk" in lower:
        return "正在安装应用...", "Android 已就绪，正在传输并安装 APK...", pct
    return "正在安装应用...", text or "正在处理安装请求...", pct


def translate_install_progress(raw: str) -> tuple[str, str]:
    """Map droidloomd/runtime progress strings into localized (stage_title, detail_text)."""
    stage, detail, _pct = parse_install_progress(raw)
    return stage, detail


def format_install_success(raw: str) -> str:
    """Format droidloomd install success message cleanly in Chinese."""
    text = raw.strip()
    if not text or "apk installed successfully" in text.lower():
        return "应用安装成功，桌面应用列表将自动刷新。"
    return text


def render_permissions_html(
    infos: list[PermissionInfo],
    show_raw: bool,
    tokens: dict[str, str],
    empty_note: str = "该安装包未声明额外权限。",
) -> str:
    """Render grouped, palette-aware HTML for human-readable Android permissions."""
    if not infos:
        return (
            f"<div style='color:{tokens['muted_text']}; padding:6px 2px;'>"
            f"{html.escape(empty_note)}</div>"
        )

    is_dark = tokens.get("is_dark") == "1"
    warn_fg = "#fbbf24" if is_dark else "#b45309"
    warn_bg = "rgba(245, 158, 11, 36)" if is_dark else "rgba(217, 119, 6, 24)"
    normal_fg = "#7dd3fc" if is_dark else "#0369a1"
    muted = tokens["muted_text"]
    border = tokens["border_subtle"]

    groups: list[tuple[str, str, list[PermissionInfo]]] = [
        ("敏感权限", warn_fg, [i for i in infos if i.sensitive]),
        (
            "常规权限",
            normal_fg,
            [i for i in infos if not i.sensitive and i.category not in ("应用内部与组件通信", "厂商推送与角标")],
        ),
        (
            "应用内部与推送组件",
            muted,
            [i for i in infos if not i.sensitive and i.category in ("应用内部与组件通信", "厂商推送与角标")],
        ),
    ]

    blocks: list[str] = []
    for heading, color, items in groups:
        if not items:
            continue
        blocks.append(
            f"<div style='margin:6px 0 4px 0; font-weight:600; color:{color};'>"
            f"{html.escape(heading)}（{len(items)}）</div>"
        )
        for idx, info in enumerate(items):
            badge = (
                f"<span style='background:{warn_bg}; color:{warn_fg}; "
                f"padding:1px 5px; border-radius:4px; font-size:11px;'>"
                f"{html.escape(info.category)}</span> "
                if info.sensitive
                else f"<span style='color:{muted}; font-size:11px;'>[{html.escape(info.category)}]</span> "
            )
            raw_line = (
                f"<div style='color:{muted}; font-family:monospace; font-size:11px; margin-top:2px;'>"
                f"{html.escape(info.raw)}</div>"
                if show_raw
                else ""
            )
            sep = f"border-bottom:1px solid {border};" if idx + 1 < len(items) else ""
            blocks.append(
                f"<div style='padding:5px 2px; {sep}'>"
                f"<div>{badge}<b>{html.escape(info.title)}</b></div>"
                f"<div style='color:{muted}; font-size:12px; margin-top:2px;'>"
                f"{html.escape(info.description)}</div>"
                f"{raw_line}"
                f"</div>"
            )
    return "".join(blocks)


class ApkInstallDialog(QtWidgets.QDialog):
    """Compact GUI installer for one or more APK files."""

    open_settings_requested = QtCore.Signal()

    def __init__(self, apk_paths: list[Path], parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.apk_paths = apk_paths
        self.current_index = 0
        self.client = ControlClient()
        self.worker: WorkerThread | None = None
        self.current_meta: ApkMetadata | None = None
        self._perm_infos: list[PermissionInfo] = []
        self._perm_empty_note = "该安装包未声明额外权限。"
        self._installing = False
        self._install_started_at: float | None = None
        self._base_status_text = ""
        self._current_percent = 0
        self._show_protect_hint = True
        self._install_state_summary = "检查中..."

        self._elapsed_timer = QtCore.QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._on_elapsed_tick)

        self.setWindowTitle("安装 APK")
        self.setSizeGripEnabled(True)
        self.setMinimumSize(480, 360)
        self.resize(560, 440)
        apply_window_theme(self)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        # Fixed top header with icon & compact summary
        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(12)
        self.icon_label = QtWidgets.QLabel()
        self.icon_label.setFixedSize(56, 56)
        hdr.addWidget(self.icon_label)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(2)
        self.title_label = ElidingLabel("正在解析 APK...")
        f = self.title_label.font()
        f.setPointSize(f.pointSize() + 3)
        f.setBold(True)
        self.title_label.setFont(f)
        info_col.addWidget(self.title_label)

        self.summary_label = ElidingLabel("", muted=True)
        info_col.addWidget(self.summary_label)

        self.pkg_label = ElidingLabel("", muted=True)
        self.pkg_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        info_col.addWidget(self.pkg_label)
        hdr.addLayout(info_col, 1)
        root.addLayout(hdr)

        # Compatibility & runtime status indicators
        badges = QtWidgets.QHBoxLayout()
        badges.setSpacing(16)
        self.compat_pill = StatusIndicator("检查架构...", "neutral")
        self.runtime_pill = StatusIndicator("检查 Droidloom 状态...", "neutral")
        badges.addWidget(self.compat_pill)
        badges.addWidget(self.runtime_pill)
        badges.addStretch(1)
        root.addLayout(badges)

        # Scrollable middle area with collapsible sections
        self.content_scroll = QtWidgets.QScrollArea(self)
        self.content_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.content_scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self.content_scroll.viewport().setAutoFillBackground(False)

        scroll_body = QtWidgets.QWidget()
        scroll_body.setStyleSheet("background: transparent;")
        scroll_lay = QtWidgets.QVBoxLayout(scroll_body)
        scroll_lay.setContentsMargins(0, 0, 0, 0)
        scroll_lay.setSpacing(8)

        # Collapsible details & install options (collapsed by default)
        self.details_section = CollapsibleSection(
            "应用详情与安装选项",
            summary="",
            expanded=False,
            parent=scroll_body,
        )
        form = make_form_layout()
        self.path_label = WrappingLabel("", muted=True)
        self.sdk_label = WrappingLabel("—", muted=True)
        self.installed_label = WrappingLabel("检查中...", muted=True)
        self.user_spin = QtWidgets.QSpinBox()
        self.user_spin.setRange(0, 999)
        self.user_spin.setValue(0)
        self.user_spin.valueChanged.connect(lambda _v: self._update_details_summary())
        form.addRow("路径:", self.path_label)
        form.addRow("架构:", self.sdk_label)
        form.addRow("状态:", self.installed_label)
        form.addRow("用户:", self.user_spin)
        self.details_section.body_layout().addLayout(form)

        self.auto_start_chk = QtWidgets.QCheckBox("未运行时自动启动")
        self.auto_start_chk.setChecked(True)
        self.details_section.body_layout().addWidget(self.auto_start_chk)
        scroll_lay.addWidget(self.details_section)

        # Collapsible human-readable permissions list (collapsed by default)
        self.permissions_section = CollapsibleSection(
            "应用权限 (0)",
            summary="无需特殊权限",
            expanded=False,
            parent=scroll_body,
        )
        perm_ctrl = QtWidgets.QHBoxLayout()
        perm_ctrl.setContentsMargins(0, 0, 0, 0)
        perm_ctrl.addStretch(1)
        self.show_raw_perm_chk = QtWidgets.QCheckBox("显示原始技术权限名")
        self.show_raw_perm_chk.toggled.connect(lambda _checked: self._render_permissions())
        perm_ctrl.addWidget(self.show_raw_perm_chk)
        self.permissions_section.body_layout().addLayout(perm_ctrl)

        self.perm_view = QtWidgets.QTextBrowser()
        self.perm_view.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.perm_view.setOpenLinks(False)
        self.perm_view.setMinimumHeight(140)
        self.perm_view.setMaximumHeight(240)
        self.perm_view.setStyleSheet("QTextBrowser { background: transparent; }")
        self.permissions_section.body_layout().addWidget(self.perm_view)
        scroll_lay.addWidget(self.permissions_section)

        scroll_lay.addStretch(1)
        self.content_scroll.setWidget(scroll_body)
        root.addWidget(self.content_scroll, 1)

        # Fixed bottom progress card (never squeezed by middle content)
        self.progress_card = QtWidgets.QFrame()
        self.progress_card.setObjectName("subCard")
        self.progress_card.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Minimum,
        )
        prog_lay = QtWidgets.QVBoxLayout(self.progress_card)
        prog_lay.setContentsMargins(12, 10, 12, 10)
        prog_lay.setSpacing(6)

        prog_hdr = QtWidgets.QHBoxLayout()
        prog_hdr.setSpacing(8)
        self.spinner = LoadingSpinner(16, self.progress_card)
        prog_hdr.addWidget(self.spinner)

        self.stage_label = QtWidgets.QLabel("")
        stage_font = self.stage_label.font()
        stage_font.setBold(True)
        self.stage_label.setFont(stage_font)
        prog_hdr.addWidget(self.stage_label)
        prog_hdr.addStretch(1)

        self.percent_label = QtWidgets.QLabel("")
        pct_font = self.percent_label.font()
        pct_font.setBold(True)
        self.percent_label.setFont(pct_font)
        prog_hdr.addWidget(self.percent_label)

        self.elapsed_label = QtWidgets.QLabel("")
        self.elapsed_label.setProperty("muted", True)
        prog_hdr.addWidget(self.elapsed_label)
        prog_lay.addLayout(prog_hdr)

        self.progress_bar = BusyProgressBar(self.progress_card)
        prog_lay.addWidget(self.progress_bar)

        self.status_label = WrappingLabel("", muted=True)
        self.status_label.setVisible(False)
        prog_lay.addWidget(self.status_label)

        self.progress_card.setVisible(False)
        root.addWidget(self.progress_card)

        # Fixed bottom action buttons
        btns = QtWidgets.QHBoxLayout()
        btns.setSpacing(8)
        self.settings_btn = QtWidgets.QPushButton("设置")
        self.settings_btn.clicked.connect(self._on_open_settings)
        btns.addWidget(self.settings_btn)
        btns.addStretch(1)

        self.launch_btn = QtWidgets.QPushButton("打开")
        self.launch_btn.setVisible(False)
        self.launch_btn.clicked.connect(self._on_launch)
        btns.addWidget(self.launch_btn)

        self.install_btn = set_button_role(QtWidgets.QPushButton("安装"), "primary")
        self.install_btn.setDefault(True)
        self.install_btn.clicked.connect(self._on_install)
        btns.addWidget(self.install_btn)

        self.close_btn = QtWidgets.QPushButton("关闭")
        self.close_btn.clicked.connect(self.reject)
        btns.addWidget(self.close_btn)
        root.addLayout(btns)

        self._load_current()

    def _set_perm_title(self, text: str) -> None:
        self.permissions_section.set_title(text)

    def _render_permissions(self) -> None:
        tokens = compute_theme_tokens(self.palette())
        html_doc = render_permissions_html(
            self._perm_infos,
            self.show_raw_perm_chk.isChecked(),
            tokens,
            empty_note=self._perm_empty_note,
        )
        self.perm_view.setHtml(html_doc)

    def _update_header_summary(self) -> None:
        meta = self.current_meta
        if not meta or meta.is_split_bundle or meta.parse_error:
            self.summary_label.setText("")
            return
        ver = meta.version_name or "—"
        if meta.version_code is not None:
            ver = f"{ver} ({meta.version_code})"
        parts = [f"版本 {ver}", format_bytes(meta.file_size), self._install_state_summary]
        self.summary_label.setText("  ·  ".join(parts))

    def _update_details_summary(self) -> None:
        meta = self.current_meta
        if not meta:
            self.details_section.set_summary("")
            return
        abis = ", ".join(meta.abis) if meta.abis else "Pure DEX"
        sdk = f"minSdk {meta.min_sdk or '?'}"
        self.details_section.set_summary(f"{abis} · {sdk} · 用户 {self.user_spin.value()}")

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))
        if self.progress_card.layout() is not None:
            self.progress_card.layout().invalidate()
            self.progress_card.updateGeometry()

    def _stage_prefix(self) -> str:
        if len(self.apk_paths) > 1:
            return f"({self.current_index + 1}/{len(self.apk_paths)}) "
        return ""

    def _elapsed_seconds(self) -> int:
        if self._install_started_at is None:
            return 0
        return max(0, int(time.monotonic() - self._install_started_at))

    def _refresh_active_status(self) -> None:
        secs = self._elapsed_seconds()
        text = self._base_status_text
        if self._show_protect_hint and secs >= 5 and _PLAY_PROTECT_HINT not in text:
            text = f"{text}\n{_PLAY_PROTECT_HINT}" if text else _PLAY_PROTECT_HINT
        self._set_status(text)

    def _on_elapsed_tick(self) -> None:
        if not self._installing:
            return
        self.elapsed_label.setText(f"已用时 {self._elapsed_seconds()} 秒")
        self._refresh_active_status()

    def _on_progress(self, raw: str) -> None:
        stage, detail, pct = parse_install_progress(raw)
        self.stage_label.setText(f"{self._stage_prefix()}{stage}")
        self._base_status_text = detail
        self._show_protect_hint = "正在写入安装包" not in stage
        if pct is not None:
            self._current_percent = max(self._current_percent, pct)
            self.progress_bar.set_progress(self._current_percent, active=True)
            self.percent_label.setText(f"{self._current_percent}%")
        else:
            self.progress_bar.set_busy(True)
            self.percent_label.setText("")
        self._refresh_active_status()

    def _begin_install_ui(self) -> None:
        self._installing = True
        self._install_started_at = time.monotonic()
        self._base_status_text = "正在检查 Droidloom 运行状态..."
        self._current_percent = 2
        self._show_protect_hint = True

        self.progress_card.setVisible(True)
        self.spinner.setVisible(True)
        self.spinner.start()
        self.progress_bar.set_tone("accent")
        self.progress_bar.setVisible(True)
        self.progress_bar.set_progress(2, active=True)

        self.stage_label.setText(f"{self._stage_prefix()}准备安装...")
        self.percent_label.setText("2%")
        self.elapsed_label.setText("已用时 0 秒")
        self._set_status(self._base_status_text)
        set_pill_tone(self.runtime_pill, "正在安装...", "info")

        self.launch_btn.setVisible(False)
        self.install_btn.setEnabled(False)
        self.install_btn.setText("正在安装...")
        self.user_spin.setEnabled(False)
        self.auto_start_chk.setEnabled(False)
        self.close_btn.setEnabled(False)
        self.close_btn.setToolTip("安装进行中，请稍候...")
        self._elapsed_timer.start()

    def _on_open_settings(self) -> None:
        self.open_settings_requested.emit()

    def _load_current(self) -> None:
        if not self.apk_paths:
            self.title_label.setText("未提供 APK 文件")
            self.summary_label.setText("")
            self.pkg_label.setText("")
            self.install_btn.setEnabled(False)
            self._perm_infos = []
            self._perm_empty_note = "尚未选择任何 APK 文件。"
            self._set_perm_title("应用权限 (0)")
            self.permissions_section.set_summary("无需特殊权限")
            self._render_permissions()
            return
        path = self.apk_paths[self.current_index]
        meta = inspect_apk(path)
        self.current_meta = meta
        self.icon_label.setPixmap(pixmap_from_bytes(meta.icon_bytes, 56))
        self.path_label.setText(f"{path} ({format_bytes(meta.file_size)})")

        if len(self.apk_paths) > 1:
            self.setWindowTitle(
                f"安装 APK ({self.current_index + 1}/{len(self.apk_paths)})"
            )

        if meta.is_split_bundle:
            self.title_label.setText(path.name)
            self.summary_label.setText(format_bytes(meta.file_size))
            self.pkg_label.setText(meta.bundle_reason)
            set_pill_tone(self.compat_pill, "不支持的拆分包", "err")
            self.install_btn.setEnabled(False)
            self._perm_infos = []
            self._perm_empty_note = meta.bundle_reason
            self._set_perm_title("应用权限 (0)")
            self.permissions_section.set_summary("不支持的拆分包")
            self._render_permissions()
        elif meta.parse_error:
            self.title_label.setText(path.name)
            self.summary_label.setText(format_bytes(meta.file_size))
            self.pkg_label.setText(meta.parse_error)
            set_pill_tone(self.compat_pill, "解析失败", "err")
            self.install_btn.setEnabled(False)
            self._perm_infos = []
            self._perm_empty_note = meta.parse_error
            self._set_perm_title("应用权限 (0)")
            self.permissions_section.set_summary("解析失败")
            self._render_permissions()
        else:
            self.title_label.setText(meta.label or meta.package or path.name)
            self.pkg_label.setText(f"包名: {meta.package or '未知'}")
            self._install_state_summary = "检查中..."
            self._update_header_summary()
            sdk = f"minSdk {meta.min_sdk or '?'} / targetSdk {meta.target_sdk or '?'}"
            abis = ", ".join(meta.abis) if meta.abis else "无原生库 (Pure DEX)"
            self.sdk_label.setText(f"{sdk} | ABI: {abis}")
            set_pill_tone(
                self.compat_pill,
                meta.abi_status_message,
                "ok" if meta.abi_compatible else "err",
            )
            self.install_btn.setEnabled(True)
            if not meta.abi_compatible:
                self.install_btn.setText("仍尝试安装")

            self._perm_infos = describe_permissions(meta.permissions)
            self._perm_empty_note = "该安装包未声明特殊权限。"
            self._set_perm_title(f"应用权限 ({len(self._perm_infos)})")
            self.permissions_section.set_summary(summarize_permissions(self._perm_infos))
            self._render_permissions()

        self._update_details_summary()
        self._refresh_runtime_state()

    def _refresh_runtime_state(self) -> None:
        def probe():
            st = self.client.status()
            existing = None
            if st.state == "running" and self.current_meta and self.current_meta.package:
                try:
                    existing = self.client.application_details(
                        self.current_meta.package, user=self.user_spin.value()
                    )
                except ControlError:
                    existing = None
            return st, existing

        def done(res):
            st, existing = res
            if st.state == "running":
                set_pill_tone(self.runtime_pill, "Droidloom 运行中", "ok")
            else:
                set_pill_tone(self.runtime_pill, "Droidloom 未运行", "warn")
            if existing:
                ver = existing.get("version", "未知")
                self.installed_label.setText(f"已安装版本 {ver}（将保留数据更新）")
                self._install_state_summary = f"更新安装（当前 {ver}）"
            elif st.state == "running":
                self.installed_label.setText("全新安装")
                self._install_state_summary = "全新安装"
            else:
                self.installed_label.setText("需启动后检查")
                self._install_state_summary = "待启动检查"
            self._update_header_summary()

        self._probe_worker = WorkerThread(probe)
        self._probe_worker.finished_ok.connect(done)
        self._probe_worker.finished_err.connect(
            lambda err: set_pill_tone(self.runtime_pill, f"状态未知: {err}", "warn")
        )
        self._probe_worker.start()

    def _on_install(self) -> None:
        if not self.current_meta or self._installing:
            return
        path = self.current_meta.path
        user = self.user_spin.value()
        auto_start = self.auto_start_chk.isChecked()

        self._begin_install_ui()

        def task(on_progress=None):
            st = self.client.status()
            if st.state != "running":
                if not auto_start:
                    raise ControlError("Droidloom 未运行；请先启动或勾选自动启动。")
                if on_progress:
                    on_progress("Droidloom 未运行，正在启动 Android 运行时...")
                ok, msg = start_droidloom()
                if not ok:
                    raise ControlError(f"启动 Droidloom 失败：{msg}")
            return self.client.install_apk(path, user=user, on_progress=on_progress)

        self.worker = WorkerThread(task, pass_progress=True)
        self.worker.progress_msg.connect(self._on_progress)
        self.worker.finished_ok.connect(self._on_install_ok)
        self.worker.finished_err.connect(self._on_install_err)
        self.worker.start()

    def _finish_install_controls(self) -> None:
        self._installing = False
        self._elapsed_timer.stop()
        self.spinner.stop()
        self.spinner.setVisible(False)
        self.user_spin.setEnabled(True)
        self.auto_start_chk.setEnabled(True)
        self.close_btn.setEnabled(True)
        self.close_btn.setToolTip("")

    def _on_install_ok(self, resp) -> None:
        secs = self._elapsed_seconds()
        self._finish_install_controls()

        self._current_percent = 100
        self.progress_bar.set_tone("ok")
        self.progress_bar.set_progress(100, active=False)
        self.progress_bar.setVisible(True)

        self.stage_label.setText(f"{self._stage_prefix()}安装完成")
        self.percent_label.setText("100%")
        self.elapsed_label.setText(f"耗时 {secs} 秒")
        self._set_status(format_install_success(resp.message))
        set_pill_tone(self.runtime_pill, "安装完成", "ok")

        if self.current_meta and self.current_meta.package:
            self.launch_btn.setVisible(True)
        if self.current_index + 1 < len(self.apk_paths):
            self.current_index += 1
            self.install_btn.setEnabled(True)
            self.install_btn.setText("继续安装下一个")
            self._load_current()
        else:
            self.install_btn.setText("重新安装")
            self.install_btn.setEnabled(True)

    def _on_install_err(self, err: str) -> None:
        secs = self._elapsed_seconds()
        self._finish_install_controls()

        self.progress_bar.set_busy(False)
        self.progress_bar.setVisible(False)
        self.stage_label.setText(f"{self._stage_prefix()}安装失败")
        self.percent_label.setText("")
        self.elapsed_label.setText(f"耗时 {secs} 秒")
        self._set_status(err)
        set_pill_tone(self.runtime_pill, "安装失败", "err")
        self.install_btn.setText("重试安装")
        self.install_btn.setEnabled(True)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.PaletteChange:
            apply_window_theme(self)
            self._render_permissions()

    def done(self, result: int) -> None:
        self._elapsed_timer.stop()
        self.spinner.stop()
        self.progress_bar.set_busy(False)
        for attr in ("worker", "_probe_worker"):
            th = getattr(self, attr, None)
            if th is not None and th.isRunning():
                th.wait(3000)
        wait_all_workers(3000)
        super().done(result)

    def _on_launch(self) -> None:
        if not self.current_meta or not self.current_meta.package:
            return
        pkg = self.current_meta.package
        user = self.user_spin.value()
        self.launch_btn.setEnabled(False)
        self.launch_btn.setText("正在启动...")

        def do_launch():
            return self.client.launch(pkg, user=user)

        def ok(_r) -> None:
            self.launch_btn.setEnabled(True)
            self.launch_btn.setText("打开")
            self.progress_card.setVisible(True)
            self.stage_label.setText("已启动")
            self.percent_label.setText("")
            self.elapsed_label.setText("")
            self._set_status(f"已启动 {pkg}")

        def err(e: str) -> None:
            self.launch_btn.setEnabled(True)
            self.launch_btn.setText("打开")
            self.progress_card.setVisible(True)
            self.stage_label.setText("启动失败")
            self.percent_label.setText("")
            self.elapsed_label.setText("")
            self._set_status(f"启动失败: {e}")

        self.worker = WorkerThread(do_launch)
        self.worker.finished_ok.connect(ok)
        self.worker.finished_err.connect(err)
        self.worker.start()
