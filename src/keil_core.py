# -*- coding: utf-8 -*-
"""Keil5 + STM32F103C8T6 一键环境配置器 —— 核心逻辑。

设计约束：
* 所有判定规则写成无 IO 的纯函数（validate_install_path_text / parse_tools_ini /
  parse_version / render_project_xml / build_unattended_args / evaluate_build_log ...），
  单测可直接覆盖边界与反例；运行时检查单独放在 *_runtime / IO 函数中。
* 本工具只执行官方公开的安装与授权流程，不提供、不包含、不调用任何绕过
  商业软件授权的功能（注册机、License 伪造、破解补丁等）。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from ctypes import wintypes
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Callable, Iterable, Sequence

try:
    import winreg
except ImportError:  # pragma: no cover - 非 Windows
    winreg = None

# ---------------------------------------------------------------------------
# 官方资料（已联网核实，见调研报告）
# ---------------------------------------------------------------------------
OFFICIAL = {
    "mdk_download": "https://www.keil.com/demo/eval/arm.htm",
    "mdk_eval_cdn": "https://armkeil.blob.core.windows.net/eval/",
    "mdk_product": "https://www.keil.com/download/product/",
    "install_doc": "https://developer.arm.com/documentation/101407/0542/About-uVision/Installation",
    "pack_index": "https://www.keil.com/dd2/pack/",
    "pack_direct": "https://www.keil.com/pack/",
    "pack_pidx": "https://www.keil.com/pack/index.pidx",
    "f1_pack": "https://www.keil.com/dd2/stmicro/stm32f1xx/",
    "stlink_driver": "https://www.st.com/en/development-tools/stsw-link009.html",
    "community": "https://www.keil.arm.com/mdk-community/",
    "community_activation": "https://www.keil.com/MDKEvaluationRequest",
    "license_server": "https://mdk-preview.keil.arm.com",
    "cubeide": "https://www.st.com/en/development-tools/stm32cubeide.html",
}

DEVICE = {
    "name": "STM32F103C8",
    "vendor": "STMicroelectronics",
    "系列": "STM32F1 Series / Medium Density",
    "flash": "64 KB (0x08000000, 0x10000)",
    "ram": "20 KB (0x20000000, 0x5000)",
    "core": "Cortex-M3",
    "startup": "startup_stm32f10x_md.s",
    "flash_algorithm": "STM32F10x_128.FLM",
}

REQUIRED_PACKS = ("Keil.STM32F1xx_DFP", "ARM.CMSIS")

# Keil 官方器件包为公开免注册直链，已联网实测（2026-11-13）：
#   Keil.STM32F1xx_DFP.2.4.1.pack -> 5,023,774 字节 / application/octet-stream
#   ARM.CMSIS.5.9.0.pack          -> 34,129,867 字节 / application/octet-stream
#   index.pidx                    -> 241,236 字节 / text/plain
# 这些版本与本机 Keil 官方 Pack Installer 缓存的版本一致，作为离线兜底。
FALLBACK_PACK_VERSIONS = {
    "Keil.STM32F1xx_DFP": "2.4.1",
    "ARM.CMSIS": "5.9.0",
}

# Arm/Keil 官方 CDN 的评估版安装包为固定命名直链，无需提交表单，已实测：
#   MDK539.EXE -> 957,603,928 字节 / application/x-msdownload / 首字节 MZ / 支持 Range
#   MDK542.exe -> 892,424,776 字节 / 2025-03-05
# 默认 539：与本机验证过的 MDK 5.39 + DFP 2.4.1 + CMSIS 5.9.0 + AC5 组合一致。
# 工具只「运行时从官方地址下载」，不把商业安装包二进制打包进 exe 再分发。
MDK_EVAL = {
    "539": {"file": "MDK539.EXE", "size": 957603928},
    "542": {"file": "MDK542.exe", "size": 892424776},
}
MDK_EVAL_DEFAULT = "539"
# 单连接访问该 CDN 被限速到 20~30 KB/s，913 MB 要 10 小时以上（表现为"卡在 0%"）。
# 实测同一官方直链的并发吞吐（本机，KB/s）：
#   32 条 2194 / 64 条 4144 / 96 条 6574 / 128 条 8174
# 说明瓶颈是「每连接限速」，不是本地带宽。上限取 128（约 8 MB/s，913 MB 约 2 分钟），
# 起步只开 32 条再逐步爬升：既能在快网络跑满，也不会一上来就把弱网络/代理打爆。
MDK_CONNECTIONS = 128
MDK_START_CONNECTIONS = 32
MDK_RAMP_STEP = 32
MDK_RAMP_SECONDS = 5.0

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Check:
    """一条确定性校验结果。severity: error / warn / info。"""
    code: str
    passed: bool
    severity: str
    message: str


@dataclass(frozen=True)
class Recommendation:
    path: str
    reason: str
    alternative: str
    official_note: str


@dataclass
class KeilInstall:
    root: str
    uv4: str
    version: str = ""
    kind: str = "MDK-ARM"
    source: str = ""
    path_risk: str = ""


@dataclass
class StepResult:
    name: str
    ok: bool
    message: str
    detail: str = ""


@dataclass
class ConfigReport:
    generated_at: str = ""
    machine: str = ""
    recommended_path: str = ""
    chosen_path: str = ""
    path_checks: list = field(default_factory=list)
    installations: list = field(default_factory=list)
    pack_root: str = ""
    installed_packs: dict = field(default_factory=dict)
    offline_packs: list = field(default_factory=list)
    drivers: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)
    project_dir: str = ""
    build: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# 纯函数区（无 IO，可确定性单测）
# ---------------------------------------------------------------------------
_NON_ASCII_RE = re.compile(r"[^\x00-\x7F]")
_ABS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_ILLEGAL_CHARS_RE = re.compile(r'[<>:"|?*\x00-\x1f]')
_PROTECTED_PREFIXES = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
)


def validate_install_path_text(path: str) -> list[Check]:
    """校验 Keil 安装路径文本。规则显式列出，不依赖运行时环境。

    R01 非空 / R02 必须是本地盘符绝对路径 / R03 纯 ASCII（禁中文）/
    R04 无空白 / R05 不在系统受保护目录 / R06 长度上限 80 /
    R07 不能是盘符根目录 / R08 无非法字符 / R09 末段合法。
    """
    raw = path or ""
    p = raw.strip().replace("/", "\\")
    p = re.sub(r"\\+", r"\\", p)  # 合并重复分隔符，保证同一路径得到同一判定
    low = p.lower().rstrip("\\")
    out: list[Check] = []

    out.append(Check("R01", bool(p), "error", "路径不能为空" if not p else "路径非空"))

    is_abs = bool(_ABS_DRIVE_RE.match(p)) and not p.startswith("\\\\")
    out.append(Check("R02", is_abs, "error",
                     "必须使用本地盘符绝对路径（如 C:\\Keil_v5），不支持 UNC/相对路径" if not is_abs
                     else "本地盘符绝对路径"))

    has_non_ascii = bool(_NON_ASCII_RE.search(p))
    out.append(Check("R03", not has_non_ascii, "error",
                     "含中文/非 ASCII 字符，会导致 DFP 解析与 ARMCC 头文件扫描失败" if has_non_ascii
                     else "纯 ASCII 路径"))

    has_space = bool(re.search(r"\s", p))
    out.append(Check("R04", not has_space, "error",
                     "含空格或空白字符，Keil/ARMCC 多组件在此类路径下易出错" if has_space
                     else "无空格"))

    protected = low.startswith(_PROTECTED_PREFIXES)
    out.append(Check("R05", not protected, "error",
                     "系统受保护目录，UAC 会导致写日志/临时文件失败" if protected
                     else "不在系统受保护目录"))

    too_long = len(p) > 80
    out.append(Check("R06", not too_long, "error",
                     "路径超过 80 字符，ARMCC 命令行与临时文件易超长" if too_long
                     else "路径长度 %d ≤ 80" % len(p)))

    is_root = bool(re.match(r"^[A-Za-z]:[\\/]?$", low))
    out.append(Check("R07", not is_root, "error",
                     "不能直接装在盘符根目录" if is_root else "含独立安装目录名"))

    illegal = _ILLEGAL_CHARS_RE.search(p.replace(":\\", "", 1)) if p else None
    out.append(Check("R08", illegal is None, "error",
                     "含非法字符 %r" % (illegal.group() if illegal else "") if illegal
                     else "无非法字符"))

    tail = low.rstrip("\\").split("\\")[-1] if low else ""
    bad_tail = bool(tail) and (tail.endswith(".") or tail in (".", ".."))
    out.append(Check("R09", not bad_tail, "error",
                     "目录名不能以点结尾" if bad_tail else "末段目录名合法"))

    return out


def has_blocking_error(checks: Sequence[Check]) -> bool:
    return any((not c.passed) and c.severity == "error" for c in checks)


def parse_version(text: str) -> tuple[int, int, int, int] | None:
    """从 '5.39.0.0' / '2.4.1' / 'V5.06 update 7' 中提取数字版本，补齐 4 段。"""
    if not text:
        return None
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text))
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)),
            int(m.group(3) or 0), int(m.group(4) or 0))


def parse_tools_ini(text: str) -> dict[str, dict[str, str]]:
    """解析 TOOLS.INI 的 [段] / KEY=VALUE 结构。值去掉首尾引号，但保留内嵌注释。"""
    result: dict[str, dict[str, str]] = {}
    section = ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        m = re.match(r"^\[([^\]]+)\]$", line)
        if m:
            section = m.group(1).strip()
            result.setdefault(section, {})
            continue
        if "=" not in line or not section:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[section][key.strip()] = value
    return result


def extract_pack_name_version(filename: str) -> tuple[str, str] | None:
    """'Keil.STM32F1xx_DFP.2.4.1.pack' -> ('Keil.STM32F1xx_DFP', '2.4.1')。"""
    base = os.path.basename(filename or "")
    m = re.match(r"^(.+?)\.(\d+\.\d+\.\d+(?:\.\d+)?)\.pack$", base, re.IGNORECASE)
    if not m:
        return None
    return m.group(1), m.group(2)


def official_pack_url(name: str, version: str) -> str:
    """拼出 Keil 官方器件包免注册直链（纯函数）。"""
    return "%s%s.%s.pack" % (OFFICIAL["pack_direct"], name, version)


def parse_pack_index(text: str) -> dict[str, str]:
    """解析官方 index.pidx，返回 {'厂商.包名': '最高版本'}（纯函数）。

    索引行形如：
      <pdsc url="https://www.keil.com/pack/" vendor="Keil"
            name="STM32F1xx_DFP" version="2.4.1" />
    同名包多版本时按数字版本取最大；格式异常的行直接跳过，不抛异常。
    """
    result: dict[str, str] = {}
    pattern = re.compile(
        r"<pdsc\b[^>]*?\bvendor\s*=\s*[\"']([^\"']+)[\"']"
        r"[^>]*?\bname\s*=\s*[\"']([^\"']+)[\"']"
        r"[^>]*?\bversion\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
    for m in pattern.finditer(text or ""):
        vendor, name, version = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        if not vendor or not name or not version or parse_version(version) is None:
            continue
        key = "%s.%s" % (vendor, name)
        old = result.get(key)
        if old is None or parse_version(version) > parse_version(old):
            result[key] = version
    return result


def build_unattended_args(installer: str, path: str, first: str,
                          last: str, email: str, org: str) -> list[str]:
    """官方无人值守安装参数：--batch-install -P<路径> -F<名> -L<姓> -E<邮箱> -O<公司>。

    官方文档要求 P/F/L/E/O 的参数值紧跟字母、中间不能有空格；此处以 argv
    列表传参，不需要再加引号。
    """
    return [installer, "--batch-install",
            "-P" + path, "-F" + first, "-L" + last,
            "-E" + email, "-O" + org]


# ---------------------------------------------------------------------------
# 安装器登记信息（Customer Information）
#
# MDK 的官方静默参数 -F/-L/-E/-O 就是交互安装时「Customer Information」页
# 的四项。留空时新电脑的 µVision 里这四项全空白（只是登记信息，不影响功能，
# 但常被误认为授权失败的原因）。给一组明确的中性默认值，用户可自行修改。
# 邮箱使用 RFC 2606 保留域名 .invalid，不编造任何真实个人联系信息。
# ---------------------------------------------------------------------------
DEFAULT_CUSTOMER_INFO = {
    "first": "Keil",
    "last": "User",
    "email": "user@local.invalid",
    "org": "Personal",
}


def default_customer_info() -> dict:
    """纯函数：返回官方安装器登记信息的中性默认值（副本）。"""
    return dict(DEFAULT_CUSTOMER_INFO)


def normalize_customer_info(plan: dict) -> dict:
    """纯函数：plan 中为空的登记项用中性默认值补齐，非空值原样保留。"""
    out = default_customer_info()
    for key in out:
        value = str(plan.get(key, "") or "").strip()
        if value:
            out[key] = value
    return out


def recommend_install_path(mdk_version: str, localappdata: str,
                           existing_roots: Sequence[str]) -> Recommendation:
    """给出应安装到哪个路径的建议（纯函数，环境以参数注入）。"""
    official_note = (
        "官方 µVision 安装文档：MDK 5.39 及更早默认建议 C:\\Keil_v5；"
        "5.40 起默认改为 %LOCALAPPDATA%\\Keil_v5 以缓解 CVE-2022-43701，"
        "使用其他目录需在安装后自行收紧该目录权限。"
    )
    if existing_roots:
        return Recommendation(
            path=existing_roots[0],
            reason="本机已安装 Keil，沿用现有目录可避免多版本 UV4/TOOLS.INI 冲突",
            alternative="C:\\Keil_v5",
            official_note=official_note,
        )
    ver = parse_version(mdk_version or "")
    if ver and ver >= (5, 40, 0, 0):
        candidate = os.path.join(localappdata, "Keil_v5") if localappdata else ""
        if candidate and not _NON_ASCII_RE.search(candidate) and not re.search(r"\s", candidate):
            return Recommendation(
                path=candidate,
                reason="MDK 5.40+ 官方默认 Core 目录，权限模型更安全",
                alternative="D:\\Keil5",
                official_note=official_note,
            )
        return Recommendation(
            path="C:\\Keil_v5",
            reason="本机用户目录含中文/空格，官方默认路径不可用，改用纯英文根目录",
            alternative="D:\\Keil5",
            official_note=official_note,
        )
    return Recommendation(
        path="C:\\Keil_v5",
        reason="纯英文、无空格、非系统受保护目录；MDK 5.39 及更早的官方默认路径",
        alternative="D:\\Keil5",
        official_note=official_note,
    )


AC5_CC_USED = "5060960::V5.06 update 7 (build 960)::.\\ARMCC"
# AC6 的标识串格式与版本强相关（uVision 会拿它去匹配已注册编译器），
# 这里给出兜底值；正常情况下由 detect_arm_compiler() 按实际安装探测生成。
AC6_CC_USED_FALLBACK = "6210000::V6.21::.\\ARMCLANG"


def _ac6_version(armclang: str) -> str:
    """执行 armclang --version 取 "6.21" 这样的版本号（失败则返回空串）。"""
    try:
        cp = subprocess.run([armclang, "--version"], capture_output=True, text=True,
                            timeout=20,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        m = re.search(r"Arm Compiler for Embedded\s+(\d+\.\d+)",
                      (cp.stdout or "") + (cp.stderr or ""))
        if m:
            return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def detect_arm_compiler(keil_root: str) -> tuple[str, str]:
    """探测该 Keil 安装里实际可用的编译器，返回 (pArmCC/pCCUsed 标识串, uAC6)。

    关键事实：全新安装的 MDK 5.39 **只带 Arm Compiler 6（ARMCLANG）**，
    没有 ARM\\ARMCC 目录；模板若固定写 AC5 标识串，UV4 会直接报
    "uses ARM-Compiler 'V5.06 update 7 (build 960)' which is not available"，
    在空白电脑上编译验证必然失败。所以这里按实际安装选择，AC5 优先
    （与已验证组合一致），没有 AC5 就用 AC6 并把 uAC6 置 1。
    """
    if not keil_root:
        return AC5_CC_USED, "0"
    if os.path.isfile(os.path.join(keil_root, "ARM", "ARMCC", "bin", "armcc.exe")):
        return AC5_CC_USED, "0"
    armclang = os.path.join(keil_root, "ARM", "ARMCLANG", "bin", "armclang.exe")
    if os.path.isfile(armclang):
        ver = _ac6_version(armclang)
        if not ver:
            return AC6_CC_USED_FALLBACK, "1"
        major, minor = (ver.split(".") + ["0", "0"])[:2]
        try:
            num = "%d%02d0000" % (int(major), int(minor))
        except ValueError:
            return AC6_CC_USED_FALLBACK, "1"
        return "%s::V%s::.\\ARMCLANG" % (num, ver), "1"
    return AC5_CC_USED, "0"


def keil_root_from_pack_root(pack_root: str) -> str:
    """由 <root>\\Arm\\PACK（或 <root>\\Arm）反推 Keil 安装根目录（纯路径运算）。"""
    if not pack_root:
        return ""
    p = os.path.normpath(pack_root)
    if os.path.basename(p).lower() == "pack":
        p = os.path.dirname(p)
    if os.path.basename(p).lower() == "arm":
        return os.path.dirname(p)
    return ""


def render_project_xml(template: str, params: dict[str, str]) -> str:
    """把骨架模板中的 {{占位符}} 全部替换；残留占位符视为缺陷（抛错，不静默放行）。"""
    out = template
    for key, value in params.items():
        out = out.replace("{{" + key + "}}", value)
    left = re.findall(r"\{\{[A-Z_]+\}\}", out)
    if left:
        raise ValueError("工程模板存在未替换占位符: " + ", ".join(sorted(set(left))))
    return out


def evaluate_build_log(log_text: str, exit_code: int,
                       artifacts_exist: bool) -> dict:
    """确定性判定编译结果。

    判定依据：日志里 0 Error(s) + 产物存在 + 退出码属于「成功或仅有告警」。
    实测 µVision 的退出码语义：0 = 全通过，1 = 编译通过但有 Warning
    （例如 AC6 会对 SystemInit 报 -Wmissing-prototypes），2 = 有错误。
    旧规则把 1 一律判失败，会在只装 AC6 的机器上产生假阴性，故此处放宽。
    """
    m = re.search(r"(\d+)\s+Error\(s\)", log_text or "", re.IGNORECASE)
    errors = int(m.group(1)) if m else None
    m2 = re.search(r"(\d+)\s+Warning\(s\)", log_text or "", re.IGNORECASE)
    warnings = int(m2.group(1)) if m2 else None
    reasons = []
    if exit_code not in (0, 1):
        reasons.append("UV4 退出码 %s（表示编译失败）" % exit_code)
    if errors is None:
        reasons.append("构建日志中没有 Error(s) 统计，无法确认编译结果")
    elif errors > 0:
        reasons.append("构建日志报告 %d 个错误" % errors)
    if not artifacts_exist:
        reasons.append("未找到 .axf/.hex 编译产物")
    ok = not reasons
    conclusion = "编译验证通过" if ok else "编译验证未通过：" + "；".join(reasons)
    if ok and warnings:
        conclusion += "（0 Error(s)，%d 条告警）" % warnings
    return {
        "ok": ok,
        "exit_code": exit_code,
        "errors": errors,
        "warnings": warnings,
        "artifacts_exist": artifacts_exist,
        "reasons": reasons,
        "conclusion": conclusion,
    }


def license_guidance_text() -> str:
    return (
        "【本工具的授权立场】\n"
        "本软件不提供、不包含、不调用任何 Keil 破解功能：不生成序列号、不修改 License "
        "Manager、不注入注册机、不绕过授权校验。破解商业软件违反著作权法与软件许可协议，"
        "且篡改过的 License Manager 常导致调试器无法连接、Flash 下载失败等隐蔽故障。\n\n"
        "【合法的免费路径（非商业用途）】\n"
        "1. MDK-Community（Arm 官方免费版）：无代码大小限制，覆盖全部非商业场景"
        "（爱好者、学生、教学、评估、开源项目）。\n"
        "   激活：µVision → File → License Management → User-Based License →\n"
        "   Activate / Deactivate → 右上角 License Server → 填入\n"
        "   https://mdk-preview.keil.arm.com → Query → 选 Keil MDK Community → Activate。\n"
        "   官方说明：https://www.keil.com/MDKEvaluationRequest\n"
        "2. MDK-Lite / Eval：安装后未激活即为 Lite，免费但代码上限 32 KB，"
        "点灯、小项目足够。\n"
        "3. 完全免费的替代工具链：STM32CubeIDE（ST 官方，GCC）、PlatformIO、"
        "arm-none-eabi-gcc + VS Code，无需 Keil 授权。\n\n"
        "【商业项目】\n"
        "请购买 MDK-Essential / MDK-Plus / MDK-Professional，或使用公司/学校已有的\n"
        "FlexNet 浮动授权（官方支持在 TOOLS.INI 中通过 FLEX_VARIANT/FLEX/FLEX_USE 配置）。\n"
        "商业用途不得使用 MDK-Community。"
    )


def official_sources() -> list[tuple[str, str]]:
    return [
        ("Keil MDK 官方下载/评估版", OFFICIAL["mdk_download"]),
        ("µVision 官方安装文档（含无人值守参数与路径安全说明）", OFFICIAL["install_doc"]),
        ("Keil 官方 Pack 下载总入口", OFFICIAL["pack_index"]),
        ("STM32F1 系列 DFP 页面", OFFICIAL["f1_pack"]),
        ("ST 官方 STSW-LINK009 驱动", OFFICIAL["stlink_driver"]),
        ("MDK-Community 免费版说明", OFFICIAL["community"]),
        ("MDK-Community 激活步骤", OFFICIAL["community_activation"]),
        ("STM32CubeIDE（免费替代工具链）", OFFICIAL["cubeide"]),
    ]


# ---------------------------------------------------------------------------
# 运行时 / IO 区
# ---------------------------------------------------------------------------
def _resource_dir() -> str:
    """兼容 PyInstaller onefile 与源码运行。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "assets")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


