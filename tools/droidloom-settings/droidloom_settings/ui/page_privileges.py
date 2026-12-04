"""Stealth privilege bridges (KernelSU-free Root/ADB), debloating, and per-app AppOps page."""

from __future__ import annotations

from typing import Any

from PySide6 import QtCore, QtWidgets

from ..backend.control_client import ControlClient
from ..backend.privilege_governance import (
    MANAGED_APPOPS,
    SystemPackageState,
    apply_curated_system_debloat,
    get_max_cached_processes,
    list_third_party_packages,
    query_app_governance,
    query_system_packages_state,
    set_app_frozen,
    set_app_op_mode,
    set_max_cached_processes,
    set_system_package_enabled,
)
from .widgets import (
    CollapsibleSection,
    StatusIndicator,
    WorkerThread,
    WrappingLabel,
    make_section_card,
    set_button_role,
    set_pill_tone,
    show_message,
    spawn_worker,
    style_table,
)


class PrivilegesPage(QtWidgets.QWidget):
    """Manage container-scoped stealth Root/ADB tools, system bloatware, and AppOps."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.client = ControlClient()
        self._workers: list[WorkerThread] = []
        self._loaded_once = False
        self._tool_controls: dict[str, dict[str, Any]] = {}
        self._sys_rows: list[SystemPackageState] = []
        self._user_apps: list[tuple[str, bool]] = []
        self._current_app_disabled = False

        root = QtWidgets.QVBoxLayout(self)
        root.setSpacing(14)

        # 1. Stealth Root & Privilege Bridges (replaces KernelSU)
        priv_box, priv_lay = make_section_card(
            "隐身 Root 与特权桥接（替代 KernelSU）",
            "通过宿主机 Polkit 授权在 droidloom_t 沙箱内按需拉起服务端，不在 /system/xbin 放置任何 su 文件，可随时一键收回。",
        )
        summary_row = QtWidgets.QHBoxLayout()
        summary_row.setSpacing(10)
        self.root_count_pill = StatusIndicator("隐身 Root: 检查中...", "neutral")
        self.security_pill = StatusIndicator("零 su 隔离: 检测中", "neutral")
        self.revoke_all_btn = QtWidgets.QPushButton("一键收回全部 Root 授权")
        set_button_role(self.revoke_all_btn, "danger")
        self.revoke_all_btn.clicked.connect(self._revoke_all_root)
        self.refresh_priv_btn = QtWidgets.QPushButton("刷新状态")
        self.refresh_priv_btn.clicked.connect(self.refresh_all)
        summary_row.addWidget(self.root_count_pill)
        summary_row.addWidget(self.security_pill)
        summary_row.addStretch(1)
        summary_row.addWidget(self.revoke_all_btn)
        summary_row.addWidget(self.refresh_priv_btn)
        priv_lay.addLayout(summary_row)

        for target, title, hint in (
            ("shizuku", "Shizuku", "moe.shizuku.privileged.api · 通用 App 授权总控"),
            ("app_manager", "App Manager", "io.github.muntashirakon.AppManager · 跟踪器拦截/组件管理"),
        ):
            row_box = QtWidgets.QFrame()
            row_box.setObjectName("subCard")
            row_lay = QtWidgets.QVBoxLayout(row_box)
            row_lay.setContentsMargins(12, 10, 12, 10)
            row_lay.setSpacing(6)

            top = QtWidgets.QHBoxLayout()
            top.setSpacing(10)
            title_lbl = QtWidgets.QLabel(title)
            f = title_lbl.font()
            f.setBold(True)
            title_lbl.setFont(f)
            sub_lbl = QtWidgets.QLabel(hint)
            sub_lbl.setProperty("muted", True)
            status_pill = StatusIndicator("未检测", "neutral")
            top.addWidget(title_lbl)
            top.addWidget(sub_lbl, 1)
            top.addWidget(status_pill)
            row_lay.addLayout(top)

            ctrl = QtWidgets.QHBoxLayout()
            ctrl.setSpacing(8)
            detail_lbl = WrappingLabel("", muted=True)
            mode_combo = QtWidgets.QComboBox()
            mode_combo.addItem("关闭 (Off)", "off")
            mode_combo.addItem("ADB 模式 (UID 2000)", "adb")
            mode_combo.addItem("隐身 Root (UID 0)", "root")

            apply_btn = QtWidgets.QPushButton("应用模式")
            set_button_role(apply_btn, "primary")
            apply_btn.clicked.connect(
                lambda _=False, t=target: self._apply_tool_mode(t)
            )
            revoke_btn = QtWidgets.QPushButton("停用")
            revoke_btn.clicked.connect(
                lambda _=False, t=target: self._set_tool_mode(t, "off")
            )

            ctrl.addWidget(detail_lbl, 1)
            ctrl.addWidget(mode_combo)
            ctrl.addWidget(apply_btn)
            ctrl.addWidget(revoke_btn)
            if target == "app_manager":
                repair_btn = QtWidgets.QPushButton("修复外部目录")
                repair_btn.setToolTip(
                    "宿主机 btrfs 下自动补齐 cache/ 与 files/ 目录及权限，解决切换模式无响应问题"
                )
                repair_btn.clicked.connect(
                    lambda _=False: self._repair_external_dirs("io.github.muntashirakon.AppManager")
                )
                ctrl.addWidget(repair_btn)
            row_lay.addLayout(ctrl)
            priv_lay.addWidget(row_box)

            self._tool_controls[target] = {
                "pill": status_pill,
                "detail": detail_lbl,
                "combo": mode_combo,
                "apply": apply_btn,
                "revoke": revoke_btn,
            }

        root.addWidget(priv_box)

        # 2. Memory & Debloat Governance
        mem_box, mem_lay = make_section_card(
            "后台缓存与冗余系统包治理",
            "限制空闲后台进程数并停用平板/桌面无用的蜂窝、广告与遥测服务，显著降低内存占用。",
        )
        cache_row = QtWidgets.QHBoxLayout()
        cache_row.setSpacing(10)
        cache_row.addWidget(QtWidgets.QLabel("最大缓存后台进程数:"))
        self.cached_spin = QtWidgets.QSpinBox()
        self.cached_spin.setRange(4, 32)
        self.cached_spin.setValue(10)
        self.apply_cached_btn = QtWidgets.QPushButton("应用上限")
        set_button_role(self.apply_cached_btn, "primary")
        self.apply_cached_btn.clicked.connect(self._apply_cached_limit)
        self.reset_cached_btn = QtWidgets.QPushButton("恢复默认")
        self.reset_cached_btn.clicked.connect(self._reset_cached_limit)
        self.cached_state_lbl = QtWidgets.QLabel("当前: 未读取")
        self.cached_state_lbl.setProperty("muted", True)
        cache_row.addWidget(self.cached_spin)
        cache_row.addWidget(self.apply_cached_btn)
        cache_row.addWidget(self.reset_cached_btn)
        cache_row.addWidget(self.cached_state_lbl, 1)
        mem_lay.addLayout(cache_row)

        self.debloat_section = CollapsibleSection(
            "非手机/广告/遥测系统包精简（共 13 项）",
            summary="加载中...",
            expanded=False,
        )
        debloat_inner = self.debloat_section.body_layout()
        db_btns = QtWidgets.QHBoxLayout()
        self.debloat_apply_btn = QtWidgets.QPushButton("一键停用全部冗余包")
        set_button_role(self.debloat_apply_btn, "primary")
        self.debloat_apply_btn.clicked.connect(lambda: self._batch_debloat(True))
        self.debloat_restore_btn = QtWidgets.QPushButton("全部恢复启用")
        self.debloat_restore_btn.clicked.connect(lambda: self._batch_debloat(False))
        db_btns.addWidget(self.debloat_apply_btn)
        db_btns.addWidget(self.debloat_restore_btn)
        db_btns.addStretch(1)
        debloat_inner.addLayout(db_btns)

        self.sys_table = QtWidgets.QTableWidget(0, 4)
        self.sys_table.setHorizontalHeaderLabels(["组件", "包名", "状态", "操作"])
        style_table(self.sys_table)
        hdr = self.sys_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.sys_table.setMinimumHeight(240)
        debloat_inner.addWidget(self.sys_table)
        mem_lay.addWidget(self.debloat_section)
        root.addWidget(mem_box)

        # 3. Quick Per-App AppOps & Freeze Controls
        app_box, app_lay = make_section_card(
            "单应用快速限制（AppOps / 冻结）",
            "无需等待外部界面即可直接限制已安装应用的后台运行、唤醒锁与剪贴板访问，或一键冻结。",
        )
        picker_row = QtWidgets.QHBoxLayout()
        picker_row.setSpacing(8)
        self.app_combo = QtWidgets.QComboBox()
        self.app_combo.setMinimumWidth(240)
        self.app_combo.currentIndexChanged.connect(lambda _idx: self._load_selected_app_ops())
        self.reload_apps_btn = QtWidgets.QPushButton("刷新列表")
        self.reload_apps_btn.clicked.connect(self._refresh_user_apps)
        self.app_state_pill = StatusIndicator("未选择", "neutral")
        self.freeze_btn = QtWidgets.QPushButton("冻结应用")
        self.freeze_btn.clicked.connect(self._toggle_app_freeze)
        self.repair_app_dir_btn = QtWidgets.QPushButton("修复外部目录")
        self.repair_app_dir_btn.clicked.connect(
            lambda: self._repair_external_dirs(self._selected_user_package())
        )
        picker_row.addWidget(self.app_combo, 1)
        picker_row.addWidget(self.reload_apps_btn)
        picker_row.addWidget(self.app_state_pill)
        picker_row.addWidget(self.freeze_btn)
        picker_row.addWidget(self.repair_app_dir_btn)
        app_lay.addLayout(picker_row)

        ops_row = QtWidgets.QHBoxLayout()
        ops_row.setSpacing(14)
        self._op_checks: dict[str, QtWidgets.QCheckBox] = {}
        for op, label, tip in MANAGED_APPOPS:
            chk = QtWidgets.QCheckBox(label)
            chk.setToolTip(tip)
            self._op_checks[op] = chk
            ops_row.addWidget(chk)
        self.save_ops_btn = QtWidgets.QPushButton("应用权限设置")
        set_button_role(self.save_ops_btn, "primary")
        self.save_ops_btn.clicked.connect(self._save_selected_app_ops)
        ops_row.addStretch(1)
        ops_row.addWidget(self.save_ops_btn)
        app_lay.addLayout(ops_row)

        root.addWidget(app_box)
        root.addStretch(1)

    def ensure_loaded(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh_all()

    def refresh_all(self) -> None:
        self._refresh_privilege_status()
        self._refresh_governance_state()
        self._refresh_user_apps()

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
        root_cnt = int(report.get("active_root_count", 0))
        no_su = bool(report.get("no_su_enforced", True))
        ro_dbg = bool(report.get("ro_debuggable", False))

        if root_cnt > 0:
            set_pill_tone(self.root_count_pill, f"隐身 Root 活跃: {root_cnt} 项 (UID 0)", "warn")
        else:
            set_pill_tone(self.root_count_pill, "隐身 Root: 0 项活跃", "ok")

        sec_txt = "零 su · 正式签名属性" if (no_su and not ro_dbg) else "检测到异常 Root 属性"
        set_pill_tone(self.security_pill, sec_txt, "ok" if (no_su and not ro_dbg) else "err")

        for tool in report.get("tools", []):
            key = str(tool.get("target", ""))
            ctrl = self._tool_controls.get(key)
            if not ctrl:
                continue
            cfg_mode = str(tool.get("configured_mode", "off"))
            installed = bool(tool.get("installed", False))
            running = bool(tool.get("running", False))
            uid = tool.get("running_uid")
            pid = tool.get("running_pid")
            token_ready = bool(tool.get("token_ready", True))
            ext_ready = bool(tool.get("external_dirs_ready", True))
            port = tool.get("port")

            idx = ctrl["combo"].findData(cfg_mode)
            if idx >= 0:
                ctrl["combo"].setCurrentIndex(idx)

            if not installed:
                set_pill_tone(ctrl["pill"], "未安装", "neutral")
            elif running and uid == 0:
                set_pill_tone(ctrl["pill"], f"隐身 Root (UID 0 · PID {pid})", "warn")
            elif running:
                set_pill_tone(ctrl["pill"], f"ADB 模式 (UID {uid} · PID {pid})", "ok")
            elif cfg_mode != "off":
                set_pill_tone(ctrl["pill"], "服务已退出（点应用模式拉起）", "warn")
            else:
                set_pill_tone(ctrl["pill"], "已停止", "neutral")

            parts = [f"开机策略: {cfg_mode}"]
            if key == "app_manager":
                parts.append(f"端口 {port or 60001}")
                parts.append("令牌/Jar 就绪" if token_ready else "未初始化（请先打开一次应用）")
                parts.append("外部目录正常" if ext_ready else "外部目录缺失（可点击修复）")
                if running and uid == 0:
                    parts.append("直接打开即自动以 Root 模式运行（勿在 App 内点「更改模式→Root」，该项强检 su）")
                elif cfg_mode == "root" and not running:
                    parts.append("点击「应用模式」将自动校准配置并拉起 UID 0 服务")
            ctrl["detail"].setText(" · ".join(parts))

    def _apply_tool_mode(self, target: str) -> None:
        ctrl = self._tool_controls[target]
        mode = str(ctrl["combo"].currentData())
        self._set_tool_mode(target, mode)

    def _set_tool_mode(self, target: str, mode: str) -> None:
        for ctrl in self._tool_controls.values():
            ctrl["apply"].setEnabled(False)
            ctrl["revoke"].setEnabled(False)
        if mode == "root":
            set_pill_tone(self._tool_controls[target]["pill"], "等待 Polkit 授权...", "info")

        def task():
            return self.client.set_privilege(target, mode)

        def done(resp) -> None:
            for ctrl in self._tool_controls.values():
                ctrl["apply"].setEnabled(True)
                ctrl["revoke"].setEnabled(True)
            if resp.privileges:
                self._render_privilege_report(resp.privileges)
            else:
                self._refresh_privilege_status()

        def fail(msg: str) -> None:
            for ctrl in self._tool_controls.values():
                ctrl["apply"].setEnabled(True)
                ctrl["revoke"].setEnabled(True)
            self._refresh_privilege_status()
            show_message(self, "特权设置", msg, is_error=True)

        spawn_worker(self, self._workers, task, done, fail)

    def _revoke_all_root(self) -> None:
        self.revoke_all_btn.setEnabled(False)

        def done(resp) -> None:
            self.revoke_all_btn.setEnabled(True)
            if resp.privileges:
                self._render_privilege_report(resp.privileges)
            show_message(self, "收回授权", "已立即收回全部隐身 Root 授权并终止对应 UID 0 服务。")

        def fail(msg: str) -> None:
            self.revoke_all_btn.setEnabled(True)
            show_message(self, "收回授权", msg, is_error=True)

        spawn_worker(self, self._workers, self.client.revoke_all_root, done, fail)

    def _repair_external_dirs(self, package: str) -> None:
        if not package:
            return

        def done(resp) -> None:
            if resp.privileges:
                self._render_privilege_report(resp.privileges)
            show_message(self, "外部存储目录修复", resp.message)

        spawn_worker(
            self,
            self._workers,
            lambda: self.client.repair_app_external_dirs(package),
            done,
            lambda msg: show_message(self, "外部存储目录修复", msg, is_error=True),
        )

    def _refresh_governance_state(self) -> None:
        def fetch():
            lim = get_max_cached_processes()
            sys_pkgs = query_system_packages_state()
            return lim, sys_pkgs

        def done(data) -> None:
            (ok_lim, limit_val, _raw), (ok_sys, rows, _msg) = data
            if ok_lim:
                if limit_val is not None:
                    self.cached_spin.setValue(max(4, min(32, limit_val)))
                    self.cached_state_lbl.setText(f"当前限制: {limit_val} 个")
                else:
                    self.cached_state_lbl.setText("当前: 系统默认 (32)")
            else:
                self.cached_state_lbl.setText("ADB 未连接")

            if ok_sys:
                self._sys_rows = rows
                disabled_cnt = sum(1 for r in rows if r.installed and not r.enabled)
                installed_cnt = sum(1 for r in rows if r.installed)
                self.debloat_section.set_summary(f"已停用 {disabled_cnt}/{installed_cnt}")
                self._populate_sys_table(rows)

        spawn_worker(self, self._workers, fetch, done)

    def _populate_sys_table(self, rows: list[SystemPackageState]) -> None:
        self.sys_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            self.sys_table.setItem(i, 0, QtWidgets.QTableWidgetItem(row.title))
            self.sys_table.setItem(i, 1, QtWidgets.QTableWidgetItem(row.package))
            if not row.installed:
                st_text = "未安装"
            elif row.enabled:
                st_text = "运行中"
            else:
                st_text = "已停用"
            self.sys_table.setItem(i, 2, QtWidgets.QTableWidgetItem(st_text))
            btn = QtWidgets.QPushButton("启用" if (row.installed and not row.enabled) else "停用")
            btn.setEnabled(row.installed)
            btn.clicked.connect(
                lambda _=False, pkg=row.package, want_en=not row.enabled: self._toggle_sys_pkg(
                    pkg, want_en
                )
            )
            self.sys_table.setCellWidget(i, 3, btn)

    def _toggle_sys_pkg(self, pkg: str, enable: bool) -> None:
        spawn_worker(
            self,
            self._workers,
            lambda: set_system_package_enabled(pkg, enable),
            lambda res: (
                self._refresh_governance_state(),
                show_message(self, "系统包操作", res[1], is_error=not res[0])
                if not res[0]
                else None,
            ),
        )

    def _batch_debloat(self, disable: bool) -> None:
        spawn_worker(
            self,
            self._workers,
            lambda: apply_curated_system_debloat(disable),
            lambda res: (
                self._refresh_governance_state(),
                show_message(self, "批量精简", res[1], is_error=not res[0]),
            ),
        )

    def _apply_cached_limit(self) -> None:
        val = self.cached_spin.value()
        spawn_worker(
            self,
            self._workers,
            lambda: set_max_cached_processes(val),
            lambda res: (
                self._refresh_governance_state(),
                show_message(
                    self,
                    "后台进程上限",
                    f"已设置 max_cached_processes={val}" if res[0] else res[1],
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
                    "后台进程上限",
                    "已恢复 Android 默认后台上限" if res[0] else res[1],
                    is_error=not res[0],
                ),
            ),
        )

    def _selected_user_package(self) -> str:
        data = self.app_combo.currentData()
        return str(data) if data else ""

    def _refresh_user_apps(self) -> None:
        def done(res) -> None:
            ok, pkgs, _msg = res
            if not ok:
                return
            prev = self._selected_user_package()
            self._user_apps = pkgs
            self.app_combo.blockSignals(True)
            self.app_combo.clear()
            for pkg, disabled in pkgs:
                label = f"{pkg} [已冻结]" if disabled else pkg
                self.app_combo.addItem(label, pkg)
            if prev:
                idx = self.app_combo.findData(prev)
                if idx >= 0:
                    self.app_combo.setCurrentIndex(idx)
            self.app_combo.blockSignals(False)
            self._load_selected_app_ops()

        spawn_worker(self, self._workers, list_third_party_packages, done)

    def _load_selected_app_ops(self) -> None:
        pkg = self._selected_user_package()
        if not pkg:
            set_pill_tone(self.app_state_pill, "无用户应用", "neutral")
            return

        def done(res) -> None:
            ok, info, msg = res
            if not ok:
                set_pill_tone(self.app_state_pill, msg or "读取失败", "warn")
                return
            disabled = bool(info.get("disabled", False))
            self._current_app_disabled = disabled
            set_pill_tone(
                self.app_state_pill,
                "已冻结" if disabled else "正常启用",
                "warn" if disabled else "ok",
            )
            self.freeze_btn.setText("解冻应用" if disabled else "冻结应用")
            ops = info.get("ops", {})
            for op, chk in self._op_checks.items():
                mode = str(ops.get(op, "allow")).lower()
                chk.setChecked(mode in {"allow", "default"})

        spawn_worker(self, self._workers, lambda: query_app_governance(pkg), done)

    def _toggle_app_freeze(self) -> None:
        pkg = self._selected_user_package()
        if not pkg:
            return
        target_freeze = not self._current_app_disabled
        spawn_worker(
            self,
            self._workers,
            lambda: set_app_frozen(pkg, target_freeze),
            lambda res: (
                self._refresh_user_apps(),
                show_message(self, "冻结/解冻", res[1], is_error=not res[0])
                if not res[0]
                else None,
            ),
        )

    def _save_selected_app_ops(self) -> None:
        pkg = self._selected_user_package()
        if not pkg:
            return
        desired = {op: chk.isChecked() for op, chk in self._op_checks.items()}

        def task() -> tuple[bool, str]:
            for op, allow in desired.items():
                ok, msg = set_app_op_mode(pkg, op, allow)
                if not ok:
                    return False, f"{op}: {msg}"
            return True, f"已更新 {pkg} 的后台/权限限制"

        spawn_worker(
            self,
            self._workers,
            task,
            lambda res: (
                self._load_selected_app_ops(),
                show_message(self, "应用权限设置", res[1], is_error=not res[0]),
            ),
        )
