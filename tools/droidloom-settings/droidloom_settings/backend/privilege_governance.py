"""Android runtime governance helpers: cached process limit, system debloat, AppOps & freeze."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any

from .android_bridge import adb_shell, is_adb_connected

CURATED_SYSTEM_PACKAGES: list[tuple[str, str, str]] = [
    ("com.android.adservices.api", "广告隐私服务 (AdServices)", "广告归因与个性化推送框架"),
    ("com.android.ondevicepersonalization.services", "设备端个性化", "端侧用户行为分析引擎"),
    ("com.android.federatedcompute.services", "联邦计算服务", "后台模型训练与遥测计算"),
    ("com.android.devicediagnostics", "设备诊断", "硬件与系统遥测诊断工具"),
    ("com.android.traceur", "系统跟踪 (Traceur)", "开发者性能录制后台"),
    ("com.android.printspooler", "系统打印后台", "原生打印机队列服务"),
    ("com.android.cellbroadcastreceiver.module", "小区广播模块", "蜂窝网络紧急广播接收"),
    ("com.android.cellbroadcastreceiver", "旧版小区广播", "蜂窝基带告警界面"),
    ("com.android.cellbroadcastservice", "小区广播服务", "蜂窝广播调度后台"),
    ("com.android.imsserviceentitlement", "运营商 IMS 授权", "VoLTE/VoWiFi 运营商配置"),
    ("com.android.dynsystem", "动态系统更新 (DSU)", "GSI 动态镜像测试后台"),
    ("com.android.managedprovisioning", "企业设备托管", "工作资料与 MDM 初始化器"),
    ("com.android.rkpdapp", "远程密钥配发 (RKPD)", "硬件 KeyMint 远端证明服务"),
]

MANAGED_APPOPS: list[tuple[str, str, str]] = [
    ("RUN_ANY_IN_BACKGROUND", "允许后台运行", "限制在后台唤醒与驻留"),
    ("WAKE_LOCK", "唤醒锁 (WakeLock)", "阻止熄屏或后台保持 CPU 唤醒"),
    ("READ_CLIPBOARD", "读取剪贴板", "防止应用静默读取宿主机共享剪贴板"),
]

_PKG_RE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")
_MAX_CACHED_RE = re.compile(r"(?:^|,)max_cached_processes=(\d+)")


def is_valid_package(package: str) -> bool:
    return bool(package and len(package) <= 255 and _PKG_RE.match(package))


def parse_max_cached_processes(raw: str) -> int | None:
    text = raw.strip()
    if not text or text == "null":
        return None
    m = _MAX_CACHED_RE.search(text)
    if m:
        return int(m.group(1))
    return None


def parse_appops_modes(raw: str) -> dict[str, str]:
    """Parse `cmd appops get <pkg>` lines into {OP_NAME: mode}."""
    modes: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        head, tail = line.split(":", 1)
        op = head.strip()
        if not op or not all(c.isupper() or c.isdigit() or c == "_" for c in op):
            continue
        mode = tail.strip().split(";")[0].split()[0].strip()
        if mode:
            modes[op] = mode
    return modes


def get_max_cached_processes() -> tuple[bool, int | None, str]:
    ok, target = is_adb_connected()
    if not ok:
        return False, None, target
    ok_cmd, out = adb_shell(
        "settings get global activity_manager_constants", selector=target
    )
    if not ok_cmd:
        return False, None, out
    return True, parse_max_cached_processes(out), out.strip()


def set_max_cached_processes(limit: int | None) -> tuple[bool, str]:
    ok, target = is_adb_connected()
    if not ok:
        return False, target
    ok_cur, cur_raw = adb_shell(
        "settings get global activity_manager_constants", selector=target
    )
    cur_parts = []
    if ok_cur and cur_raw.strip() and cur_raw.strip() != "null":
        for item in cur_raw.strip().split(","):
            item = item.strip()
            if item and not item.startswith("max_cached_processes="):
                cur_parts.append(item)
    if limit is not None:
        clamped = max(4, min(32, int(limit)))
        cur_parts.append(f"max_cached_processes={clamped}")

    if not cur_parts:
        return adb_shell(
            "settings delete global activity_manager_constants", selector=target
        )
    joined = ",".join(cur_parts)
    return adb_shell(
        f"settings put global activity_manager_constants {shlex.quote(joined)}",
        selector=target,
    )


@dataclass
class SystemPackageState:
    package: str
    title: str
    description: str
    installed: bool
    enabled: bool


def query_system_packages_state() -> tuple[bool, list[SystemPackageState], str]:
    ok, target = is_adb_connected()
    if not ok:
        return False, [], target

    ok_all, all_out = adb_shell("pm list packages", selector=target, timeout=10.0)
    if not ok_all:
        return False, [], all_out
    installed_set = {
        line.split(":", 1)[1].strip()
        for line in all_out.splitlines()
        if line.startswith("package:")
    }

    ok_dis, dis_out = adb_shell("pm list packages -d", selector=target, timeout=10.0)
    disabled_set = {
        line.split(":", 1)[1].strip()
        for line in (dis_out if ok_dis else "").splitlines()
        if line.startswith("package:")
    }

    rows: list[SystemPackageState] = []
    for pkg, title, desc in CURATED_SYSTEM_PACKAGES:
        inst = pkg in installed_set
        rows.append(
            SystemPackageState(
                package=pkg,
                title=title,
                description=desc,
                installed=inst,
                enabled=inst and (pkg not in disabled_set),
            )
        )
    return True, rows, ""


def set_system_package_enabled(package: str, enabled: bool) -> tuple[bool, str]:
    if not is_valid_package(package):
        return False, f"无效包名: {package}"
    ok, target = is_adb_connected()
    if not ok:
        return False, target
    sub = "enable" if enabled else "disable-user --user 0"
    return adb_shell(f"pm {sub} {shlex.quote(package)}", selector=target, timeout=10.0)


def apply_curated_system_debloat(disable: bool) -> tuple[bool, str]:
    ok, rows, msg = query_system_packages_state()
    if not ok:
        return False, msg
    ok_adb, target = is_adb_connected()
    if not ok_adb:
        return False, target
    changed = 0
    errors: list[str] = []
    for row in rows:
        if not row.installed:
            continue
        if disable and row.enabled:
            res_ok, res_msg = adb_shell(
                f"pm disable-user --user 0 {shlex.quote(row.package)}", selector=target
            )
            if res_ok:
                changed += 1
            else:
                errors.append(f"{row.package}: {res_msg}")
        elif not disable and not row.enabled:
            res_ok, res_msg = adb_shell(
                f"pm enable {shlex.quote(row.package)}", selector=target
            )
            if res_ok:
                changed += 1
            else:
                errors.append(f"{row.package}: {res_msg}")
    if errors:
        return False, f"变更 {changed} 项，部分受系统限制: {'; '.join(errors[:2])}"
    action = "已精简禁用" if disable else "已恢复启用"
    return True, f"{action} {changed} 个冗余系统组件"


def list_third_party_packages() -> tuple[bool, list[tuple[str, bool]], str]:
    """Return [(package, is_disabled)] for user-installed (-3) apps."""
    ok, target = is_adb_connected()
    if not ok:
        return False, [], target
    ok_all, all_out = adb_shell("pm list packages -3", selector=target, timeout=10.0)
    if not ok_all:
        return False, [], all_out
    ok_dis, dis_out = adb_shell("pm list packages -d", selector=target, timeout=10.0)
    disabled_set = {
        line.split(":", 1)[1].strip()
        for line in (dis_out if ok_dis else "").splitlines()
        if line.startswith("package:")
    }
    pkgs = sorted(
        {
            line.split(":", 1)[1].strip()
            for line in all_out.splitlines()
            if line.startswith("package:")
        }
    )
    return True, [(p, p in disabled_set) for p in pkgs], ""


def query_app_governance(package: str) -> tuple[bool, dict[str, Any], str]:
    if not is_valid_package(package):
        return False, {}, f"无效包名: {package}"
    ok, target = is_adb_connected()
    if not ok:
        return False, {}, target
    ok_ops, ops_out = adb_shell(
        f"cmd appops get {shlex.quote(package)}", selector=target, timeout=8.0
    )
    if not ok_ops:
        return False, {}, ops_out
    modes = parse_appops_modes(ops_out)
    ok_dis, dis_out = adb_shell("pm list packages -d", selector=target, timeout=8.0)
    disabled = any(
        line.strip() == f"package:{package}"
        for line in (dis_out if ok_dis else "").splitlines()
    )
    return True, {"disabled": disabled, "ops": modes}, ""


def set_app_op_mode(package: str, op: str, allow: bool) -> tuple[bool, str]:
    if not is_valid_package(package):
        return False, f"无效包名: {package}"
    if op not in {item[0] for item in MANAGED_APPOPS}:
        return False, f"不支持的权限项: {op}"
    ok, target = is_adb_connected()
    if not ok:
        return False, target
    mode = "allow" if allow else "ignore"
    return adb_shell(
        f"cmd appops set {shlex.quote(package)} {shlex.quote(op)} {mode}",
        selector=target,
        timeout=8.0,
    )


def set_app_frozen(package: str, frozen: bool) -> tuple[bool, str]:
    return set_system_package_enabled(package, enabled=not frozen)
