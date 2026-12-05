"""Unified 3-tab stealth Root, freeze, and system debloat governance page."""

from __future__ import annotations

from typing import Any, Callable

from PySide6 import QtCore, QtGui, QtWidgets

from ..backend.control_client import ControlClient
from ..backend.privilege_governance import (
    SystemPackageState,
    apply_curated_system_debloat,
    get_max_cached_processes,
    list_third_party_packages,
    query_system_packages_state,
    set_app_frozen,
    set_max_cached_processes,
    set_system_package_enabled,
    trim_background_memory,
)
from .widgets import (
    ElidingLabel,
    StatusIndicator,
    ToggleSwitch,
    WorkerThread,
    pixmap_from_bytes,
    set_button_role,
    set_pill_tone,
    show_message,
    spawn_worker,
)

_INTERNAL_EXCLUDED_PKGS = {
    "com.android.droidloom.home",
    "com.android.droidloom.ime",
}
_KNOWN_DISPLAY_NAMES = {
    "moe.shizuku.privileged.api": "Shizuku",
    "io.github.muntashirakon.AppManager": "App Manager",
}


def _fallback_app_name(package: str) -> str:
    if package in _KNOWN_DISPLAY_NAMES:
        return _KNOWN_DISPLAY_NAMES[package]
    tail = package.rsplit(".", 1)[-1].replace("_", " ").strip()
    return tail or package


def _make_divider() -> QtWidgets.QFrame:
    line = QtWidgets.QFrame()
    line.setObjectName("rowDivider")
    line.setFixedHeight(1)
    return line


