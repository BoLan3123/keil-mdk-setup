# -*- coding: utf-8 -*-
"""客户信息默认值 + µVision 管理员运行设置的确定性单测（含假阳性反例）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import keil_core as k  # noqa: E402


class TestCustomerInfo(unittest.TestCase):
    def test_defaults_are_neutral_and_complete(self):
        d = k.default_customer_info()
        self.assertEqual(set(d), {"first", "last", "email", "org"})
        self.assertTrue(all(str(v).strip() for v in d.values()))
        self.assertTrue(d["email"].endswith(".invalid"))   # 不编造真实邮箱

    def test_empty_plan_is_filled(self):
        self.assertEqual(k.normalize_customer_info({}), k.DEFAULT_CUSTOMER_INFO)

    def test_user_values_win(self):
        plan = {"first": "San", "last": "Zhang", "email": "s@example.com",
                "org": "Lab"}
        self.assertEqual(k.normalize_customer_info(plan), plan)

    def test_partial_and_whitespace(self):
        out = k.normalize_customer_info({"first": "  San  ", "email": "   "})
        self.assertEqual(out["first"], "San")
        self.assertEqual(out["email"], k.DEFAULT_CUSTOMER_INFO["email"])

    def test_defaults_produce_valid_installer_args(self):
        c = k.normalize_customer_info({})
        args = k.build_unattended_args("MDK539.EXE", r"C:\Keil_v5",
                                       c["first"], c["last"], c["email"], c["org"])
        self.assertEqual(args[2], r"-PC:\Keil_v5")
        self.assertTrue(all(a.strip() == a for a in args))
        self.assertIn("-FKeil", args)
        self.assertIn("-E" + k.DEFAULT_CUSTOMER_INFO["email"], args)


class _FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = 1
    HKEY_LOCAL_MACHINE = 2
    KEY_WRITE, KEY_READ, REG_SZ = 3, 4, 1

    def __init__(self, readback=k.RUNASADMIN_VALUE):
        self.readback = readback
        self.written = []

    def CreateKeyEx(self, *args):
        return _FakeKey()

    def OpenKey(self, *args):
        return _FakeKey()

    def SetValueEx(self, key, name, reserved, typ, value):
        self.written.append((name, value))

    def QueryValueEx(self, key, name):
        return (self.readback, 1)


def _make_keil(tmp):
    root = os.path.join(tmp, "Keil_v5")
    os.makedirs(os.path.join(root, "UV4"))
    with open(os.path.join(root, "UV4", "UV4.exe"), "wb") as f:
        f.write(b"MZ")
    return root


class TestUvisionAdmin(unittest.TestCase):
    def test_path_is_deterministic(self):
        self.assertTrue(k.uvision_exe_path(r"C:\Keil_v5").endswith(r"UV4\UV4.exe"))

    def test_disabled_is_explicit(self):
        r = k.configure_uvision_admin("whatever", enabled=False)
        self.assertTrue(r.ok)
        self.assertIn("跳过", r.message)

    def test_missing_uvision_is_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = k.configure_uvision_admin(os.path.join(tmp, "none"))
        self.assertFalse(r.ok)
        self.assertIn("未找到", r.message)

    def test_registry_write_is_read_back_verified(self):
        fake = _FakeWinreg()
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "winreg", fake):
            root = _make_keil(tmp)
            res = k.set_uvision_run_as_admin(root, hives=((1, "HKCU"),))
            self.assertTrue(res["HKCU"][0], res)
            self.assertEqual(fake.written[0][1], k.RUNASADMIN_VALUE)
            r = k.configure_uvision_admin(root)
        self.assertTrue(r.ok, r.detail)
        self.assertIn("Add LIC", r.message)
        self.assertIn("已设置", r.detail)

    def test_readback_mismatch_is_not_reported_as_success(self):
        """防假阳性：写动作执行了但读回值不对，必须判失败。"""
        fake = _FakeWinreg(readback="SOMETHING_ELSE")
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(k, "winreg", fake):
            root = _make_keil(tmp)
            res = k.set_uvision_run_as_admin(root, hives=((1, "HKCU"),))
            r = k.configure_uvision_admin(root)
        self.assertFalse(res["HKCU"][0])
        self.assertFalse(r.ok)
        self.assertIn("SOMETHING_ELSE", r.detail)


if __name__ == "__main__":
    unittest.main()