def check_path_runtime(path: str, existing_roots: Sequence[str] = ()) -> list[Check]:
    """运行时补充检查：盘符存在、父目录可写、与已装 Keil 是否冲突。"""
    out: list[Check] = []
    p = os.path.abspath(path.strip().replace("/", "\\"))
    drive = os.path.splitdrive(p)[0]
    drive_ok = bool(drive) and os.path.isdir(drive + "\\")
    out.append(Check("RT1", drive_ok, "error",
                     "盘符 %s 不存在" % drive if not drive_ok else "盘符 %s 可用" % drive))

    parent = os.path.dirname(p.rstrip("\\")) or (drive + "\\")
    writable = False
    probe = ""
    try:
        if os.path.isdir(parent):
            probe = tempfile.mkdtemp(prefix="keil_probe_", dir=parent)
            writable = True
            os.rmdir(probe)
        else:
            writable = False
    except OSError:
        writable = False
        try:
            if probe and os.path.isdir(probe):
                os.rmdir(probe)
        except OSError:
            pass
    out.append(Check("RT2", writable, "warn",
                     "父目录 %s 当前不可写，安装 MDK Core 需要管理员权限" % parent
                     if not writable else "父目录可写"))

    normalized = os.path.normcase(os.path.normpath(p))
    conflicts = [r for r in existing_roots
                 if os.path.normcase(os.path.normpath(r)) != normalized]
    out.append(Check("RT3", not conflicts, "warn",
                     "本机另有 Keil 安装在 %s，多份 UV4/TOOLS.INI 可能冲突" % ", ".join(conflicts)
                     if conflicts else "无多版本安装冲突"))
    return out


