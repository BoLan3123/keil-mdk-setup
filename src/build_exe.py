# -*- coding: utf-8 -*-
"""把配置器打包为单文件 Windows exe。"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
ASSETS = os.path.join(ROOT, "assets")
DIST = os.path.join(ROOT, "dist")
WORK = os.path.join(ROOT, "build")
ENTRY = os.path.join(SRC, "main_app.py")
NAME = "KeilEnvConfigurator"

# WorkBuddy 内置的 Python 3.13 精简版不带 tkinter；必须挑一个 Tcl/Tk 可用
# 的解释器打包，否则 PyInstaller 会静默排除 tkinter，exe 界面无法启动。
# 这里只按「通用安装位置」推导候选，不写死任何具体用户目录，便于他人构建。


def candidate_pythons() -> list[str]:
    """返回本机可能带 tkinter 的 Python 解释器，按优先级去重。"""
    found = [sys.executable]
    local = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python")
    if os.path.isdir(local):
        for name in sorted(os.listdir(local), reverse=True):
            found.append(os.path.join(local, name, "python.exe"))
    for root in (os.path.expandvars(r"%SystemDrive%\Python312"),
                 os.path.expandvars(r"%SystemDrive%\Python311"),
                 r"C:\Python312", r"C:\Python311"):
        found.append(os.path.join(root, "python.exe"))
    return list(dict.fromkeys(p for p in found if p and os.path.isfile(p)))


def pick_python() -> str:
    for exe in candidate_pythons():
        if not exe or not os.path.isfile(exe):
            continue
        cp = subprocess.run([exe, "-c", "import tkinter,sys;print('TK_OK')"],
                            capture_output=True, text=True)
        if cp.returncode == 0 and "TK_OK" in cp.stdout:
            return exe
    raise RuntimeError("没有找到带 tkinter 的 Python 解释器，无法打包 GUI 程序")


def build() -> int:
    py = pick_python()
    print("BUILD PYTHON:", py)
    cmd = [
        py, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--noconsole", "--uac-admin",
        "--name", NAME,
        "--distpath", DIST,
        "--workpath", WORK,
        "--specpath", WORK,
        "--paths", SRC,
        "--add-data", ASSETS + os.pathsep + "assets",
        "--hidden-import", "keil_core",
        "--hidden-import", "keil_gui",
        ENTRY,
    ]
    print("BUILD CMD:", " ".join('"%s"' % c if " " in c else c for c in cmd))
    cp = subprocess.run(cmd, cwd=ROOT)
    exe = os.path.join(DIST, NAME + ".exe")
    if cp.returncode == 0 and os.path.isfile(exe):
        print("EXE:", exe, "bytes:", os.path.getsize(exe))
    return cp.returncode


if __name__ == "__main__":
    sys.exit(build())
