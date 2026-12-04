"""Unit tests for human-readable Chinese Android permission catalog."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from droidloom_settings.backend.permissions import (
    describe_permission,
    describe_permissions,
    summarize_permissions,
)


class PermissionsCatalogTests(unittest.TestCase):
    def test_standard_dangerous_and_normal_permissions(self) -> None:
        cam = describe_permission("android.permission.CAMERA")
        self.assertTrue(cam.sensitive)
        self.assertEqual(cam.category, "相机")
        self.assertIn("相机", cam.description)

        net = describe_permission("android.permission.INTERNET")
        self.assertFalse(net.sensitive)
        self.assertEqual(net.category, "网络与连接")
        self.assertIn("网络", net.title)

        overlay = describe_permission("android.permission.SYSTEM_ALERT_WINDOW")
        self.assertTrue(overlay.sensitive)
        self.assertIn("悬浮窗", overlay.title)

        gms = describe_permission("com.google.android.c2dm.permission.RECEIVE")
        self.assertFalse(gms.sensitive)
        self.assertEqual(gms.category, "Google 服务与商店")

    def test_health_androidx_oem_and_custom_permissions(self) -> None:
        health = describe_permission("android.permission.health.READ_HEART_RATE")
        self.assertTrue(health.sensitive)
        self.assertIn("健康", health.title)

        androidx = describe_permission("com.example.app.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION")
        self.assertFalse(androidx.sensitive)
        self.assertIn("广播隔离", androidx.title)

        mipush = describe_permission("com.example.app.permission.MIPUSH_RECEIVE")
        self.assertFalse(mipush.sensitive)
        self.assertEqual(mipush.category, "厂商推送与角标")

        badge = describe_permission("com.huawei.android.launcher.permission.CHANGE_BADGE")
        self.assertFalse(badge.sensitive)
        self.assertIn("角标", badge.title)

        custom = describe_permission("com.example.app.permission.CUSTOM_SYNC")
        self.assertFalse(custom.sensitive)
        self.assertIn("CUSTOM_SYNC", custom.title)

    def test_describe_permissions_deduplicates_sorts_and_summarizes(self) -> None:
        infos = describe_permissions(
            [
                "com.example.app.permission.MIPUSH_RECEIVE",
                "android.permission.INTERNET",
                "android.permission.CAMERA",
                "android.permission.CAMERA",
                "android.permission.ACCESS_FINE_LOCATION",
            ]
        )
        self.assertEqual(len(infos), 4)
        self.assertTrue(infos[0].sensitive)
        self.assertTrue(infos[1].sensitive)
        self.assertEqual(infos[2].raw, "android.permission.INTERNET")
        self.assertEqual(infos[3].category, "厂商推送与角标")

        summary = summarize_permissions(infos)
        self.assertIn("共 4 项", summary)
        self.assertIn("2 项敏感权限", summary)
        self.assertEqual(summarize_permissions([]), "无需特殊权限")
        self.assertEqual(
            summarize_permissions([describe_permission("android.permission.INTERNET")]),
            "共 1 项常规权限，无敏感权限",
        )


if __name__ == "__main__":
    unittest.main()