def _pe_file_version(path: str) -> str:
    """用 Windows version.dll 读取 PE 文件版本，不依赖第三方包。"""
    if os.name != "nt":
        return ""
    try:
        ver = ctypes.WinDLL("version.dll")
        ver.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        ver.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        handle = wintypes.DWORD(0)
        size = ver.GetFileVersionInfoSizeW(path, ctypes.byref(handle))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        ver.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                            wintypes.DWORD, ctypes.c_void_p]
        ver.GetFileVersionInfoW.restype = wintypes.BOOL
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return ""
        ver.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                      ctypes.POINTER(ctypes.c_void_p),
                                      ctypes.POINTER(wintypes.UINT)]
        ver.VerQueryValueW.restype = wintypes.BOOL
        ptr = ctypes.c_void_p()
        length = wintypes.UINT(0)
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [("dwSignature", wintypes.DWORD),
                        ("dwStrucVersion", wintypes.DWORD),
                        ("dwFileVersionMS", wintypes.DWORD),
                        ("dwFileVersionLS", wintypes.DWORD),
                        ("dwProductVersionMS", wintypes.DWORD),
                        ("dwProductVersionLS", wintypes.DWORD),
                        ("dwFileFlagsMask", wintypes.DWORD),
                        ("dwFileFlags", wintypes.DWORD),
                        ("dwFileOS", wintypes.DWORD),
                        ("dwFileType", wintypes.DWORD),
                        ("dwFileSubtype", wintypes.DWORD),
                        ("dwFileDateMS", wintypes.DWORD),
                        ("dwFileDateLS", wintypes.DWORD)]

        info = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return "%d.%d.%d.%d" % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:
        return ""


def iter_uninstall_entries() -> list[dict]:
    """枚举卸载注册表，返回 DisplayName 等字段（只读）。"""
    entries: list[dict] = []
    if winreg is None:
        return entries
    hives = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", 0),
    ]
    for hive, sub, flag in hives:
        try:
            key = winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | flag)
        except OSError:
            continue
        try:
            count = winreg.QueryInfoKey(key)[0]
            for i in range(count):
                try:
                    name = winreg.EnumKey(key, i)
                    item = winreg.OpenKey(key, name)
                    rec = {}
                    for fieldname in ("DisplayName", "DisplayVersion", "DisplayIcon",
                                      "InstallLocation", "Publisher", "UninstallString"):
                        try:
                            rec[fieldname] = winreg.QueryValueEx(item, fieldname)[0]
                        except OSError:
                            rec[fieldname] = ""
                    entries.append(rec)
                    winreg.CloseKey(item)
                except OSError:
                    continue
        finally:
            winreg.CloseKey(key)
    return entries


def discover_installations() -> list[KeilInstall]:
    """从卸载注册表 + 各盘常见目录定位 Keil 安装，去重并读取 UV4 版本。"""
    found: dict[str, KeilInstall] = {}

    def add(root: str, source: str) -> None:
        if not root:
            return
        root = os.path.normpath(root)
        uv4 = os.path.join(root, "UV4", "UV4.exe")
        if not os.path.isfile(uv4):
            return
        key = os.path.normcase(root)
        if key in found:
            return
        names = {n.lower() for n in os.listdir(root)} if os.path.isdir(root) else set()
        kind = "MDK-ARM" if ("arm" in names or "armclang" in names or "armcc" in names) else "C51/其他"
        risk = "路径含中文/非 ASCII 字符，建议迁移" if _NON_ASCII_RE.search(root) else ""
        found[key] = KeilInstall(root=root, uv4=uv4,
                                 version=_pe_file_version(uv4), kind=kind,
                                 source=source, path_risk=risk)

    for rec in iter_uninstall_entries():
        text = "%s %s" % (rec.get("DisplayName", ""), rec.get("Publisher", ""))
        if re.search(r"keil|mdk|vision", text, re.IGNORECASE):
            icon = str(rec.get("DisplayIcon", "")).split(",")[0].strip('"')
            if icon.lower().endswith("uv4.exe") and os.path.isfile(icon):
                add(os.path.dirname(os.path.dirname(icon)), "卸载注册表")
            loc = str(rec.get("InstallLocation", "")).strip('"')
            if loc:
                add(loc, "卸载注册表")

    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [os.path.join(local, "Keil_v5")] if local else []
    for letter in "CDEFGH":
        base = letter + ":\\"
        if not os.path.isdir(base):
            continue
        for name in ("Keil_v5", "Keil5", "Keil", "Keil_v5_ARM"):
            candidates.append(os.path.join(base, name))
        try:
            for name in os.listdir(base):
                full = os.path.join(base, name)
                if not os.path.isdir(full):
                    continue
                if re.match(r"^keil", name, re.IGNORECASE):
                    candidates.append(full)
                # 捕获中文目录等非常规命名的 Keil 安装（例如 D:\天问Block），
                # 以便在路径建议里明确提示风险。
                if os.path.isfile(os.path.join(full, "UV4", "UV4.exe")):
                    candidates.append(full)
        except OSError:
            pass
    for c in candidates:
        if os.path.isdir(c):
            add(c, "常见路径扫描")

    return sorted(found.values(), key=lambda x: x.root)


def read_tools_ini(root: str) -> dict[str, dict[str, str]]:
    """只读 TOOLS.INI；出于隐私仅返回与路径/工具链有关的键，不返回授权串。"""
    path = os.path.join(root, "TOOLS.INI")
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        parsed = parse_tools_ini(f.read())
    keep = {"RTEPATH", "CPACKGETPATH", "PATH", "PATH1", "ARMCCPATH0", "ARMCCPATH1",
            "VERSION", "TOOL_VARIANT"}
    return {sec: {k: v for k, v in vals.items() if k.upper() in keep}
            for sec, vals in parsed.items()}


def resolve_pack_root(keil_root: str, tools: dict | None = None) -> str:
    """按 TOOLS.INI 的 RTEPATH 优先定位 Pack 根目录。"""
    tools = tools if tools is not None else read_tools_ini(keil_root)
    for sec in ("UV2", "ARM", "ARMADS"):
        val = tools.get(sec, {}).get("RTEPATH")
        if val and os.path.isdir(val):
            return os.path.normpath(val)
    candidate = os.path.join(keil_root, "ARM", "PACK")
    if os.path.isdir(candidate):
        return candidate
    local = os.environ.get("LOCALAPPDATA", "")
    return os.path.join(local, "Arm", "Packs") if local else candidate


