# -*- coding: utf-8 -*-
"""打包入口。正常启动 GUI；传入 --selftest <输出json> 时执行无界面自检，
用于验证冻结后的 exe 是否真的能读到内置资产、探测环境并调用本机 UV4 编译。"""
from __future__ import annotations

import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def selftest(out_path: str) -> int:
    import keil_core as core

    result = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "python": sys.version,
        "asset_dir": core._resource_dir(),
        "asset_exists": os.path.isfile(os.path.join(core._resource_dir(), "base.uvprojx")),
    }
    env = core.probe_environment()
    result["recommended_path"] = env["recommendation"].path
    result["installations"] = [i.root for i in env["installations"]]
    result["pack_root"] = env["pack_root"]
    result["installed_packs"] = env["installed_packs"]
    result["offline_packs"] = env["offline_packs"]
    result["path_errors"] = [c.message for c in env["path_checks"]
                             if not c.passed and c.severity == "error"]

    dest = os.path.join(os.path.dirname(os.path.abspath(out_path)), "selftest_project")
    versions = env["installed_packs"].get("Keil.STM32F1xx_DFP", [])
    pack_id = "Keil.STM32F1xx_DFP." + versions[0] if versions else "Keil.STM32F1xx_DFP.2.4.1"
    info = core.generate_template_project(dest, env["pack_root"], pack_id)
    result["project_file"] = info["project_file"]
    if env["primary"]:
        build = core.build_project(env["primary"].uv4, info["project_file"])
        result["build"] = {k: v for k, v in build.items() if k != "log_tail"}
        result["build_log_tail"] = build.get("log_tail", "")[-800:]
    else:
        result["build"] = {"ok": False, "conclusion": "本机未检测到 Keil，跳过编译验证"}

    # 冻结后的 GUI 也要真跑一次：构造窗口、等待检测线程回填、再销毁。
    try:
        import keil_gui
        keil_gui.messagebox.showinfo = lambda *a, **kw: None
        app = keil_gui.App()
        state = {}

        def finish():
            state["path"] = app.var_path.get()
            state["checks"] = app.path_result.get("1.0", "end").strip()
            state["tree_rows"] = len(app.tree.get_children())
            app.destroy()

        app.after(2400, finish)
        app.mainloop()
        result["gui"] = state
    except Exception:
        result["gui_error"] = traceback.format_exc()

    gui_ok = ("gui" in result and "gui_error" not in result
              and result["gui"].get("path") and result["gui"].get("tree_rows", 0) > 0)
    result["selftest_ok"] = bool(result["asset_exists"] and result["build"]["ok"] and gui_ok)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return 0 if result["selftest_ok"] else 1


def run_plan(plan_path: str) -> int:
    """无头执行一键配置：--run <plan.json>。供自动化/虚拟机测试使用。

    plan 字段与 GUI 传给 keil_core.run_configuration 的完全一致；
    执行结束把 ConfigReport 写到 plan 同目录的 report_*.json，
    退出码：0 = 全部步骤成功；1 = 存在失败步骤；2 = 入参/异常错误。
    """
    import keil_core as core

    with open(plan_path, "r", encoding="utf-8") as f:
        plan = json.load(f)

    def log(msg: str) -> None:
        try:
            print(msg, flush=True)
        except UnicodeEncodeError:
            # 中文 Windows 的控制台/重定向文件常用 GBK，µ (U+00B5) 等字符
            # 无法编码；降级为可打印文本，绝不让日志把 --run 整条流程带崩。
            enc = getattr(sys.stdout, "encoding", None) or "gbk"
            print(msg.encode(enc, errors="replace").decode(enc, errors="replace"),
                  flush=True)

    report = core.run_configuration(plan, log=log)
    out_dir = os.path.dirname(os.path.abspath(plan_path))
    stamp = __import__("datetime").datetime.now().strftime("%Y%m%d_%H%M%S")
    out = os.path.join(out_dir, "report_%s.json" % stamp)
    core.write_report(report, out)
    steps = []
    for s in report.steps:                      # ConfigReport.steps 是 dict 列表
        if isinstance(s, dict):
            steps.append({"name": s.get("name"), "ok": bool(s.get("ok")),
                          "message": s.get("message") or s.get("detail", "")})
        else:
            steps.append({"name": s.name, "ok": s.ok, "message": s.message})
    print(json.dumps({"report": out,
                      "all_ok": all(s["ok"] for s in steps),
                      "steps": steps}, ensure_ascii=False, indent=2), flush=True)
    return 0 if all(s["ok"] for s in steps) else 1


def main() -> int:
    if "--selftest" in sys.argv:
        idx = sys.argv.index("--selftest")
        out = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else "selftest_result.json"
        try:
            return selftest(os.path.abspath(out))
        except Exception:
            with open(out, "w", encoding="utf-8") as f:
                json.dump({"error": traceback.format_exc()}, f, ensure_ascii=False, indent=2)
            return 2
    if "--run" in sys.argv:
        idx = sys.argv.index("--run")
        plan = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else "plan.json"
        try:
            return run_plan(os.path.abspath(plan))
        except Exception:
            print(traceback.format_exc(), flush=True)
            return 2
    from keil_gui import main as gui_main
    gui_main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
