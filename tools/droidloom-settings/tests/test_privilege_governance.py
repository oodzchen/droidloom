"""Unit tests for privilege governance helpers, ControlClient RPCs, and PrivilegesPage UI."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from droidloom_settings.backend import privilege_governance
from droidloom_settings.backend.control_client import ControlClient, ControlResponse
from droidloom_settings.backend.privilege_governance import (
    CURATED_SYSTEM_PACKAGES,
    is_valid_package,
    parse_appops_modes,
    parse_max_cached_processes,
    set_max_cached_processes,
    trim_background_memory,
)


class PrivilegeGovernanceTests(unittest.TestCase):
    def test_parsers_and_validation(self) -> None:
        self.assertIsNone(parse_max_cached_processes("null"))
        self.assertEqual(parse_max_cached_processes("max_cached_processes=10"), 10)
        self.assertEqual(
            parse_max_cached_processes("foo=1,max_cached_processes=12,bar=2"), 12
        )

        sample_ops = (
            "Uid mode: COARSE_LOCATION: ignore\n"
            "RUN_ANY_IN_BACKGROUND: ignore; time=+2m\n"
            "WAKE_LOCK: allow\n"
            "READ_CLIPBOARD: default\n"
        )
        modes = parse_appops_modes(sample_ops)
        self.assertEqual(modes["RUN_ANY_IN_BACKGROUND"], "ignore")
        self.assertEqual(modes["WAKE_LOCK"], "allow")
        self.assertEqual(modes["READ_CLIPBOARD"], "default")

        self.assertTrue(is_valid_package("io.github.muntashirakon.AppManager"))
        self.assertFalse(is_valid_package("../bad"))
        self.assertFalse(is_valid_package("singleword"))
        self.assertEqual(len(CURATED_SYSTEM_PACKAGES), 34)
        pkgs = [pkg for pkg, _title, _desc in CURATED_SYSTEM_PACKAGES]
        self.assertEqual(len(pkgs), len(set(pkgs)))
        for pkg in pkgs:
            self.assertTrue(is_valid_package(pkg), pkg)

        with (
            patch.object(privilege_governance, "is_adb_connected", return_value=(True, "127.0.0.1:5555")),
            patch.object(privilege_governance, "adb_shell", return_value=(True, "null")) as adb_mock,
        ):
            ok_lim, _ = set_max_cached_processes(1)
            self.assertTrue(ok_lim)
            self.assertIn("max_cached_processes=2", adb_mock.call_args_list[1].args[0])

            ok_trim, msg_trim = trim_background_memory()
            self.assertTrue(ok_trim)
            self.assertIn("已清理", msg_trim)
            self.assertEqual(adb_mock.call_args_list[2].args[0], "am kill-all")

    def test_control_client_privilege_requests(self) -> None:
        client = ControlClient("/tmp/nonexistent.sock")
        report = {
            "no_su_enforced": True,
            "ro_debuggable": False,
            "active_root_count": 1,
            "tools": [
                {
                    "target": "shizuku",
                    "configured_mode": "root",
                    "installed": True,
                    "running": True,
                    "running_uid": 0,
                    "running_pid": 1234,
                    "init_state": "droidloom-shizuku-root:running",
                    "token_ready": True,
                    "external_dirs_ready": True,
                }
            ],
        }
        fake_resp = ControlResponse(ok=True, state="running", message="ok", privileges=report)
        with patch.object(client, "request", return_value=fake_resp) as req_mock:
            self.assertEqual(client.privilege_status()["active_root_count"], 1)
            client.set_privilege("shizuku", "root")
            client.revoke_all_root()
            client.repair_app_external_dirs("com.example.app")
            client.set_app_root("bin.mt.plus", True)
            client.set_app_root("bin.mt.plus", False)

        sent = [c.args[0] for c in req_mock.call_args_list]
        self.assertEqual(sent[0], {"command": "privilege_status"})
        self.assertEqual(sent[1], {"command": "set_privilege", "target": "shizuku", "mode": "root"})
        self.assertEqual(sent[2], {"command": "revoke_all_root"})
        self.assertEqual(
            sent[3], {"command": "repair_app_external_dirs", "package": "com.example.app"}
        )
        self.assertEqual(
            sent[4], {"command": "set_app_root", "package": "bin.mt.plus", "enabled": True}
        )
        self.assertEqual(
            sent[5], {"command": "set_app_root", "package": "bin.mt.plus", "enabled": False}
        )

    def test_privileges_page_instantiation_and_render(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        from droidloom_settings.backend.privilege_governance import SystemPackageState
        from droidloom_settings.ui.page_privileges import PrivilegesPage
        from droidloom_settings.ui.widgets import ToggleSwitch, wait_all_workers

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test"])

        sw = ToggleSwitch(False)
        hits: list[bool] = []
        sw.toggled.connect(hits.append)
        sw.set_checked_silent(True)
        self.assertTrue(sw.isChecked())
        self.assertEqual(hits, [])

        page = PrivilegesPage()
        self.assertTrue(page.FULL_HEIGHT_PAGE)
        self.assertEqual(page.tabs.count(), 3)
        self.assertEqual(
            [page.tabs.tabText(i) for i in range(3)],
            ["Root", "冻结", "停用"],
        )

        page.set_app_catalog(
            {
                "moe.shizuku.privileged.api": {
                    "name": "Shizuku",
                    "package": "moe.shizuku.privileged.api",
                    "icon_bytes": None,
                    "disabled": False,
                },
                "io.github.muntashirakon.AppManager": {
                    "name": "App Manager",
                    "package": "io.github.muntashirakon.AppManager",
                    "icon_bytes": None,
                    "disabled": True,
                },
                "bin.mt.plus": {
                    "name": "MT 管理器",
                    "package": "bin.mt.plus",
                    "icon_bytes": None,
                    "disabled": False,
                },
                "com.example.demo": {
                    "name": "示例应用",
                    "package": "com.example.demo",
                    "icon_bytes": None,
                    "disabled": False,
                },
            }
        )
        page._render_privilege_report(
            {
                "no_su_enforced": True,
                "ro_debuggable": False,
                "active_root_count": 2,
                "su_daemon_running": True,
                "su_daemon_pid": 4321,
                "su_hook_ready": True,
                "su_apps": [
                    {
                        "package": "moe.shizuku.privileged.api",
                        "uid": 10115,
                        "installed": True,
                        "running": True,
                    },
                    {
                        "package": "bin.mt.plus",
                        "uid": 10200,
                        "installed": True,
                        "running": True,
                    },
                ],
                "tools": [],
            }
        )
        self.assertIn("2 项", page.root_count_pill.text())
        self.assertTrue(page._root_rows["moe.shizuku.privileged.api"]["switch"].isChecked())
        self.assertTrue(page._root_rows["bin.mt.plus"]["switch"].isChecked())
        self.assertFalse(page._root_rows["io.github.muntashirakon.AppManager"]["switch"].isChecked())
        self.assertFalse(page._root_rows["com.example.demo"]["switch"].isChecked())
        self.assertEqual(page._root_rows["bin.mt.plus"]["title"].text(), "MT 管理器")

        # Freeze tab matches disabled state and keeps identical clean row structure.
        self.assertTrue(page._freeze_rows["io.github.muntashirakon.AppManager"]["switch"].isChecked())
        self.assertFalse(page._freeze_rows["bin.mt.plus"]["switch"].isChecked())

        # Shared search filter keeps only matching app rows.
        page.search_edit.setText("MT")
        app.processEvents()
        self.assertIn("bin.mt.plus", page._root_rows)
        self.assertNotIn("com.example.demo", page._root_rows)
        self.assertIn("bin.mt.plus", page._freeze_rows)
        self.assertNotIn("com.example.demo", page._freeze_rows)
        page.search_edit.clear()

        # Disable tab: switch ON means component is currently disabled (`enabled=False`).
        page._render_debloat_rows(
            [
                SystemPackageState(
                    package="com.android.traceur",
                    title="系统跟踪 (Traceur)",
                    description="开发者性能录制后台",
                    installed=True,
                    enabled=False,
                ),
                SystemPackageState(
                    package="com.android.printspooler",
                    title="系统打印后台",
                    description="原生打印机队列服务",
                    installed=True,
                    enabled=True,
                ),
            ]
        )
        self.assertTrue(page._debloat_switches["com.android.traceur"].isChecked())
        self.assertFalse(page._debloat_switches["com.android.printspooler"].isChecked())

        page.close()
        wait_all_workers(3000)
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