def list_installed_packs(pack_root: str) -> dict[str, list[str]]:
    """扫描 <root>/<Vendor>/<PackName>/<Version> 与其中的 .pdsc，返回 包名 -> 版本列表。"""
    result: dict[str, list[str]] = {}
    if not os.path.isdir(pack_root):
        return result
    try:
        vendors = [d for d in os.listdir(pack_root)
                   if os.path.isdir(os.path.join(pack_root, d)) and not d.startswith(".")]
    except OSError:
        return result
    for vendor in vendors:
        vdir = os.path.join(pack_root, vendor)
        try:
            packs = [d for d in os.listdir(vdir) if os.path.isdir(os.path.join(vdir, d))]
        except OSError:
            continue
        for pack in packs:
            pdir = os.path.join(vdir, pack)
            try:
                versions = [d for d in os.listdir(pdir)
                            if os.path.isdir(os.path.join(pdir, d))
                            and parse_version(d) is not None]
            except OSError:
                continue
            if versions:
                # 只有版本目录内存在 .pdsc（Pack 描述文件）才认定为已安装，
                # 避免把 Flash/Examples 等同名目录误判为器件包（防假阳性）。
                confirmed = []
                for v in versions:
                    try:
                        names = os.listdir(os.path.join(pdir, v))
                    except OSError:
                        continue
                    if any(n.lower().endswith(".pdsc") for n in names):
                        confirmed.append(v)
                if confirmed:
                    key = "%s.%s" % (vendor, pack)
                    result.setdefault(key, [])
                    for v in confirmed:
                        if v not in result[key]:
                            result[key].append(v)
    return result


def find_offline_packs(keil_root: str, pack_root: str,
                       extra_dirs: Sequence[str] = ()) -> list[str]:
    """查找可离线安装的官方 .pack（本机 Keil 的 .Download 缓存 + 用户指定目录）。"""
    dirs = [os.path.join(keil_root, "Arm", ".Download"),
            os.path.join(keil_root, "ARM", "PACK", ".Download"),
            os.path.join(pack_root, ".Download")]
    dirs.extend(extra_dirs)
    seen: set[str] = set()
    out: list[str] = []
    for d in dirs:
        if not os.path.isdir(d):
            continue
        try:
            files = os.listdir(d)
        except OSError:
            continue
        for name in files:
            if not name.lower().endswith(".pack"):
                continue
            full = os.path.join(d, name)
            key = os.path.normcase(full)
            if key in seen:
                continue
            seen.add(key)
            parsed = extract_pack_name_version(name)
            if parsed and parsed[0] in REQUIRED_PACKS:
                out.append(full)
    return sorted(out)


