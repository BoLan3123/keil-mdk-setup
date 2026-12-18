# -*- coding: utf-8 -*-
"""ST-Link USB 驱动自动安装：确定性单测（含假阳性/失败反例）。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import keil_core as k  # noqa: E402


def make_keil(tmp: str, names=("dpinst_amd64.exe", "dpinst_x86.exe"),
              infs=("stlink_dbg_winusb.inf",)) -> str:
    root = os.path.join(tmp, "Keil_v5")
    drv = os.path.join(root, k.STLINK_DRIVER_SUBDIR)
    os.makedirs(drv, exist_ok=True)
    for name in names:
        with open(os.path.join(drv, name), "wb") as f:
            f.write(b"MZ")
    for name in infs:
        with open(os.path.join(drv, name), "w", encoding="ascii") as f:
            f.write("[Version]\n")
    return root


class TestFindStlinkDriver(unittest.TestCase):
    def test_amd64_prefers_64bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_keil(tmp)
            found = k.find_stlink_driver(root, machine="AMD64")
            self.assertTrue(found.endswith("dpinst_amd64.exe"), found)
            self.assertTrue(os.path.isfile(found))

    def test_x86_prefers_32bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_keil(tmp)
            found = k.find_stlink_driver(root, machine="X86")
            self.assertTrue(found.endswith("dpinst_x86.exe"), found)

    def test_falls_back_when_preferred_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_keil(tmp, names=("dpinst_x86.exe",))
            found = k.find_stlink_driver(root, machine="AMD64")
            self.assertTrue(found.endswith("dpinst_x86.exe"), found)

    def test_missing_driver_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(k.find_stlink_driver(os.path.join(tmp, "none"), "AMD64"), "")
        self.assertEqual(k.find_stlink_driver("", "AMD64"), "")


class TestDriverStoreDetection(unittest.TestCase):
    def test_detects_stlink_inf_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "System32", "DriverStore", "FileRepository")
            os.makedirs(os.path.join(repo, "stlink_dbg_winusb.inf_amd64_1234"))
            self.assertTrue(k.is_stlink_driver_in_store(tmp))

    def test_empty_store_is_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "System32", "DriverStore", "FileRepository"))
            self.assertFalse(k.is_stlink_driver_in_store(tmp))


class TestInstallStlinkDriver(unittest.TestCase):
    def test_disabled_step_is_explicit(self):
        r = k.install_stlink_usb_driver("whatever", enabled=False)
        self.assertTrue(r.ok)
        self.assertIn("跳过", r.message)

    def test_already_installed_does_not_run_anything(self):
        with mock.patch.object(k, "is_stlink_driver_in_store", return_value=True), \
             mock.patch.object(k, "_run_quiet") as run:
            r = k.install_stlink_usb_driver("whatever", log=lambda *_: None)
        self.assertTrue(r.ok)
        self.assertIn("无需重装", r.message)
        run.assert_not_called()

    def test_missing_driver_files_never_claims_installed(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "is_stlink_driver_in_store", return_value=False), \
             mock.patch.object(k, "_run_quiet") as run:
            root = make_keil(tmp, names=(), infs=())
            r = k.install_stlink_usb_driver(root, log=lambda *_: None)
        self.assertIn("未自动安装", r.message)
        self.assertNotIn("已安装", r.message)
        self.assertIn(k.OFFICIAL["stlink_driver"], r.detail)
        run.assert_not_called()

    def test_success_requires_real_driver_store_entry(self):
        """pnputil 返回 0 + 驱动库真实出现 stlink* -> 成功，且使用 /add-driver。"""
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "is_stlink_driver_in_store",
                               side_effect=[False, True]) as store, \
             mock.patch.object(k, "_run_quiet", return_value=(0, "ok")) as run:
            r = k.install_stlink_usb_driver(make_keil(tmp), log=lambda *_: None)
        self.assertTrue(r.ok, r.detail)
        self.assertIn("已安装", r.message)
        self.assertEqual(store.call_count, 2)          # 复核了真实状态
        argv = run.call_args[0][0]
        self.assertIn("/add-driver", argv)
        self.assertIn("/install", argv)

    def test_returncode_zero_without_store_entry_is_a_failure(self):
        """防假阳性：工具都说成功但驱动库是空的，必须判失败并给出手动路径。"""
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "is_stlink_driver_in_store", return_value=False), \
             mock.patch.object(k, "_run_quiet", return_value=(0, "ok")):
            r = k.install_stlink_usb_driver(make_keil(tmp), log=lambda *_: None)
        self.assertFalse(r.ok)
        self.assertIn("未成功", r.message)
        self.assertIn("手动", r.detail)

    def test_falls_back_to_dpinst_when_pnputil_path_fails(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "is_stlink_driver_in_store",
                               side_effect=[False, False, True]), \
             mock.patch.object(k, "_run_quiet", return_value=(2, "err")) as run:
            r = k.install_stlink_usb_driver(make_keil(tmp), log=lambda *_: None)
        self.assertTrue(r.ok, r.detail)
        self.assertIn("dpinst", r.message)
        self.assertIn("/Q", run.call_args[0][0])

    def test_exception_is_reported_not_swallowed(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "is_stlink_driver_in_store", return_value=False), \
             mock.patch.object(k, "_run_quiet", return_value=(-1, "OSError: blocked")):
            r = k.install_stlink_usb_driver(make_keil(tmp), log=lambda *_: None)
        self.assertFalse(r.ok)
        self.assertIn("blocked", r.detail)

    def test_publisher_trust_failure_gives_actionable_hint(self):
        """真实 VM 复现的错误：签名发布者未受信任 -> 必须给出人工信任/新版驱动指引。"""
        err = "无法添加驱动程序包: 尚未建立对 Authenticode(TM)签名的目录的发布者信任"
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "is_stlink_driver_in_store", return_value=False), \
             mock.patch.object(k, "_run_quiet", return_value=(2, err)):
            r = k.install_stlink_usb_driver(make_keil(tmp), log=lambda *_: None)
        self.assertFalse(r.ok)
        self.assertIn("始终信任", r.detail)
        self.assertIn("STSW-LINK009", r.detail)
        self.assertIn(k.OFFICIAL["stlink_driver"], r.detail)


if __name__ == "__main__":
    unittest.main()
