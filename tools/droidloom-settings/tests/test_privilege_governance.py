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

from droidloom_settings.backend.control_client import ControlClient, ControlResponse
from droidloom_settings.backend.privilege_governance import (
    CURATED_SYSTEM_PACKAGES,
    is_valid_package,
    parse_appops_modes,
    parse_max_cached_processes,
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
        self.assertEqual(len(CURATED_SYSTEM_PACKAGES), 13)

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

        sent = [c.args[0] for c in req_mock.call_args_list]
        self.assertEqual(sent[0], {"command": "privilege_status"})
        self.assertEqual(sent[1], {"command": "set_privilege", "target": "shizuku", "mode": "root"})
        self.assertEqual(sent[2], {"command": "revoke_all_root"})
        self.assertEqual(
            sent[3], {"command": "repair_app_external_dirs", "package": "com.example.app"}
        )

    def test_privileges_page_instantiation_and_render(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        from droidloom_settings.ui.page_privileges import PrivilegesPage

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test"])
        page = PrivilegesPage()
        page._render_privilege_report(
            {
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
                        "running_pid": 999,
                        "token_ready": True,
                        "external_dirs_ready": True,
                    }
                ],
            }
        )
        self.assertIn("1 项", page.root_count_pill.text())
        self.assertIn("UID 0", page._tool_controls["shizuku"]["pill"].text())
        page.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