def detect_drivers() -> dict:
    """检查调试器/串口驱动的安装痕迹与当前已连接的设备（只读）。"""
    entries = iter_uninstall_entries()
    keil_usb = [e.get("DisplayName", "") for e in entries
                if re.search(r"keil.*tools by arm", str(e.get("DisplayName", "")), re.IGNORECASE)]
    st_driver = [e.get("DisplayName", "") for e in entries
                 if re.search(r"stsw-link|st-link.*driver|stm.*stlink", str(e.get("DisplayName", "")), re.IGNORECASE)]
    ch_driver = [e.get("DisplayName", "") for e in entries
                 if re.search(r"ch34[01]|usb-serial.*ch340|wch", str(e.get("DisplayName", "")), re.IGNORECASE)]
    pnp: list[str] = []
    try:
        cp = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
             "Where-Object { $_.FriendlyName -match 'ST-Link|STLink|CMSIS-DAP|J-Link|CH340|USB-SERIAL|ULINK' } | "
             "ForEach-Object { $_.FriendlyName }"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pnp = [line.strip() for line in (cp.stdout or "").splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        pass
    return {
        "keil_usb_driver": keil_usb,
        "stlink_driver": st_driver,
        "stlink_in_store": is_stlink_driver_in_store(),
        "ch34x_driver": ch_driver,
        "connected_devices": pnp,
    }


# ---------------------------------------------------------------------------
# ST-Link USB 驱动（Keil MDK 安装包自带，只是默认不会自动装进系统）
#
# MDK 完整安装会把 ST 官方驱动放在 <Keil>\ARM\STLink\USBDriver：
#   dpinst_amd64.exe / dpinst_x86.exe、stlink_dbg_winusb.inf、各 .cat 签名文件，
# 以及 ST-Link 的 AGDI 插件 ST-LINKIII-KEIL_SWO.dll（TOOLS.INI 里注册为
# TDRV6 "ST-Link Debugger"）。也就是说「文件一个不少」，缺的是把 USB 驱动
# 真正注册到 Windows 驱动库这一步。不装的话设备管理器里 ST-Link 带黄叹号，
# µVision 会提示找不到调试器 / 无法连接。
# ---------------------------------------------------------------------------

STLINK_DRIVER_SUBDIR = os.path.join("ARM", "STLink", "USBDriver")
DPINST_QUIET_ARGS = ("/Q", "/SE")          # DPInst：静默 + 跳过 EULA 页


def find_stlink_driver(keil_root: str, machine: str | None = None) -> str:
    """纯函数：在已装 Keil 中定位官方自带的 ST-Link USB 驱动安装器。

    返回 dpinst*.exe 的完整路径；找不到时返回空串。
    ``machine`` 便于单测注入（默认读取 PROCESSOR_ARCHITECTURE）。
    """
    if not keil_root:
        return ""
    base = os.path.join(keil_root, STLINK_DRIVER_SUBDIR)
    arch = (machine if machine is not None
            else os.environ.get("PROCESSOR_ARCHITECTURE", "")).upper()
    names = (["dpinst_amd64.exe", "dpinst_x86.exe"] if arch == "AMD64"
             else ["dpinst_x86.exe", "dpinst_amd64.exe"])
    for name in names:
        path = os.path.join(base, name)
        if os.path.isfile(path):
            return path
    return ""


def is_stlink_driver_in_store(windir: str | None = None) -> bool:
    """只读：检查 ST 官方 WinUSB 驱动是否已进入 Windows 驱动库。"""
    root = windir or os.environ.get("WINDIR", r"C:\Windows")
    pattern = os.path.join(root, "System32", "DriverStore", "FileRepository",
                           "stlink*")
    import glob
    return bool(glob.glob(pattern))


def find_stlink_infs(keil_root: str) -> list[str]:
    """纯函数：列出 Keil 自带的 ST 官方 INF 驱动描述文件（按重要程度排序）。"""
    if not keil_root:
        return []
    base = os.path.join(keil_root, STLINK_DRIVER_SUBDIR)
    names = ("stlink_dbg_winusb.inf", "stlink_bridge_winusb.inf",
             "stlink_VCP.inf")
    return [p for p in (os.path.join(base, n) for n in names) if os.path.isfile(p)]


def _run_quiet(argv: list[str], timeout: int = 180) -> tuple[int, str]:
    """执行一个静默外部命令，返回 (退出码, 输出摘要)。"""
    try:
        cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return cp.returncode, ((cp.stdout or "") + (cp.stderr or ""))[:800]
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "%s: %s" % (type(exc).__name__, exc)


def install_stlink_usb_driver(keil_root: str, log: Callable[[str], None] = print,
                              enabled: bool = True) -> StepResult:
    """把 Keil 自带的官方 ST-Link USB 驱动装进 Windows 驱动库。

    判定以「驱动库里真的出现 stlink*」为准（防返回码假阳性/假阴性）：
      1) 已在库中 -> 直接跳过；
      2) pnputil /add-driver <inf> /install 逐个安装官方 INF（Win10/11 自带）；
      3) 仍未入库 -> 回退 Keil 自带 dpinst /Q；
      4) 都没有成功 -> 明确报失败并给出手动运行路径，绝不伪造成功。
    仅使用 Keil 安装包内的官方签名驱动，不引入第三方、不涉及授权。
    """
    name = "调试器驱动"
    if not enabled:
        return StepResult(name, True, "已按配置跳过 ST-Link USB 驱动安装", "")
    if is_stlink_driver_in_store():
        return StepResult(name, True, "ST-Link USB 驱动已在 Windows 驱动库中，无需重装", "")

    notes: list[str] = []
    # 路径 1：pnputil（Windows 自带，最可靠的静默装 INF 方式）
    pnputil = os.path.join(os.environ.get("WINDIR", r"C:\Windows"),
                           "System32", "pnputil.exe")
    infs = find_stlink_infs(keil_root)
    if os.path.isfile(pnputil) and infs:
        log("安装 ST-Link USB 驱动（pnputil /add-driver）")
        for inf in infs:
            code, out = _run_quiet([pnputil, "/add-driver", inf, "/install"])
            notes.append("%s: exit=%d %s" % (os.path.basename(inf), code, out.strip()[:200]))
            log("  驱动 %s -> exit=%d" % (os.path.basename(inf), code))
        if is_stlink_driver_in_store():
            notes.append("复核：驱动库已出现 stlink* 目录")
            return StepResult(name, True,
                              "已安装 Keil 内置 ST-Link USB 驱动（pnputil，%d 个官方 INF）" % len(infs),
                              "\n".join(notes))
    # 路径 2：Keil 自带 dpinst
    exe = find_stlink_driver(keil_root)
    if exe:
        log("回退安装 ST-Link USB 驱动：%s" % exe)
        code, out = _run_quiet([exe, *DPINST_QUIET_ARGS], timeout=300)
        notes.append("dpinst %s: exit=%d %s" % (os.path.basename(exe), code, out.strip()[:300]))
        if is_stlink_driver_in_store():
            notes.append("复核：驱动库已出现 stlink* 目录")
            return StepResult(name, True,
                              "已安装 Keil 内置 ST-Link USB 驱动（dpinst）",
                              "\n".join(notes))
    # 未找到任何可安装驱动：如实说明，不把「只读检查」写成「已安装」
    if not infs and not exe:
        return StepResult(
            name, True,
            "未自动安装 ST-Link USB 驱动（已装 Keil 中未找到内置驱动文件）",
            "Keil 内置驱动路径：%s；官方 STSW-LINK009：%s" %
            (os.path.join(keil_root or "<未安装 Keil>", STLINK_DRIVER_SUBDIR),
             OFFICIAL["stlink_driver"]))
    joined = "\n".join(notes)
    trust_issue = ("发布者信任" in joined or "Authenticode" in joined
                   or "0x80030000" in joined or str(0x80030000) in joined)
    if trust_issue:
        hint = (
            "Windows 未信任 Keil 内置驱动所带的旧版数字签名，静默安装被系统拒绝。"
            "请右键『以管理员身份运行』%s，在 Windows 安全弹窗中勾选"
            "『始终信任来自 STMicroelectronics 的软件』并点安装；"
            "或到 ST 官网下载新版 STSW-LINK009 / 安装 STM32CubeProgrammer"
            "（自带当前有效签名的 WinUSB 驱动）。官方入口：%s" %
            (os.path.basename(exe or "dpinst_amd64.exe"),
             OFFICIAL["stlink_driver"]))
    else:
        hint = "请手动以管理员身份运行：%s；官方驱动入口：%s" % (
            exe or os.path.join(keil_root, STLINK_DRIVER_SUBDIR),
            OFFICIAL["stlink_driver"])
    return StepResult(
        name, False,
        "ST-Link USB 驱动安装未成功（驱动库中未找到 stlink 驱动包）",
        joined + "\n" + hint)


# ---------------------------------------------------------------------------
# µVision License Management（Add LIC）需要管理员权限
#
# Keil 官方知识库 3336 / Licensing User's Guide 明确：自 Windows Vista 引入
# UAC 后，µVision 必须「以管理员身份运行」才能写入许可证；否则 File →
# License Management → Add LIC 会弹 "You are not logged in as an
# administrator"。这与安装时填的 Customer Information 无关。
# 通过 Windows 官方的兼容性层注册表项把 UV4.exe 标记为 RUNASADMIN，
# 这样对方双击图标就是管理员，无需每次右键。不做任何授权绕过。
# ---------------------------------------------------------------------------
APPCOMPAT_LAYERS_KEY = (r"Software\Microsoft\Windows NT\CurrentVersion"
                        r"\AppCompatFlags\Layers")
RUNASADMIN_VALUE = "RUNASADMIN"


def uvision_exe_path(keil_root: str) -> str:
    """纯函数：µVision 主程序路径。"""
    return os.path.join(keil_root, "UV4", "UV4.exe")


def set_uvision_run_as_admin(keil_root: str, hives=None) -> dict:
    """把 UV4.exe 登记为以管理员身份运行，并逐项读回校验。

    返回 {"HKCU": (成功?, 读回值或错误), "HKLM": (...)}。
    HKCU 对当前用户生效；HKLM 对所有用户生效但可能因权限不足失败，
    任一成功即可达到目的。
    """
    exe = uvision_exe_path(keil_root)
    if not os.path.isfile(exe):
        return {"error": "未找到 uVision 主程序：%s" % exe}
    if winreg is None:                       # pragma: no cover - 非 Windows
        return {"error": "当前环境不支持 Windows 注册表"}
    targets = hives or ((winreg.HKEY_CURRENT_USER, "HKCU"),
                        (winreg.HKEY_LOCAL_MACHINE, "HKLM"))
    out: dict = {}
    for hive, label in targets:
        try:
            with winreg.CreateKeyEx(hive, APPCOMPAT_LAYERS_KEY, 0,
                                    winreg.KEY_WRITE | winreg.KEY_READ) as key:
                winreg.SetValueEx(key, exe, 0, winreg.REG_SZ, RUNASADMIN_VALUE)
            with winreg.OpenKey(hive, APPCOMPAT_LAYERS_KEY, 0,
                                winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, exe)
            out[label] = (value == RUNASADMIN_VALUE, str(value))
        except OSError as exc:
            out[label] = (False, "%s: %s" % (type(exc).__name__, exc))
    return out


def configure_uvision_admin(keil_root: str, enabled: bool = True) -> StepResult:
    """配置 µVision 以管理员身份运行（解决 Add LIC 的权限弹窗）。"""
    name = "uVision 管理员运行设置"
    if not enabled:
        return StepResult(name, True, "已按配置跳过（Add LIC 时需自行右键以管理员身份运行 uVision）", "")
    result = set_uvision_run_as_admin(keil_root)
    if "error" in result:
        return StepResult(name, False, result["error"], "")
    detail = "；".join("%s=%s(%s)" % (k, "已设置" if v[0] else "未设置", v[1])
                      for k, v in result.items())
    ok = any(v[0] for v in result.values())       # 读回校验，不靠写入动作猜成功
    return StepResult(
        name, ok,
        ("已把 uVision 设为以管理员身份运行，License Management 的 Add LIC 不再报权限错误"
         if ok else "未能写入 uVision 管理员运行设置"),
        detail + "；官方说明：https://www.keil.com/support/docs/3336.htm")


def find_startup_file(pack_root: str) -> str:
    """在已装 STM32F1xx_DFP 中定位中容量器件的启动文件。"""
    base = os.path.join(pack_root, "Keil", "STM32F1xx_DFP")
    if not os.path.isdir(base):
        return ""
    for version in sorted(os.listdir(base), reverse=True):
        candidate = os.path.join(base, version, "Device", "Source", "ARM",
                                 "startup_stm32f10x_md.s")
        if os.path.isfile(candidate):
            return candidate
    return ""


def find_cpackget(keil_root: str, tools: dict | None = None) -> str:
    tools = tools if tools is not None else read_tools_ini(keil_root)
    p = tools.get("UV2", {}).get("CPACKGETPATH", "")
    if p:
        exe = os.path.join(p, "cpackget.exe")
        if os.path.isfile(exe):
            return exe
    for rel in (("Arm", "cmsis-toolbox", "bin", "cpackget.exe"),
                ("ARM", "cmsis-toolbox", "bin", "cpackget.exe")):
        exe = os.path.join(keil_root, *rel)
        if os.path.isfile(exe):
            return exe
    return ""


def resolve_pack_versions(timeout: int = 20) -> dict[str, str]:
    """返回经过实测验证的锁定版本。

    官方 index.pidx 里 CMSIS 已到 6.4.0，但 CMSIS 6.x 与 MDK 5.39 /
    Arm Compiler 5 的组合未在本机验证；本机实测可编译通过的组合是
    STM32F1xx_DFP 2.4.1 + CMSIS 5.9.0，因此不自动采用最新版。
    parse_pack_index() 保留为索引解析能力，供未来升级版本时使用。
    """
    return dict(FALLBACK_PACK_VERSIONS)


def download_official_pack(name: str, version: str, dest_dir: str,
                           timeout: int = 600) -> tuple[str, str]:
    """从 Keil 官方直链下载器件包，返回 (文件路径, 说明)。

    下载完成后用 ZIP 结构校验完整性（.pack 本质是 zip）；失败时删除残件，
    返回空路径，绝不把损坏文件交给安装器。
    """
    import urllib.request
    import zipfile

    url = official_pack_url(name, version)
    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, "%s.%s.pack" % (name, version))
    if os.path.isfile(target) and zipfile.is_zipfile(target):
        return target, "已存在完好的本地副本，跳过下载"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, \
                open(target + ".part", "wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        if not zipfile.is_zipfile(target + ".part"):
            os.remove(target + ".part")
            return "", "下载内容不是有效的 .pack（ZIP 结构校验失败）"
        if os.path.isfile(target):
            os.remove(target)
        os.replace(target + ".part", target)
        return target, "已从 Keil 官方下载 %d 字节" % os.path.getsize(target)
    except Exception as exc:
        try:
            if os.path.isfile(target + ".part"):
                os.remove(target + ".part")
        except OSError:
            pass
        return "", "官方下载失败：%s" % exc


def official_mdk_url(version: str = MDK_EVAL_DEFAULT) -> str:
    """拼出 Arm/Keil 官方 CDN 的评估版 MDK 安装包直链（纯函数）。"""
    info = MDK_EVAL.get(version, MDK_EVAL[MDK_EVAL_DEFAULT])
    return OFFICIAL["mdk_eval_cdn"] + info["file"]


def mdk_chunk_size(expected: int) -> int:
    """按安装包总大小选择分片尺寸（纯函数）。

    分片要远小于「总大小 ÷ 连接数」，否则最后一批连接会闲着；
    913 MB / 128 条连接取 2 MB 一片（457 片），负载均衡且续传粒度够细。
    """
    if expected <= 8 * 1048576:
        return 262144
    return 2097152


def _range_supported(url: str, sock_timeout: int = 20) -> bool | None:
    """探测服务器是否支持 Range（206）：True 支持 / False 不支持 / None 探测失败。"""
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "Range": "bytes=0-1"})
        with urllib.request.urlopen(req, timeout=max(15, sock_timeout)) as resp:
            resp.read(2)
            return resp.status == 206
    except Exception:
        return None


def _save_mdk_bitmap(bitmap_file: str, expected: int, chunk: int,
                     done_flags: list[bool]) -> None:
    """保存分片完成位图，供下次精确续传。"""
    import json
    try:
        with open(bitmap_file, "w", encoding="utf-8") as f:
            json.dump({"size": expected, "chunk": chunk,
                       "done": [i for i, v in enumerate(done_flags) if v]}, f)
    except OSError:
        pass


def _download_mdk_single_stream(url: str, expected: int, target: str, part: str,
                                timeout: int,
                                progress: Callable[[int, int], None] | None
                                ) -> tuple[str, str]:
    """服务器不支持 Range 时的兜底：单连接顺序下载（旧实现，保留兼容）。"""
    import urllib.request
    offset = os.path.getsize(part) if os.path.isfile(part) else 0
    if offset >= expected:
        offset = 0
    headers = {"User-Agent": "Mozilla/5.0"}
    if offset:
        headers["Range"] = "bytes=%d-" % offset
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=max(10, min(int(timeout), 60))) as resp:
            mode = "ab" if offset and resp.status == 206 else "wb"
            if mode == "wb":
                offset = 0
            with open(part, mode) as out:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    out.write(chunk)
                    offset += len(chunk)
                    if progress:
                        progress(offset, expected)
        got = os.path.getsize(part)
        with open(part, "rb") as f:
            magic = f.read(2)
        if magic != b"MZ" or got != expected:
            return "", ("官方安装包校验失败：得到 %d 字节（期望 %d），PE 头 %r；"
                        "已保留 .part 供断点续传" % (got, expected, magic))
        if os.path.isfile(target):
            os.remove(target)
        os.replace(part, target)
        return target, "已从 Arm 官方 CDN 下载并校验 %d 字节" % got
    except Exception as exc:
        return "", "MDK 官方下载失败（已保留已下载部分，下次自动续传）：%s" % exc


