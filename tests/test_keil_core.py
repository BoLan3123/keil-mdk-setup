# -*- coding: utf-8 -*-
"""核心纯函数的确定性单测：覆盖正常值、边界与反例。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import keil_core as k  # noqa: E402


class TestValidateInstallPath(unittest.TestCase):
    def codes(self, path):
        return {c.code: c for c in k.validate_install_path_text(path)}

    def test_recommended_paths_pass(self):
        for p in (r"C:\Keil_v5", r"D:\Keil5", r"D:\Tools\Keil", r"c:\keil_v5\\"):
            with self.subTest(path=p):
                self.assertFalse(k.has_blocking_error(k.validate_install_path_text(p)), p)

    def test_chinese_path_blocked(self):
        c = self.codes(r"D:\学习资料\Keil")
        self.assertFalse(c["R03"].passed)
        self.assertEqual(c["R03"].severity, "error")
        self.assertTrue(k.has_blocking_error(k.validate_install_path_text(r"D:\学习资料\Keil")))

    def test_space_path_blocked(self):
        c = self.codes(r"C:\Program Files\Keil")
        self.assertFalse(c["R04"].passed)
        self.assertFalse(c["R05"].passed)

    def test_system_protected_dir_blocked(self):
        for p in (r"C:\Windows\Keil", r"C:\ProgramData\Keil", r"c:\program files (x86)\Keil"):
            with self.subTest(path=p):
                self.assertFalse(self.codes(p)["R05"].passed)

    def test_relative_and_unc_blocked(self):
        for p in ("Keil5", r"\\server\share\Keil", "D:Keil"):
            with self.subTest(path=p):
                self.assertFalse(self.codes(p)["R02"].passed)

    def test_empty_and_root_blocked(self):
        self.assertFalse(self.codes("")["R01"].passed)
        self.assertFalse(self.codes("C:\\")["R07"].passed)

    def test_overlong_path_blocked(self):
        p = "C:\\" + "A" * 90
        self.assertFalse(self.codes(p)["R06"].passed)

    def test_illegal_chars_blocked(self):
        self.assertFalse(self.codes(r"C:\Keil*5")["R08"].passed)

    def test_bad_tail_blocked(self):
        self.assertFalse(self.codes(r"C:\Keil.")["R09"].passed)

    def test_repeated_separators_normalized(self):
        self.assertFalse(k.has_blocking_error(k.validate_install_path_text("D:////Keil5")))
        self.assertTrue(self.codes("D:////Keil5")["R08"].passed)

    def test_has_blocking_error_ignores_warning(self):
        checks = [k.Check("X", False, "warn", "仅提示")]
        self.assertFalse(k.has_blocking_error(checks))
        checks.append(k.Check("Y", False, "error", "阻断"))
        self.assertTrue(k.has_blocking_error(checks))


class TestParseVersion(unittest.TestCase):
    def test_four_segments(self):
        self.assertEqual(k.parse_version("5.39.0.0"), (5, 39, 0, 0))

    def test_three_segments_padded(self):
        self.assertEqual(k.parse_version("2.4.1"), (2, 4, 1, 0))

    def test_embedded_version(self):
        self.assertEqual(k.parse_version("5060960::V5.06 update 7 (build 960)::.\\ARMCC"),
                         (5, 6, 0, 0))

    def test_invalid(self):
        self.assertIsNone(k.parse_version(""))
        self.assertIsNone(k.parse_version("unknown"))

    def test_version_boundary(self):
        self.assertGreaterEqual(k.parse_version("5.40.0.0"), (5, 40, 0, 0))
        self.assertLess(k.parse_version("5.39.0.0"), (5, 40, 0, 0))


class TestParseToolsIni(unittest.TestCase):
    def test_sections_keys_and_quotes(self):
        text = ('[UV2]\n'
                'USERTE=1\n'
                'RTEPATH="D:\\keil5\\Arm"\n'
                'CPACKGETPATH=D:\\Keil5\\Arm\\cmsis-toolbox\\bin\n'
                '; comment line\n'
                '[ARM]\n'
                'PATH="D:\\keil5\\ARM\\"\n')
        parsed = k.parse_tools_ini(text)
        self.assertEqual(parsed["UV2"]["RTEPATH"], r"D:\keil5\Arm")
        self.assertEqual(parsed["UV2"]["CPACKGETPATH"], r"D:\Keil5\Arm\cmsis-toolbox\bin")
        self.assertEqual(parsed["ARM"]["PATH"], "D:\\keil5\\ARM\\")
        self.assertNotIn("; comment line", parsed["UV2"])

    def test_empty_text(self):
        self.assertEqual(k.parse_tools_ini(""), {})


class TestPackFilename(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(k.extract_pack_name_version("Keil.STM32F1xx_DFP.2.4.1.pack"),
                         ("Keil.STM32F1xx_DFP", "2.4.1"))
        self.assertEqual(k.extract_pack_name_version("ARM.CMSIS.5.9.0.pack"),
                         ("ARM.CMSIS", "5.9.0"))

    def test_invalid(self):
        for name in ("readme.txt", "Keil.STM32F1xx_DFP.pack", "x.pack", ""):
            with self.subTest(name=name):
                self.assertIsNone(k.extract_pack_name_version(name))


class TestOfficialPackDownload(unittest.TestCase):
    """官方器件包直链与索引解析的确定性规则。"""

    def test_official_pack_url(self):
        self.assertEqual(k.official_pack_url("Keil.STM32F1xx_DFP", "2.4.1"),
                         "https://www.keil.com/pack/Keil.STM32F1xx_DFP.2.4.1.pack")
        self.assertEqual(k.official_pack_url("ARM.CMSIS", "5.9.0"),
                         "https://www.keil.com/pack/ARM.CMSIS.5.9.0.pack")

    def test_parse_pack_index_picks_highest_version(self):
        text = ('<?xml version="1.0"?>\n'
                '<pdsc url="https://www.keil.com/pack/" vendor="Keil" '
                'name="STM32F1xx_DFP" version="2.3.0" />\n'
                '<pdsc url="https://www.keil.com/pack/" vendor="Keil" '
                'name="STM32F1xx_DFP" version="2.4.1" />\n'
                '<pdsc url="https://www.keil.com/pack/" vendor="ARM" '
                'name="CMSIS" version="5.9.0" />\n')
        parsed = k.parse_pack_index(text)
        self.assertEqual(parsed["Keil.STM32F1xx_DFP"], "2.4.1")
        self.assertEqual(parsed["ARM.CMSIS"], "5.9.0")

    def test_parse_pack_index_rejects_bad_rows(self):
        text = ('<pdsc vendor="Keil" name="STM32F1xx_DFP" version="not-a-version" />\n'
                '<pdsc vendor="Keil" name="STM32F1xx_DFP" />\n'
                '<pdsc vendor="ARM" name="CMSIS" version="5.9.0" />\n')
        parsed = k.parse_pack_index(text)
        self.assertEqual(parsed, {"ARM.CMSIS": "5.9.0"})

    def test_parse_pack_index_empty(self):
        self.assertEqual(k.parse_pack_index(""), {})
        self.assertEqual(k.parse_pack_index(None), {})

    def test_fallback_versions_cover_required_packs(self):
        for name in k.REQUIRED_PACKS:
            self.assertIn(name, k.FALLBACK_PACK_VERSIONS)
            self.assertIsNotNone(k.parse_version(k.FALLBACK_PACK_VERSIONS[name]))


class TestOfficialMdkDownload(unittest.TestCase):
    """Arm/Keil 官方 CDN 直链规则的确定性校验。"""

    def test_official_mdk_url(self):
        self.assertEqual(k.official_mdk_url("539"),
                         "https://armkeil.blob.core.windows.net/eval/MDK539.EXE")
        self.assertEqual(k.official_mdk_url("542"),
                         "https://armkeil.blob.core.windows.net/eval/MDK542.exe")

    def test_unknown_version_falls_back(self):
        self.assertEqual(k.official_mdk_url("999"),
                         k.official_mdk_url(k.MDK_EVAL_DEFAULT))

    def test_eval_sizes_are_plausible(self):
        for version, info in k.MDK_EVAL.items():
            self.assertGreater(info["size"], 500_000_000, version)
            self.assertTrue(info["file"].lower().endswith(".exe"), version)


class TestMdkSegmentedDownload(unittest.TestCase):
    """多连接分段下载的关键规则（真实 HTTP 行为由 vmtest/verify_mdk_download.py 覆盖）。"""

    def test_chunk_size_scales_with_file(self):
        self.assertEqual(k.mdk_chunk_size(3 * 1048576), 262144)
        self.assertEqual(k.mdk_chunk_size(100 * 1048576), 2097152)
        self.assertEqual(k.mdk_chunk_size(k.MDK_EVAL["539"]["size"]), 2097152)

    def test_chunk_count_keeps_workers_busy(self):
        """分片数必须远大于连接上限，否则最后一批连接会闲着。"""
        size = k.MDK_EVAL["539"]["size"]
        chunk = k.mdk_chunk_size(size)
        n = (size + chunk - 1) // chunk
        self.assertLess(n, 1000)
        self.assertGreaterEqual(n, k.MDK_CONNECTIONS * 2)

    def test_connection_ramp_is_bounded(self):
        self.assertGreaterEqual(k.MDK_CONNECTIONS, 64)
        self.assertLessEqual(k.MDK_CONNECTIONS, 256)
        self.assertLess(k.MDK_START_CONNECTIONS, k.MDK_CONNECTIONS)
        self.assertGreater(k.MDK_START_CONNECTIONS, 0)

    def test_gated_workers_finish_fast_when_work_runs_out(self):
        """起步连接数 < 上限时，剩余线程不能被爬升周期白等（否则小文件要多花 5 秒）。"""
        payload = b"MZ" + b"ramp-gate" * 65536          # ~576 KB，3 片

        class Range:
            def __init__(self, body):
                self.body = body

            def __call__(self, handler):
                header = handler.headers.get("Range") or ""
                if header:
                    start = int(header.split("=", 1)[1].split("-", 1)[0])
                    body = self.body[start:]
                    handler.send_response(206)
                    handler.send_header("Content-Range",
                                        "bytes %d-%d/%d" % (start, len(self.body) - 1,
                                                            len(self.body)))
                else:
                    body = self.body
                    handler.send_response(200)
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)

        responder = Range(payload)

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                responder(self)

            def log_message(self, *_a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        old_cdn = k.OFFICIAL["mdk_eval_cdn"]
        old_entry = k.MDK_EVAL.get("ramp")
        try:
            k.OFFICIAL["mdk_eval_cdn"] = "http://127.0.0.1:%d/" % server.server_address[1]
            k.MDK_EVAL["ramp"] = {"file": "RAMP.EXE", "size": len(payload)}
            with tempfile.TemporaryDirectory() as td:
                t0 = time.time()
                path, note = k.download_mdk_installer(
                    td, "ramp", timeout=30, connections=8, start_connections=2)
                elapsed = time.time() - t0
                self.assertTrue(path, note)
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), payload)
                self.assertLess(elapsed, 4.0)
        finally:
            k.OFFICIAL["mdk_eval_cdn"] = old_cdn
            if old_entry is None:
                k.MDK_EVAL.pop("ramp", None)
            else:
                k.MDK_EVAL["ramp"] = old_entry
            server.shutdown()
            server.server_close()

    def test_server_without_range_falls_back_to_single_stream(self):
        """代理/服务器不认 Range（回 200）时必须回退单连接，而不是卡死或产出坏文件。"""
        payload = b"MZ" + b"no-range-fallback" * 40960          # ~700 KB

        class NoRange(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_a):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), NoRange)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        old_cdn = k.OFFICIAL["mdk_eval_cdn"]
        old_entry = k.MDK_EVAL.get("norange")
        try:
            k.OFFICIAL["mdk_eval_cdn"] = "http://127.0.0.1:%d/" % server.server_address[1]
            k.MDK_EVAL["norange"] = {"file": "NORANGE.EXE", "size": len(payload)}
            with tempfile.TemporaryDirectory() as td:
                path, note = k.download_mdk_installer(td, "norange", timeout=60)
                self.assertTrue(path, note)
                self.assertEqual(os.path.getsize(path), len(payload))
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), payload)
        finally:
            k.OFFICIAL["mdk_eval_cdn"] = old_cdn
            if old_entry is None:
                k.MDK_EVAL.pop("norange", None)
            else:
                k.MDK_EVAL["norange"] = old_entry
            server.shutdown()
            server.server_close()


class TestUnattendedArgs(unittest.TestCase):
    def test_glued_options_and_order(self):
        args = k.build_unattended_args("MDK539.EXE", r"C:\Keil_v5", "San", "Zhang",
                                      "san@example.com", "Lab")
        self.assertEqual(args[1], "--batch-install")
        self.assertIn(r"-PC:\Keil_v5", args)
        self.assertIn("-FSan", args)
        self.assertIn("-LZhang", args)
        self.assertIn("-Esan@example.com", args)
        self.assertIn("-OLab", args)
        self.assertFalse(any(" " in a for a in args))


class TestRecommendPath(unittest.TestCase):
    def test_existing_install_wins(self):
        r = k.recommend_install_path("5.39.0.0", r"C:\Users\one\AppData\Local",
                                     [r"D:\Keil5"])
        self.assertEqual(r.path, r"D:\Keil5")

    def test_new_mdk_540_uses_localappdata(self):
        r = k.recommend_install_path("5.42.0.0", r"C:\Users\one\AppData\Local", [])
        self.assertEqual(r.path, os.path.join(r"C:\Users\one\AppData\Local", "Keil_v5"))

    def test_old_mdk_uses_c_keil_v5(self):
        r = k.recommend_install_path("5.39.0.0", r"C:\Users\one\AppData\Local", [])
        self.assertEqual(r.path, r"C:\Keil_v5")

    def test_non_ascii_localappdata_falls_back(self):
        r = k.recommend_install_path("5.42.0.0", r"C:\Users\张三\AppData\Local", [])
        self.assertEqual(r.path, r"C:\Keil_v5")


class TestProjectXml(unittest.TestCase):
    def test_all_placeholders_replaced(self):
        tpl = "<Device>{{DEVICE}}</Device><PackID>{{PACK_ID}}</PackID>"
        out = k.render_project_xml(tpl, {"DEVICE": "STM32F103C8",
                                         "PACK_ID": "Keil.STM32F1xx_DFP.2.4.1"})
        self.assertIn("STM32F103C8", out)
        self.assertNotIn("{{", out)

    def test_leftover_placeholder_raises(self):
        with self.assertRaises(ValueError):
            k.render_project_xml("<Device>{{DEVICE}}</Device>", {})

    def test_bundled_template(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "assets", "base.uvprojx")
        with open(path, "r", encoding="utf-8") as f:
            tpl = f.read()
        out = k.render_project_xml(tpl, {
            "TARGET_NAME": "STM32F103C8", "DEVICE": "STM32F103C8",
            "PACK_ID": "Keil.STM32F1xx_DFP.2.4.1",
            "PACK_URL": k.OFFICIAL["f1_pack"], "OUTPUT_NAME": "F103C8_Blink",
            "CC_USED": "5060960::V5.06 update 7 (build 960)::.\\ARMCC",
            "UAC6": "0",
        })
        self.assertIn("<Device>STM32F103C8</Device>", out)
        self.assertIn("startup_stm32f10x_md.s", out)
        self.assertIn("<FileName>main.c</FileName>", out)
        self.assertIn("<uAC6>0</uAC6>", out)
        self.assertNotIn("USE_STDPERIPH_DRIVER", out)
        self.assertNotIn("{{", out)


class TestArmCompilerSelection(unittest.TestCase):
    """全新 MDK 只带 AC6，模板必须按实际安装选编译器，否则空白机编译必挂。"""

    def test_ac5_preferred_when_armcc_present(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "ARM", "ARMCC", "bin"))
            open(os.path.join(td, "ARM", "ARMCC", "bin", "armcc.exe"), "wb").close()
            os.makedirs(os.path.join(td, "ARM", "ARMCLANG", "bin"))
            open(os.path.join(td, "ARM", "ARMCLANG", "bin", "armclang.exe"), "wb").close()
            cc, uac6 = k.detect_arm_compiler(td)
        self.assertEqual(uac6, "0")
        self.assertIn("V5.06", cc)
        self.assertNotIn("ARMCLANG", cc)

    def test_ac6_used_when_only_armclang(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "ARM", "ARMCLANG", "bin"))
            open(os.path.join(td, "ARM", "ARMCLANG", "bin", "armclang.exe"), "wb").close()
            cc, uac6 = k.detect_arm_compiler(td)
        self.assertEqual(uac6, "1")
        self.assertIn("ARMCLANG", cc)

    def test_no_compiler_falls_back_to_ac5(self):
        with tempfile.TemporaryDirectory() as td:
            cc, uac6 = k.detect_arm_compiler(td)
        self.assertEqual((cc, uac6), (k.AC5_CC_USED, "0"))

    def test_keil_root_from_pack_root(self):
        self.assertEqual(k.keil_root_from_pack_root(r"D:\Keil_v5\Arm\PACK"),
                         r"D:\Keil_v5")
        self.assertEqual(k.keil_root_from_pack_root(r"D:\Keil_v5\Arm"), r"D:\Keil_v5")
        self.assertEqual(k.keil_root_from_pack_root(""), "")


class TestEvaluateBuildLog(unittest.TestCase):
    def test_success_requires_all_three_signals(self):
        good = "compiling main.c...\nProgram Size: Code=444 RO-data=252\n".\
               replace("compiling", "linking") + "0 Error(s), 0 Warning(s)."
        r = k.evaluate_build_log(good, 0, True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["errors"], 0)

    def test_warning_exit_code_is_tolerated(self):
        """实测 UV4 退出码 1 = 编译通过但有告警（AC6 常见），不能判失败。"""
        r = k.evaluate_build_log("0 Error(s), 3 Warning(s).", 1, True)
        self.assertTrue(r["ok"], r)
        self.assertIn("3 条告警", r["conclusion"])

    def test_error_exit_code_is_failure(self):
        r = k.evaluate_build_log("0 Error(s), 0 Warning(s).", 2, True)
        self.assertFalse(r["ok"])

    def test_reported_errors_is_failure(self):
        r = k.evaluate_build_log("2 Error(s), 0 Warning(s).", 0, True)
        self.assertFalse(r["ok"])

    def test_missing_log_is_failure_no_false_positive(self):
        r = k.evaluate_build_log("", 0, True)
        self.assertFalse(r["ok"])
        self.assertIn("没有 Error(s)", r["reasons"][0])

    def test_missing_artifact_is_failure(self):
        r = k.evaluate_build_log("0 Error(s), 0 Warning(s).", 0, False)
        self.assertFalse(r["ok"])


class TestLicenseText(unittest.TestCase):
    def test_contains_official_free_license_and_no_crack_instructions(self):
        text = k.license_guidance_text()
        self.assertIn("MDK-Community", text)
        self.assertIn(k.OFFICIAL["license_server"], text)
        self.assertIn("不提供", text)


class TestGenerateTemplateProject(unittest.TestCase):
    """回归：DFP 启动文件带只读属性时，重复生成工程不得失败。"""

    def test_overwrite_readonly_startup(self):
        import stat
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "pack", "Keil", "STM32F1xx_DFP", "2.4.1",
                               "Device", "Source", "ARM")
            os.makedirs(src)
            with open(os.path.join(src, "startup_stm32f10x_md.s"), "w",
                      encoding="utf-8") as f:
                f.write("; minimal startup placeholder\n")
            pack_root = os.path.join(td, "pack")
            dest = os.path.join(td, "proj")
            k.generate_template_project(dest, pack_root, "Keil.STM32F1xx_DFP.2.4.1")
            startup = os.path.join(dest, "startup_stm32f10x_md.s")
            os.chmod(startup, stat.S_IREAD)  # 模拟 DFP 只读属性
            info = k.generate_template_project(dest, pack_root, "Keil.STM32F1xx_DFP.2.4.1")
            self.assertTrue(os.path.isfile(info["project_file"]))
            self.assertTrue(os.access(startup, os.W_OK))
            with open(info["project_file"], encoding="utf-8") as f:
                self.assertIn("STM32F103C8", f.read())


if __name__ == "__main__":
    unittest.main(verbosity=2)