def _system_component_pixmap(title: str, size: int = 32) -> QtGui.QPixmap:
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(pm)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.setBrush(QtGui.QColor(100, 116, 139, 44))
    painter.setPen(QtGui.QPen(QtGui.QColor(148, 163, 184, 90), 1.0))
    painter.drawRoundedRect(1, 1, size - 2, size - 2, 8, 8)
    painter.setPen(QtGui.QColor(148, 163, 184, 230))
    font = painter.font()
    font.setBold(True)
    font.setPointSize(max(9, size // 3))
    painter.setFont(font)
    ch = title.strip()[:1].upper() or "S"
    painter.drawText(pm.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, ch)
    painter.end()
    return pm


class PrivilegesPage(QtWidgets.QWidget):
    """Full-height 3-tab list manager for stealth Root, app freeze, and system debloat."""

    FULL_HEIGHT_PAGE = True

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.client = ControlClient()
        self._workers: list[WorkerThread] = []
        self._loaded_once = False
        self._last_report: dict[str, Any] | None = None
        self._app_meta: dict[str, dict[str, Any]] = {}
        self._root_rows: dict[str, dict[str, Any]] = {}
        self._freeze_rows: dict[str, dict[str, Any]] = {}
        self._sys_rows: list[SystemPackageState] = []
        self._debloat_switches: dict[str, ToggleSwitch] = {}

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(20, 12, 20, 14)
        root.setSpacing(10)

        # Top compact status + global search bar
        top_bar = QtWidgets.QHBoxLayout()
        top_bar.setSpacing(10)
        self.root_count_pill = StatusIndicator("隐身 Root: 检测中", "neutral")
        self.security_pill = StatusIndicator("零 su 隔离", "neutral")
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("搜索应用或组件...")
        self.search_edit.setMaximumWidth(230)
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.refresh_priv_btn = QtWidgets.QPushButton("刷新")
        self.refresh_priv_btn.clicked.connect(self.refresh_all)

        top_bar.addWidget(self.root_count_pill)
        top_bar.addWidget(self.security_pill)
        top_bar.addStretch(1)
        top_bar.addWidget(self.search_edit)
        top_bar.addWidget(self.refresh_priv_btn)
        root.addLayout(top_bar)

        # Full-height borderless tab container
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setObjectName("flatTabs")
        self.tabs.setDocumentMode(True)

        # Tab 1: Unified Zygote Stealth Root
        root_tab = QtWidgets.QWidget()
        root_tab_lay = QtWidgets.QVBoxLayout(root_tab)
        root_tab_lay.setContentsMargins(0, 8, 0, 0)
        root_tab_lay.setSpacing(6)
        root_act = QtWidgets.QHBoxLayout()
        root_act.setSpacing(8)
        self.root_tab_summary = QtWidgets.QLabel("已授权 0 项")
        self.root_tab_summary.setProperty("muted", True)
        self.revoke_all_btn = set_button_role(QtWidgets.QPushButton("全部收回"), "danger")
        self.revoke_all_btn.clicked.connect(self._revoke_all_root)
        root_act.addWidget(self.root_tab_summary)
        root_act.addStretch(1)
        root_act.addWidget(self.revoke_all_btn)
        root_tab_lay.addLayout(root_act)

        self.root_scroll, self.root_list_layout = self._make_scroll_list()
        root_tab_lay.addWidget(self.root_scroll, 1)
        self.tabs.addTab(root_tab, "Root")

        # Tab 2: App Freeze
        freeze_tab = QtWidgets.QWidget()
        freeze_tab_lay = QtWidgets.QVBoxLayout(freeze_tab)
        freeze_tab_lay.setContentsMargins(0, 8, 0, 0)
        freeze_tab_lay.setSpacing(6)
        freeze_act = QtWidgets.QHBoxLayout()
        freeze_act.setSpacing(8)
        self.freeze_tab_summary = QtWidgets.QLabel("已冻结 0 项")
        self.freeze_tab_summary.setProperty("muted", True)
        freeze_act.addWidget(self.freeze_tab_summary)
        freeze_act.addStretch(1)
        freeze_tab_lay.addLayout(freeze_act)

        self.freeze_scroll, self.freeze_list_layout = self._make_scroll_list()
        freeze_tab_lay.addWidget(self.freeze_scroll, 1)
        self.tabs.addTab(freeze_tab, "冻结")

        # Tab 3: System Component Disable & Background Cache Cap
        debloat_tab = QtWidgets.QWidget()
        debloat_tab_lay = QtWidgets.QVBoxLayout(debloat_tab)
        debloat_tab_lay.setContentsMargins(0, 8, 0, 0)
        debloat_tab_lay.setSpacing(6)
        debloat_act = QtWidgets.QHBoxLayout()
        debloat_act.setSpacing(8)
        debloat_act.addWidget(QtWidgets.QLabel("后台上限"))
        self.cached_spin = QtWidgets.QSpinBox()
        self.cached_spin.setRange(2, 32)
        self.cached_spin.setValue(6)
        self.apply_cached_btn = set_button_role(QtWidgets.QPushButton("应用"), "primary")
        self.apply_cached_btn.clicked.connect(self._apply_cached_limit)
        self.reset_cached_btn = QtWidgets.QPushButton("默认")
        self.reset_cached_btn.clicked.connect(self._reset_cached_limit)
        self.cached_state_lbl = QtWidgets.QLabel("当前: —")
        self.cached_state_lbl.setProperty("muted", True)
        self.debloat_tab_summary = QtWidgets.QLabel("")
        self.debloat_tab_summary.setProperty("muted", True)
        self.trim_bg_btn = QtWidgets.QPushButton("清理后台")
        self.trim_bg_btn.setToolTip("立即结束闲置/缓存中的 Android 后台进程，保留前台应用与服务")
        self.trim_bg_btn.clicked.connect(self._trim_background_memory)
        self.debloat_apply_btn = set_button_role(QtWidgets.QPushButton("全部停用"), "primary")
        self.debloat_apply_btn.clicked.connect(lambda: self._batch_debloat(True))
        self.debloat_restore_btn = QtWidgets.QPushButton("全部恢复")
        self.debloat_restore_btn.clicked.connect(lambda: self._batch_debloat(False))

        debloat_act.addWidget(self.cached_spin)
        debloat_act.addWidget(self.apply_cached_btn)
        debloat_act.addWidget(self.reset_cached_btn)
        debloat_act.addWidget(self.cached_state_lbl)
        debloat_act.addStretch(1)
        debloat_act.addWidget(self.debloat_tab_summary)
        debloat_act.addWidget(self.trim_bg_btn)
        debloat_act.addWidget(self.debloat_apply_btn)
        debloat_act.addWidget(self.debloat_restore_btn)
        debloat_tab_lay.addLayout(debloat_act)

        self.debloat_scroll, self.debloat_list_layout = self._make_scroll_list()
        debloat_tab_lay.addWidget(self.debloat_scroll, 1)
        self.tabs.addTab(debloat_tab, "停用")

        root.addWidget(self.tabs, 1)

    def _make_scroll_list(self) -> tuple[QtWidgets.QScrollArea, QtWidgets.QVBoxLayout]:
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 6, 4)
        layout.setSpacing(0)
        scroll.setWidget(container)
        return scroll, layout

    def _clear_layout(self, layout: QtWidgets.QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _build_list_row(
        self,
        title: str,
        package: str,
        icon_pixmap: QtGui.QPixmap,
        checked: bool,
        on_toggle: Callable[[bool, ToggleSwitch], None],
        tooltip: str = "",
        enabled: bool = True,
        tone: str = "accent",
    ) -> tuple[QtWidgets.QWidget, ElidingLabel, ElidingLabel, ToggleSwitch]:
        row = QtWidgets.QWidget()
        row.setMinimumHeight(52)
        if tooltip:
            row.setToolTip(tooltip)
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(4, 6, 8, 6)
        lay.setSpacing(12)

        icon_lbl = QtWidgets.QLabel()
        icon_lbl.setFixedSize(32, 32)
        icon_lbl.setPixmap(icon_pixmap)
        lay.addWidget(icon_lbl)

        text_col = QtWidgets.QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        title_lbl = ElidingLabel(title)
        title_font = title_lbl.font()
        title_font.setBold(True)
        title_lbl.setFont(title_font)

        pkg_lbl = ElidingLabel(package, muted=True)
        pkg_font = pkg_lbl.font()
        pkg_font.setPointSize(max(8, pkg_font.pointSize() - 1))
        pkg_lbl.setFont(pkg_font)

        text_col.addWidget(title_lbl)
        text_col.addWidget(pkg_lbl)
        lay.addLayout(text_col, 1)

        sw = ToggleSwitch(checked=checked, tone=tone)
        sw.setEnabled(enabled)
        sw.clicked.connect(lambda state, s=sw: on_toggle(state, s))
        lay.addWidget(sw)

        return row, title_lbl, pkg_lbl, sw

    def ensure_loaded(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh_all()

    def refresh_all(self) -> None:
        self._refresh_privilege_status()
        self._refresh_apps_catalog()
        self._refresh_governance_state()

    def _on_search_changed(self, _text: str) -> None:
        self._rebuild_root_rows()
        self._rebuild_freeze_rows()
        self._rebuild_debloat_rows()

    def set_app_catalog(self, catalog: dict[str, dict[str, Any]]) -> None:
        """Populate cached app names, icons, and frozen flags (used by loader & tests)."""
        self._app_meta = dict(catalog)
        self._rebuild_root_rows()
        self._rebuild_freeze_rows()

    def _refresh_apps_catalog(self) -> None:
        def fetch() -> dict[str, dict[str, Any]]:
            ok_pkgs, pkgs, _msg = list_third_party_packages()
            apps: list[dict[str, Any]] = []
            icons: dict[str, bytes] = {}
            try:
                apps = self.client.list_applications()
                comps = [str(a["component"]) for a in apps if a.get("component")]
                if comps:
                    icons = self.client.application_icons(comps, size=64)
            except Exception:
                apps = []
                icons = {}

            by_pkg: dict[str, dict[str, Any]] = {}
            for app in apps:
                pkg = str(app.get("package", "")).strip()
                if not pkg:
                    continue
                comp = str(app.get("component", "")).strip()
                by_pkg[pkg] = {
                    "name": str(app.get("name", "")).strip() or _fallback_app_name(pkg),
                    "package": pkg,
                    "icon_bytes": icons.get(comp),
                    "disabled": False,
                    "third_party": True,
                }

            if ok_pkgs:
                for pkg, disabled in pkgs:
                    entry = by_pkg.get(pkg)
                    if entry is None:
                        by_pkg[pkg] = {
                            "name": _fallback_app_name(pkg),
                            "package": pkg,
                            "icon_bytes": None,
                            "disabled": disabled,
                            "third_party": True,
                        }
                    else:
                        entry["disabled"] = disabled

            return by_pkg

        spawn_worker(self, self._workers, fetch, self.set_app_catalog)

    def _refresh_privilege_status(self) -> None:
        spawn_worker(
            self,
            self._workers,
            self.client.privilege_status,
            self._render_privilege_report,
            lambda err: set_pill_tone(self.root_count_pill, f"守护进程不可用: {err}", "warn"),
        )

    def _render_privilege_report(self, report: dict[str, Any]) -> None:
        if not report:
            return
        self._last_report = report
        root_cnt = int(report.get("active_root_count", 0))
        no_su = bool(report.get("no_su_enforced", True))
        ro_dbg = bool(report.get("ro_debuggable", False))

        if root_cnt > 0:
            set_pill_tone(self.root_count_pill, f"隐身 Root: {root_cnt} 项", "warn")
        else:
            set_pill_tone(self.root_count_pill, "隐身 Root: 未开启", "ok")

        if no_su and not ro_dbg:
            set_pill_tone(self.security_pill, "零 su 隔离", "ok")
            self.security_pill.setToolTip("容器全局无 su 二进制，ro.debuggable=0")
        else:
            set_pill_tone(self.security_pill, "异常 Root 属性", "err")
            self.security_pill.setToolTip("检测到 /system/*/su 或 ro.debuggable=1")

        self._rebuild_root_rows()

    def _visible_app_entries(self, extra_pkgs: set[str] | None = None) -> list[dict[str, Any]]:
        pkgs = set(self._app_meta.keys())
        if extra_pkgs:
            pkgs |= extra_pkgs
        extra = extra_pkgs or set()

        entries: list[dict[str, Any]] = []
        for pkg in pkgs:
            if pkg in _INTERNAL_EXCLUDED_PKGS and pkg not in extra:
                continue
            meta = self._app_meta.get(pkg, {})
            entries.append(
                {
                    "package": pkg,
                    "name": str(meta.get("name") or _fallback_app_name(pkg)),
                    "icon_bytes": meta.get("icon_bytes"),
                    "disabled": bool(meta.get("disabled", False)),
                }
            )
        return entries

    def _rebuild_root_rows(self) -> None:
        self._clear_layout(self.root_list_layout)
        self._root_rows.clear()

        report = self._last_report or {}
        su_pkgs = {
            str(app.get("package", ""))
            for app in report.get("su_apps", [])
            if app.get("package")
        }
        legacy_root_pkgs = {
            ("moe.shizuku.privileged.api" if t.get("target") == "shizuku" else "io.github.muntashirakon.AppManager")
            for t in report.get("tools", [])
            if t.get("configured_mode") == "root" and t.get("target") in {"shizuku", "app_manager"}
        }
        root_pkgs = su_pkgs | legacy_root_pkgs

        all_entries = self._visible_app_entries(extra_pkgs=root_pkgs)
        total_cnt = len(all_entries)
        enabled_cnt = sum(1 for e in all_entries if e["package"] in root_pkgs)
        self.root_tab_summary.setText(f"已授权 {enabled_cnt} / {total_cnt}")

        query = self.search_edit.text().strip().lower()
        filtered = [
            e
            for e in all_entries
            if not query or query in e["name"].lower() or query in e["package"].lower()
        ]
        filtered.sort(
            key=lambda e: (0 if e["package"] in root_pkgs else 1, e["name"].lower(), e["package"].lower())
        )

        if not filtered:
            self._add_empty_placeholder(self.root_list_layout, query)
            return

        for idx, entry in enumerate(filtered):
            if idx > 0:
                self.root_list_layout.addWidget(_make_divider())
            pkg = entry["package"]
            checked = pkg in root_pkgs
            row, title_lbl, pkg_lbl, sw = self._build_list_row(
                title=entry["name"],
                package=pkg,
                icon_pixmap=pixmap_from_bytes(entry.get("icon_bytes"), 32),
                checked=checked,
                on_toggle=lambda state, s, p=pkg: self._on_root_toggled(p, state, s),
                tone="accent",
            )
            self.root_list_layout.addWidget(row)
            self._root_rows[pkg] = {
                "widget": row,
                "title": title_lbl,
                "package_lbl": pkg_lbl,
                "switch": sw,
            }
        self.root_list_layout.addStretch(1)

    def _rebuild_freeze_rows(self) -> None:
        self._clear_layout(self.freeze_list_layout)
        self._freeze_rows.clear()

        all_entries = self._visible_app_entries()
        total_cnt = len(all_entries)
        frozen_cnt = sum(1 for e in all_entries if e["disabled"])
        self.freeze_tab_summary.setText(f"已冻结 {frozen_cnt} / {total_cnt}")

        query = self.search_edit.text().strip().lower()
        filtered = [
            e
            for e in all_entries
            if not query or query in e["name"].lower() or query in e["package"].lower()
        ]
        filtered.sort(
            key=lambda e: (0 if e["disabled"] else 1, e["name"].lower(), e["package"].lower())
        )

        if not filtered:
            self._add_empty_placeholder(self.freeze_list_layout, query)
            return

        for idx, entry in enumerate(filtered):
            if idx > 0:
                self.freeze_list_layout.addWidget(_make_divider())
            pkg = entry["package"]
            frozen = bool(entry["disabled"])
            row, title_lbl, pkg_lbl, sw = self._build_list_row(
                title=entry["name"],
                package=pkg,
                icon_pixmap=pixmap_from_bytes(entry.get("icon_bytes"), 32),
                checked=frozen,
                on_toggle=lambda state, s, p=pkg: self._on_freeze_toggled(p, state, s),
                tone="accent",
            )
            self.freeze_list_layout.addWidget(row)
            self._freeze_rows[pkg] = {
                "widget": row,
                "title": title_lbl,
                "package_lbl": pkg_lbl,
                "switch": sw,
            }
        self.freeze_list_layout.addStretch(1)

    def _rebuild_debloat_rows(self) -> None:
        self._clear_layout(self.debloat_list_layout)
        self._debloat_switches.clear()

        installed_cnt = sum(1 for r in self._sys_rows if r.installed)
        disabled_cnt = sum(1 for r in self._sys_rows if r.installed and not r.enabled)
        if self._sys_rows:
            self.debloat_tab_summary.setText(f"已停用 {disabled_cnt} / {installed_cnt}")

        query = self.search_edit.text().strip().lower()
        filtered = [
            r
            for r in self._sys_rows
            if not query
            or query in r.title.lower()
            or query in r.package.lower()
            or query in r.description.lower()
        ]

        if not filtered:
            self._add_empty_placeholder(self.debloat_list_layout, query)
            return

        for idx, entry in enumerate(filtered):
            if idx > 0:
                self.debloat_list_layout.addWidget(_make_divider())
            is_disabled = entry.installed and (not entry.enabled)
            row, _title_lbl, _pkg_lbl, sw = self._build_list_row(
                title=entry.title,
                package=entry.package,
                icon_pixmap=_system_component_pixmap(entry.title, 32),
                checked=is_disabled,
                on_toggle=lambda state, s, pkg=entry.package: self._on_debloat_toggled(pkg, state, s),
                tooltip=entry.description,
                enabled=entry.installed,
                tone="ok",
            )
            self._debloat_switches[entry.package] = sw
            self.debloat_list_layout.addWidget(row)
        self.debloat_list_layout.addStretch(1)

    def _add_empty_placeholder(self, layout: QtWidgets.QVBoxLayout, query: str) -> None:
        empty_lbl = QtWidgets.QLabel("无匹配项" if query else "容器未运行或暂无数据")
        empty_lbl.setProperty("muted", True)
        empty_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        empty_lbl.setContentsMargins(0, 32, 0, 32)
        layout.addWidget(empty_lbl)
        layout.addStretch(1)

    def _on_root_toggled(self, package: str, checked: bool, sw: ToggleSwitch) -> None:
        sw.setEnabled(False)
        if checked:
            set_pill_tone(self.root_count_pill, "等待授权...", "info")

        def done(resp) -> None:
            sw.setEnabled(True)
            if resp.privileges:
                self._render_privilege_report(resp.privileges)
            else:
                self._refresh_privilege_status()

        def fail(msg: str) -> None:
            sw.setEnabled(True)
            sw.set_checked_silent(not checked)
            self._refresh_privilege_status()
            show_message(self, "Root 授权", msg, is_error=True)

        spawn_worker(
            self,
            self._workers,
            lambda: self.client.set_app_root(package, checked),
            done,
            fail,
        )

    def _on_freeze_toggled(self, package: str, frozen: bool, sw: ToggleSwitch) -> None:
        sw.setEnabled(False)

        def done(res) -> None:
            sw.setEnabled(True)
            ok, msg = res
            if not ok:
                sw.set_checked_silent(not frozen)
                show_message(self, "冻结应用", msg, is_error=True)
                return
            if package in self._app_meta:
                self._app_meta[package]["disabled"] = frozen
            self._rebuild_freeze_rows()

        def fail(err: str) -> None:
            sw.setEnabled(True)
            sw.set_checked_silent(not frozen)
            show_message(self, "冻结应用", err, is_error=True)

        spawn_worker(
            self,
            self._workers,
            lambda: set_app_frozen(package, frozen),
            done,
            fail,
        )

    def _on_debloat_toggled(self, package: str, disable: bool, sw: ToggleSwitch) -> None:
        sw.setEnabled(False)

        def done(res) -> None:
            sw.setEnabled(True)
            ok, msg = res
            if not ok:
                sw.set_checked_silent(not disable)
                show_message(self, "停用组件", msg, is_error=True)
            else:
                self._refresh_governance_state()

        def fail(err: str) -> None:
            sw.setEnabled(True)
            sw.set_checked_silent(not disable)
            show_message(self, "停用组件", err, is_error=True)

        spawn_worker(
            self,
            self._workers,
            lambda: set_system_package_enabled(package, not disable),
            done,
            fail,
        )

    def _revoke_all_root(self) -> None:
        self.revoke_all_btn.setEnabled(False)

        def done(resp) -> None:
            self.revoke_all_btn.setEnabled(True)
            if resp.privileges:
                self._render_privilege_report(resp.privileges)
            show_message(self, "收回授权", "已立即收回全部隐身 Root 授权。")

        def fail(msg: str) -> None:
            self.revoke_all_btn.setEnabled(True)
            show_message(self, "收回授权", msg, is_error=True)

        spawn_worker(self, self._workers, self.client.revoke_all_root, done, fail)

    def _refresh_governance_state(self) -> None:
        def fetch():
            lim = get_max_cached_processes()
            sys_pkgs = query_system_packages_state()
            return lim, sys_pkgs

        def done(data) -> None:
            (ok_lim, limit_val, _raw), (ok_sys, rows, _msg) = data
            if ok_lim:
                if limit_val is not None:
                    self.cached_spin.setValue(max(2, min(32, limit_val)))
                    self.cached_state_lbl.setText(f"当前: {limit_val}")
                else:
                    self.cached_state_lbl.setText("当前: 默认")
            else:
                self.cached_state_lbl.setText("当前: 未连接")

            if ok_sys:
                self._render_debloat_rows(rows)
            else:
                self.debloat_tab_summary.setText("ADB 未连接")

        spawn_worker(self, self._workers, fetch, done)

    def _render_debloat_rows(self, rows: list[SystemPackageState]) -> None:
        self._sys_rows = rows
        self._rebuild_debloat_rows()

    def _batch_debloat(self, disable: bool) -> None:
        self.debloat_apply_btn.setEnabled(False)
        self.debloat_restore_btn.setEnabled(False)

        def done(res) -> None:
            self.debloat_apply_btn.setEnabled(True)
            self.debloat_restore_btn.setEnabled(True)
            ok, msg = res
            self._refresh_governance_state()
            show_message(self, "系统组件", msg, is_error=not ok)

        spawn_worker(
            self,
            self._workers,
            lambda: apply_curated_system_debloat(disable),
            done,
            lambda err: (
                self.debloat_apply_btn.setEnabled(True),
                self.debloat_restore_btn.setEnabled(True),
                show_message(self, "系统组件", err, is_error=True),
            ),
        )

    def _apply_cached_limit(self) -> None:
        limit = int(self.cached_spin.value())
        spawn_worker(
            self,
            self._workers,
            lambda: set_max_cached_processes(limit),
            lambda res: (
                self._refresh_governance_state(),
                show_message(
                    self,
                    "后台上限",
                    f"已设置最大缓存后台进程数 = {limit}" if res[0] else res[1],
                    is_error=not res[0],
                ),
            ),
        )

    def _reset_cached_limit(self) -> None:
        spawn_worker(
            self,
            self._workers,
            lambda: set_max_cached_processes(None),
            lambda res: (
                self._refresh_governance_state(),
                show_message(
                    self,
                    "后台上限",
                    "已恢复 Android 默认后台上限" if res[0] else res[1],
                    is_error=not res[0],
                ),
            ),
        )

    def _trim_background_memory(self) -> None:
        self.trim_bg_btn.setEnabled(False)

        def done(res) -> None:
            self.trim_bg_btn.setEnabled(True)
            ok, msg = res
            show_message(self, "清理后台", msg, is_error=not ok)

        def fail(err: str) -> None:
            self.trim_bg_btn.setEnabled(True)
            show_message(self, "清理后台", err, is_error=True)

        spawn_worker(self, self._workers, trim_background_memory, done, fail)