def download_mdk_installer(dest_dir: str, version: str = MDK_EVAL_DEFAULT,
                           timeout: int = 1800,
                           progress: Callable[[int, int], None] | None = None,
                           connections: int = MDK_CONNECTIONS,
                           start_connections: int = MDK_START_CONNECTIONS
                           ) -> tuple[str, str]:
    """从 Arm/Keil 官方 CDN 下载 MDK 评估版安装包，返回 (文件路径, 说明)。

    单连接从国内访问该 CDN 常被限速到 20~30 KB/s，913 MB 要 10 小时以上，
    界面看起来就像"卡死在 0%"。这里改为多连接分片并发下载：
      · 按 Range 把文件切成固定大小的片，多线程并发取（实测提速 10~30 倍）；
      · 连接数自适应：起步 32 条，每 5 秒按实测速度加一批直到 128 条；
        若加连接后速度反而掉 25% 以上，说明链路吃不下，回退并停止加；
      · 每片单独记录进度（.part.json 位图），中断后精确续传；
      · 单片读超时自动重试，并从已写入的偏移继续，不做整片重来；
      · 全程校验总长度与 PE 头 MZ，损坏文件绝不交给静默安装器。
    """
    import json
    import threading
    import time as _time
    import urllib.request

    info = MDK_EVAL.get(version, MDK_EVAL[MDK_EVAL_DEFAULT])
    url = official_mdk_url(version)
    expected = int(info["size"])
    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, info["file"])
    part = target + ".part"
    bitmap_file = part + ".json"
    sock_timeout = max(10, min(int(timeout), 60))

    if os.path.isfile(target) and os.path.getsize(target) == expected:
        with open(target, "rb") as f:
            if f.read(2) == b"MZ":
                return target, "已存在完好的官方安装包，跳过下载"

    support = _range_supported(url, sock_timeout)
    if support is False:
        return _download_mdk_single_stream(url, expected, target, part, timeout, progress)

    chunk = mdk_chunk_size(expected)
    n_chunks = (expected + chunk - 1) // chunk

    def chunk_len(i: int) -> int:
        return min(chunk, expected - i * chunk)

    # 续传：先读位图；没有位图但 .part 存在时，按"从 0 开始的连续前缀"折算已完成片。
    done = [False] * n_chunks
    existing = os.path.getsize(part) if os.path.isfile(part) else 0
    if existing > expected:
        existing = 0
    if existing == expected:
        try:
            with open(bitmap_file, "r", encoding="utf-8") as f:
                meta = json.load(f)
            if int(meta.get("size", -1)) == expected and int(meta.get("chunk", -1)) == chunk:
                for i in meta.get("done") or []:
                    idx = int(i)
                    if 0 <= idx < n_chunks:
                        done[idx] = True
        except (OSError, ValueError, TypeError):
            pass
    elif 0 < existing < expected:
        for i in range(min(n_chunks, existing // chunk)):
            done[i] = True

    try:
        if existing != expected:
            # 预分配，多线程各自 seek 写入；已存在的前缀必须原样保留（续传），
            # 所以有旧数据时用 r+b 扩展，绝不能用 wb 截断。
            with open(part, "r+b" if existing else "wb") as f:
                f.truncate(expected)
    except OSError as exc:
        return "", "无法在 %s 创建下载文件（磁盘空间或权限不足）：%s" % (dest_dir, exc)

    lock = threading.Lock()
    state = [chunk_len(i) if done[i] else 0 for i in range(n_chunks)]
    todo = [i for i in range(n_chunks) if not done[i]]
    cursor = [0]
    stop = threading.Event()
    fatal: list[str] = []

    def fetch(i: int) -> None:
        attempts = 0
        while attempts < 6 and not stop.is_set():
            start = i * chunk + state[i]
            end = i * chunk + chunk_len(i) - 1
            if start > end:
                return
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0",
                                  "Range": "bytes=%d-%d" % (start, end)})
                with urllib.request.urlopen(req, timeout=sock_timeout) as resp:
                    if resp.status != 206:
                        raise IOError("服务器未按 Range 返回（HTTP %d）" % resp.status)
                    with open(part, "r+b") as out:
                        out.seek(start)
                        while state[i] < chunk_len(i):
                            buf = resp.read(131072)
                            if not buf:
                                raise IOError("连接提前结束")
                            size = chunk_len(i) - state[i]
                            out.write(buf[:size])
                            with lock:
                                state[i] += min(len(buf), size)
                if state[i] >= chunk_len(i):
                    return
            except Exception:
                attempts += 1
                if attempts >= 6:
                    with lock:
                        fatal.append("第 %d 片连续 6 次失败" % (i + 1))
                    return
                _time.sleep(min(2 * attempts, 8))

    gate = threading.Condition()
    cap = max(1, min(int(connections), len(todo) or 1))
    allowed = [max(1, min(int(start_connections), cap))]

    def worker(idx: int) -> None:
        # 起步只放行前 allowed 条连接，其余等放行信号（见下方爬升逻辑）
        with gate:
            while idx >= allowed[0] and not stop.is_set():
                gate.wait(0.5)
        while not stop.is_set():
            with lock:
                if cursor[0] >= len(todo):
                    return
                i = todo[cursor[0]]
                cursor[0] += 1
            fetch(i)

    n_workers = cap
    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(n_workers)]
    if progress:
        progress(sum(state), expected)
    for t in threads:
        t.start()

    last_bytes, last_t = sum(state), _time.time()
    last_ramp_t = last_t
    last_bytes_before = last_bytes
    last_speed = 0.0
    frozen = False
    while any(t.is_alive() for t in threads):
        _time.sleep(0.35)
        with lock:
            cur = sum(state)
        if progress:
            progress(cur, expected)
        if cur > last_bytes:
            last_bytes, last_t = cur, _time.time()
        elif len(fatal) >= max(4, allowed[0] // 2) and cur == 0:
            stop.set()
            fatal.append("所有连接都失败了，请检查网络或代理设置后重试")
            break
        elif _time.time() - last_t > 180:
            stop.set()
            with lock:
                fatal.append("连续 180 秒没有收到任何数据")
            break

        # 所有分片都已被认领时立刻放行全部连接：剩下的只是等在飞的那几片收尾，
        # 否则被限流挡住的线程要白等一个爬升周期才退出。
        if cursor[0] >= len(todo) and allowed[0] < cap:
            with gate:
                allowed[0] = cap
                gate.notify_all()

        # 自适应爬升：每 5 秒量一次实际速度，快就再加一批连接；
        # 如果加了连接反而慢了 25% 以上，说明这条链路吃不下并发，回退并停止加。
        now = _time.time()
        if not frozen and allowed[0] < cap and not fatal \
                and now - last_ramp_t >= MDK_RAMP_SECONDS:
            speed = (cur - last_bytes_before) / max(0.1, now - last_ramp_t) \
                if last_ramp_t else 0.0
            if last_speed > 0 and speed < last_speed * 0.75:
                floor = min(int(start_connections), cap)
                with gate:
                    allowed[0] = max(floor, allowed[0] - MDK_RAMP_STEP)
                    gate.notify_all()
                frozen = True
            else:
                with gate:
                    allowed[0] = min(cap, allowed[0] + MDK_RAMP_STEP)
                    gate.notify_all()
            last_speed = speed
            last_ramp_t = now
            last_bytes_before = cur
    for t in threads:
        t.join(timeout=3)

    done_flags = [state[i] >= chunk_len(i) for i in range(n_chunks)]
    if stop.is_set() or fatal or not all(done_flags):
        _save_mdk_bitmap(bitmap_file, expected, chunk, done_flags)
        with lock:
            got_mb = sum(state) // 1048576
        return "", ("MDK 官方下载中断（已下载 %d / %d MB，支持断点续传，重新点一次即可继续）：%s"
                    % (got_mb, expected // 1048576,
                       "；".join(fatal) or "部分分片未完成"))

    got = os.path.getsize(part)
    with open(part, "rb") as f:
        magic = f.read(2)
    if magic != b"MZ" or got != expected:
        _save_mdk_bitmap(bitmap_file, expected, chunk, done_flags)
        return "", ("官方安装包校验失败：得到 %d 字节（期望 %d），PE 头 %r；"
                    "已保留 .part 供断点续传" % (got, expected, magic))
    if os.path.isfile(target):
        os.remove(target)
    os.replace(part, target)
    for leftover in (bitmap_file,):
        try:
            os.remove(leftover)
        except OSError:
            pass
    if progress:
        progress(expected, expected)
    return target, "已从 Arm 官方 CDN 多连接分段下载并校验 %d 字节（%d 个分片）" % (got, n_chunks)


PACK_ROOT_SUBDIRS = (".Local", ".Web", ".Download")


def ensure_pack_root_layout(pack_root: str) -> list[str]:
    """补齐 cpackget 要求的 Pack 根目录子目录，返回本次新建的名字。

    实测：全新安装的 MDK 5.39 里 Arm\\PACK 只有 .Download/.Web，**没有 .Local**，
    此时 `cpackget add ... -R <pack_root>` 会直接报
    `E: Directory(ies) "...\\.Local" are missing!` 并拒绝安装器件包，
    于是模板工程与编译验证全部失败。空白电脑上这是致命问题，必须在这里补齐。
    """
    created: list[str] = []
    if not pack_root:
        return created
    for sub in PACK_ROOT_SUBDIRS:
        target = os.path.join(pack_root, sub)
        if not os.path.isdir(target):
            try:
                os.makedirs(target, exist_ok=True)
                created.append(sub)
            except OSError:
                pass
    return created


def install_pack(keil_root: str, pack_root: str, pack_file: str,
                 agree_license: bool = False, timeout: int = 300) -> StepResult:
    """用官方 cpackget 离线安装 .pack；失败则明确报告，不伪造成功。"""
    if pack_root and not os.path.isdir(pack_root):
        try:
            os.makedirs(pack_root, exist_ok=True)
        except OSError as exc:
            return StepResult("安装器件包", False,
                              "无法创建 Pack 根目录 %s" % pack_root, str(exc))
    filled = ensure_pack_root_layout(pack_root)
    cpackget = find_cpackget(keil_root)
    if not cpackget:
        return StepResult("安装器件包", False,
                          "未找到 cpackget.exe，无法离线安装 %s" % os.path.basename(pack_file),
                          "可在 µVision 的 Pack Installer 中双击该 .pack 文件导入。")
    args = [cpackget, "add", pack_file, "-R", pack_root]
    if agree_license:
        args.append("-a")
    note = ("（已补齐 Pack 根目录缺失的子目录：%s）" % "、".join(filled)) if filled else ""
    try:
        cp = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ok = cp.returncode == 0
        return StepResult("安装器件包", ok,
                          (("%s 安装完成" if ok else "%s 安装未成功")
                           % os.path.basename(pack_file)) + note,
                          (cp.stdout or "")[-800:] + (cp.stderr or "")[-800:])
    except (OSError, subprocess.SubprocessError) as exc:
        return StepResult("安装器件包", False, "调用 cpackget 失败", str(exc))


MAIN_C = r"""/* STM32F103C8T6 (Blue Pill) 最小点灯模板 —— PC13 低电平点亮
 * 仅使用寄存器直接访问，不依赖标准外设库/HAL，便于验证工具链是否可用。
 * 启动文件 startup_stm32f10x_md.s 来自官方 Keil.STM32F1xx_DFP。
 */
#include <stdint.h>

#define RCC_APB2ENR (*(volatile uint32_t *)0x40021018U)
#define GPIOC_CRH   (*(volatile uint32_t *)0x40011004U)
#define GPIOC_ODR   (*(volatile uint32_t *)0x4001100CU)
#define IOPCEN      (1U << 4)
#define PC13_ODR    (1U << 13)

/* 启动文件中的 Reset_Handler 会调用 SystemInit，必须提供实现。
 * 先写原型：AC6 默认开 -Wmissing-prototypes，少了它会多出一条告警。 */
void SystemInit(void);
void SystemInit(void)
{
    /* 保持默认 HSI 8MHz 时钟，不做 PLL 配置 */
}

static void delay(volatile uint32_t count)
{
    /* volatile 保证循环不被优化掉；不使用内联汇编，兼容 Arm Compiler 5/6 */
    while (count--) { }
}

int main(void)
{
    RCC_APB2ENR |= IOPCEN;                 /* 使能 GPIOC 时钟 */
    GPIOC_CRH &= ~(0xFU << 20);            /* PC13 配置位清零 */
    GPIOC_CRH |=  (0x3U << 20);            /* 推挽输出，最大 50MHz */
    GPIOC_ODR |= PC13_ODR;                 /* 熄灭（Blue Pill 板载 LED 低电平亮） */

    for (;;) {
        GPIOC_ODR &= ~PC13_ODR;            /* 点亮 */
        delay(800000U);
        GPIOC_ODR |= PC13_ODR;             /* 熄灭 */
        delay(800000U);
    }
}
"""


def _ensure_writable(path: str) -> None:
    """目标文件若已存在且带只读属性（DFP 中的源文件常见），先解除只读。"""
    if os.path.isfile(path):
        try:
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass


def generate_template_project(dest_dir: str, pack_root: str,
                              pack_id: str = "Keil.STM32F1xx_DFP.2.4.1",
                              cc_used: str = "",
                              project_name: str = "F103C8_Blink",
                              uac6: str | None = None) -> dict:
    """生成一份可直接在 µVision 打开/编译的 STM32F103C8T6 点灯工程。

    cc_used 留空时按目标 Keil 安装里实际存在的编译器自动选择（AC5 优先，否则 AC6），
    避免在只装 AC6 的新机器上编译验证必然失败。
    """
    if not cc_used or uac6 is None:
        auto_cc, auto_uac6 = detect_arm_compiler(keil_root_from_pack_root(pack_root))
        cc_used = cc_used or auto_cc
        uac6 = auto_uac6 if uac6 is None else uac6
    os.makedirs(dest_dir, exist_ok=True)
    startup = find_startup_file(pack_root)
    if not startup:
        raise FileNotFoundError("未找到已安装的 STM32F1xx_DFP 启动文件，无法生成工程；"
                                "请先安装 Keil.STM32F1xx_DFP 器件包")

    startup_dst = os.path.join(dest_dir, "startup_stm32f10x_md.s")
    _ensure_writable(startup_dst)
    # 用 copyfile 而非 copy2：不继承 DFP 源文件的只读属性，保证可重复生成。
    shutil.copyfile(startup, startup_dst)
    os.chmod(startup_dst, stat.S_IREAD | stat.S_IWRITE)
    main_path = os.path.join(dest_dir, "main.c")
    _ensure_writable(main_path)
    with open(main_path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(MAIN_C)

    with open(os.path.join(_resource_dir(), "base.uvprojx"), "r", encoding="utf-8") as f:
        template = f.read()
    xml = render_project_xml(template, {
        "TARGET_NAME": DEVICE["name"],
        "DEVICE": DEVICE["name"],
        "PACK_ID": pack_id,
        "PACK_URL": OFFICIAL["f1_pack"],
        "OUTPUT_NAME": project_name,
        "CC_USED": cc_used,
        "UAC6": uac6,
    })
    proj = os.path.join(dest_dir, project_name + ".uvprojx")
    _ensure_writable(proj)
    with open(proj, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(xml)
    return {
        "project_dir": dest_dir,
        "project_file": proj,
        "startup_source": startup,
        "files": ["main.c", "startup_stm32f10x_md.s", project_name + ".uvprojx"],
    }


def build_project(uv4: str, project_file: str, timeout: int = 180) -> dict:
    """调用本机 UV4.exe -b 真实编译工程，并确定性判定结果。"""
    project_dir = os.path.dirname(project_file)
    log_path = os.path.join(project_dir, "build.log")
    if os.path.isfile(log_path):
        os.remove(log_path)
    args = [uv4, "-b", project_file, "-o", log_path]
    exit_code = -1
    detail = ""
    try:
        cp = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        exit_code = cp.returncode
        detail = (cp.stdout or "") + (cp.stderr or "")
    except (OSError, subprocess.SubprocessError) as exc:
        detail = "UV4 调用异常: %s" % exc
    log_text = ""
    if os.path.isfile(log_path):
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            log_text = f.read()
    # 输出目录在工程中配置为 .\Objects\，产物可能不在工程根目录；
    # 递归检查 .axf/.hex 才能避免「实际编译成功却报未找到产物」的假阴性。
    artifacts = False
    for cur, _dirs, files in os.walk(project_dir):
        if any(n.lower().endswith((".axf", ".hex")) for n in files):
            artifacts = True
            break
    result = evaluate_build_log(log_text, exit_code, artifacts)
    result["command"] = " ".join(args)
    result["log_path"] = log_path
    result["log_tail"] = (log_text or detail)[-1500:]
    return result


def detect_mdk_installer(search_dirs: Sequence[str]) -> str:
    """在用户指定目录里寻找官方 MDK 安装包（本工具不分发 Keil 安装包）。"""
    pattern = re.compile(r"^MDK\d{3}[A-Za-z]?\.exe$", re.IGNORECASE)
    for d in search_dirs:
        if not d or not os.path.isdir(d):
            continue
        try:
            for name in sorted(os.listdir(d), reverse=True):
                if pattern.match(name):
                    return os.path.join(d, name)
        except OSError:
            continue
    return ""


def run_official_installer(installer: str, path: str, first: str, last: str,
                           email: str, org: str, timeout: int = 900) -> StepResult:
    """执行官方无人值守安装命令（需管理员权限）。只使用官方公开参数。"""
    args = build_unattended_args(installer, path, first, last, email, org)
    try:
        cp = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ok = cp.returncode == 0 and os.path.isfile(os.path.join(path, "UV4", "UV4.exe"))
        return StepResult("安装 MDK Core", ok,
                          "官方无人值守安装完成" if ok else "官方无人值守安装未成功",
                          "命令: %s\n%s" % (" ".join(args), (cp.stdout or "") + (cp.stderr or "")))
    except (OSError, subprocess.SubprocessError) as exc:
        return StepResult("安装 MDK Core", False, "安装器执行失败", str(exc))


def probe_environment() -> dict:
    """只读环境体检，返回结构化结果。"""
    installs = discover_installations()
    mdk = [i for i in installs if i.kind == "MDK-ARM"]
    primary = (mdk or installs or [None])[0]
    tools = read_tools_ini(primary.root) if primary else {}
    pack_root = resolve_pack_root(primary.root, tools) if primary else ""
    packs = list_installed_packs(pack_root) if pack_root else {}
    offline = find_offline_packs(primary.root, pack_root) if primary else []
    local = os.environ.get("LOCALAPPDATA", "")
    rec = recommend_install_path(primary.version if primary else "", local,
                                 [i.root for i in mdk])
    checks = validate_install_path_text(rec.path) + check_path_runtime(
        rec.path, [i.root for i in mdk])
    return {
        "installations": installs,
        "primary": primary,
        "tools": tools,
        "pack_root": pack_root,
        "installed_packs": packs,
        "offline_packs": offline,
        "cpackget": find_cpackget(primary.root, tools) if primary else "",
        "startup_file": find_startup_file(pack_root) if pack_root else "",
        "drivers": detect_drivers(),
        "recommendation": rec,
        "path_checks": checks,
        "machine": os.environ.get("COMPUTERNAME", ""),
    }


def write_report(report: ConfigReport, path: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report.to_dict(), f, ensure_ascii=False, indent=2)
    return path


def run_configuration(plan: dict, log: Callable[[str], None] = print) -> ConfigReport:
    """执行一键配置。plan 键：
      chosen_path, project_dir, pack_dir(可选), installer_dir(可选),
      agree_pack_license, do_install_mdk, do_install_packs, do_generate_project,
      do_build_project, driver_installer(可选)
    """
    report = ConfigReport(generated_at=datetime.now().isoformat(timespec="seconds"))
    env = probe_environment()
    report.machine = env["machine"]
    report.recommended_path = env["recommendation"].path
    report.chosen_path = plan.get("chosen_path") or env["recommendation"].path
    report.path_checks = [asdict(c) for c in
                          validate_install_path_text(report.chosen_path)
                          + check_path_runtime(report.chosen_path,
                                               [i.root for i in env["installations"]])]
    report.installations = [asdict(i) for i in env["installations"]]
    report.pack_root = env["pack_root"]
    report.installed_packs = env["installed_packs"]
    report.offline_packs = env["offline_packs"]
    report.drivers = env["drivers"]

    def step(s: StepResult) -> None:
        report.steps.append(asdict(s))
        log(("[OK] " if s.ok else "[!!] ") + s.name + " - " + s.message)
        if s.detail and not s.ok:
            log("      " + s.detail.strip()[:400])

    log("环境体检完成：发现 %d 处 Keil 安装，Pack 根目录 %s" %
        (len(env["installations"]), env["pack_root"] or "未定位"))

    if has_blocking_error([Check(**c) for c in report.path_checks]):
        step(StepResult("安装路径校验", False, "所选安装路径不符合规则，已停止写操作"))
        return report
    step(StepResult("安装路径校验", True, "路径 %s 校验通过" % report.chosen_path))

    primary = env["primary"]
    mdk_just_installed = False
    dl_root = plan.get("pack_download_dir") or os.path.join(
        tempfile.gettempdir(), "keil_oneclick_packs")
    if not primary and plan.get("do_install_mdk"):
        search_dirs = [plan.get("installer_dir", ""), dl_root,
                       os.path.dirname(sys.executable)]
        installer = detect_mdk_installer(search_dirs)
        if not installer and plan.get("auto_download_mdk", False):
            version = plan.get("mdk_version", MDK_EVAL_DEFAULT)
            info = MDK_EVAL.get(version, MDK_EVAL[MDK_EVAL_DEFAULT])
            log("本地没有 MDK 安装包，正在从 Arm 官方 CDN 下载 %s"
                "（约 %.0f MB，自适应 %d~%d 条连接分段并发，支持断点续传）…"
                % (info["file"], info["size"] / 1048576,
                   MDK_START_CONNECTIONS, MDK_CONNECTIONS))
            last_pct = [-1]
            ui_progress = plan.get("progress")

            def _progress(cur, total):
                if callable(ui_progress):
                    try:
                        ui_progress(cur, total)
                    except Exception:
                        pass
                pct = int(cur * 100.0 / total / 10) * 10
                if pct != last_pct[0]:
                    last_pct[0] = pct
                    log("MDK 下载进度：%d%%（%d / %d MB）" %
                        (pct, cur // 1048576, total // 1048576))

            installer, note = download_mdk_installer(dl_root, version,
                                                     progress=_progress)
            log(note)
        if installer:
            log("使用官方安装包：%s" % installer)
            customer = normalize_customer_info(plan)
            result = run_official_installer(installer, report.chosen_path,
                                            customer["first"], customer["last"],
                                            customer["email"], customer["org"])
            step(result)
            mdk_just_installed = result.ok
            primary = None
            for i in discover_installations():
                if os.path.normcase(i.root) == os.path.normcase(report.chosen_path):
                    primary = i
                    break
        else:
            step(StepResult("安装 MDK Core", False,
                            "未找到官方 MDK 安装包，自动下载也未成功或未开启",
                            "官方 CDN 直链：%s；官方产品页：%s；"
                            "也可把已有的 MDK5xx.exe 放到 %s 后重试。" %
                            (official_mdk_url(plan.get("mdk_version", MDK_EVAL_DEFAULT)),
                             OFFICIAL["mdk_download"], dl_root)))
    elif primary:
        step(StepResult("安装 MDK Core", True,
                        "本机已安装 Keil %s（%s），无需重装" % (primary.version, primary.root)))

    # 空白机器刚装完 MDK 时，安装前的 probe_environment 里 pack_root / cpackget
    # 都是空值，若不重新探测，器件包与模板工程步骤会被整体跳过。
    if mdk_just_installed:
        env = probe_environment()
        report.installations = [asdict(i) for i in env["installations"]]
        report.pack_root = env["pack_root"]
        report.offline_packs = env["offline_packs"]
        report.drivers = env["drivers"]
        log("MDK Core 安装后重新探测：Pack 根目录 %s" % (env["pack_root"] or "未定位"))

    packs = env["installed_packs"]
    missing = [p for p in REQUIRED_PACKS if not packs.get(p)]
    # 全新安装后 TOOLS.INI 可能还没写入 RTEPATH，按 Keil 默认布局回退，
    # 避免器件包步骤因 pack_root 为空而被跳过。
    pack_root = env["pack_root"] or os.path.join(report.chosen_path, "Arm", "PACK")
    keil_root = primary.root if primary else report.chosen_path

    if plan.get("do_install_packs") and missing:
        extra = [plan["pack_dir"]] if plan.get("pack_dir") else []
        offline = find_offline_packs(keil_root, pack_root, extra)
        dl_dir = plan.get("pack_download_dir") or os.path.join(
            tempfile.gettempdir(), "keil_oneclick_packs")
        # 库层缺省不联网：只有界面里用户明确勾选「自动下载」并点开始配置，
        # plan 才会带上 auto_download_packs=True，避免任何未授权的网络写操作。
        auto_download = bool(plan.get("auto_download_packs", False))
        versions = resolve_pack_versions(timeout=8) if auto_download \
            else dict(FALLBACK_PACK_VERSIONS)
        for p in missing:
            candidate = next((f for f in offline
                              if (extract_pack_name_version(f) or ("", ""))[0] == p), "")
            if not candidate and auto_download:
                log("正在从 Keil 官网下载器件包 %s %s（联网下载，文件较大时请耐心等待）…"
                    % (p, versions[p]))
                path, note = download_official_pack(p, versions[p], dl_dir)
                log("器件包 %s：%s" % (p, note))
                candidate = path
            if not candidate:
                tail = "，官方自动下载未成功" if auto_download else "（自动下载未开启）"
                step(StepResult("安装器件包", False,
                                "%s 未安装，本机也没有离线 .pack%s" % (p, tail),
                                "官方 Pack 入口：%s；官方直链：%s" %
                                (OFFICIAL["pack_index"], official_pack_url(p, versions[p]))))
                continue
            step(install_pack(keil_root, pack_root, candidate,
                              bool(plan.get("agree_pack_license"))))
    elif not missing:
        step(StepResult("安装器件包", True,
                        "必需的器件包已安装：%s" %
                        ", ".join("%s %s" % (k, "/".join(v)) for k, v in packs.items()
                                  if k in REQUIRED_PACKS)))
    report.installed_packs = list_installed_packs(pack_root) if pack_root else {}

    if plan.get("driver_installer") and os.path.isfile(plan["driver_installer"]):
        try:
            cp = subprocess.run([plan["driver_installer"], "/S"],
                                capture_output=True, text=True, timeout=300,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            step(StepResult("调试器驱动", cp.returncode == 0,
                            "驱动安装程序已执行", (cp.stdout or "") + (cp.stderr or "")))
        except (OSError, subprocess.SubprocessError) as exc:
            step(StepResult("调试器驱动", False, "驱动安装程序执行失败", str(exc)))
    else:
        # 默认用「已装 Keil 自带的官方 ST-Link USB 驱动」把驱动真正装进系统。
        # 之前只输出一句提示，导致用户装完 MDK 后插上 ST-Link 仍无法烧录。
        keil_root = report.chosen_path or env["recommendation"].path
        step(install_stlink_usb_driver(
            keil_root, log=log,
            enabled=bool(plan.get("do_install_stlink_driver", True))))
        step(StepResult(
            "调试器检测", True,
            "ST-Link / 串口驱动状态（只读）",
            "ST-Link 驱动库：%s；已装驱动记录：%s；当前已连接设备：%s；官方驱动入口：%s" %
            ("已入库" if env["drivers"].get("stlink_in_store") else "未入库",
             "、".join(env["drivers"]["keil_usb_driver"] +
                       env["drivers"]["stlink_driver"] +
                       env["drivers"]["ch34x_driver"]) or "无",
             ", ".join(env["drivers"]["connected_devices"]) or "无（未插入调试器）",
             OFFICIAL["stlink_driver"])))

    if plan.get("do_generate_project"):
        dest = plan.get("project_dir") or os.path.join(report.chosen_path, "STM32F103C8_Template")
        try:
            versions = report.installed_packs.get("Keil.STM32F1xx_DFP", [])
            pack_id = "Keil.STM32F1xx_DFP." + versions[0] if versions else "Keil.STM32F1xx_DFP.2.4.1"
            info = generate_template_project(dest, pack_root, pack_id)
            report.project_dir = info["project_dir"]
            step(StepResult("生成模板工程", True,
                            "已生成 %s" % info["project_file"],
                            "文件：" + ", ".join(info["files"])))
            if plan.get("do_build_project") and primary:
                step(StepResult("编译验证", True, "开始调用本机 UV4 编译…"))
                result = build_project(primary.uv4, info["project_file"])
                report.build = result
                step(StepResult("编译验证", result["ok"], result["conclusion"],
                                result.get("log_tail", "")[-500:]))
        except (OSError, ValueError, FileNotFoundError) as exc:
            step(StepResult("生成模板工程", False, "生成失败", str(exc)))

    if plan.get("do_configure_uvision_admin", True):
        step(configure_uvision_admin(
            report.chosen_path or env["recommendation"].path))

    step(StepResult("授权引导", True,
                    "已提供官方免费 MDK-Community 激活流程，不执行任何破解操作",
                    OFFICIAL["community_activation"]))
    return report
