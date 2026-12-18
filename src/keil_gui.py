# -*- coding: utf-8 -*-
"""Keil5 + STM32F103C8T6 一键环境配置器 —— 图形界面。

启动即提示应安装到什么路径，并实时校验；环境体检、器件包部署、
模板工程生成与真实编译验证均在后台线程执行，界面不冻结。
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import keil_core as core  # noqa: E402

APP_NAME = "Keil5 + STM32F103C8T6 一键环境配置器"
CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".keil_oneclick_config.json")


def fmt_eta(seconds: float) -> str:
    """把剩余秒数写成人话（纯函数）。"""
    seconds = int(max(0, seconds))
    if seconds < 60:
        return "%d 秒" % max(1, seconds)
    if seconds < 3600:
        return "%d 分钟" % (seconds // 60 + 1)
    if seconds < 86400:
        return "%.1f 小时" % (seconds / 3600.0)
    return "%.1f 天" % (seconds / 86400.0)


def fmt_rate(bytes_per_sec: float) -> str:
    """把字节/秒写成人话（纯函数）。"""
    if bytes_per_sec >= 1048576:
        return "%.1f MB/s" % (bytes_per_sec / 1048576.0)
    return "%d KB/s" % int(bytes_per_sec / 1024.0)


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_settings() -> dict:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"show_startup_tip": True, "last_path": ""}


def save_settings(data: dict) -> None:
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def default_pack_dir() -> str:
    """自动识别随 exe 一起分发的官方离线器件包目录（无需用户手动选择）。"""
    for candidate in (os.path.join(app_dir(), "downloads"),
                      os.path.join(app_dir(), "dist", "downloads")):
        try:
            if os.path.isdir(candidate) and any(
                    name.lower().endswith(".pack") for name in os.listdir(candidate)):
                return candidate
        except OSError:
            continue
    return ""


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1000x760")
        self.minsize(900, 660)
        self.configure(bg="#F5F7FA")
        self.settings = load_settings()
        self.msgq: queue.Queue = queue.Queue()
        self.env: dict = {}
        self.env_ready = threading.Event()
        self.report_path = ""
        self.busy = False
        # 所有可滚动区域的 Canvas，供全局滚轮事件按鼠标坐标分发。
        self._scroll_canvases: list = []
        self.main_canvas = None
        self.action_bar = None
        self.btn_download = None

        self.var_path = tk.StringVar(value="")
        self.var_reason = tk.StringVar(value="正在检测本机环境…")
        self.var_installer_dir = tk.StringVar(value="")
        self.var_pack_dir = tk.StringVar(value=default_pack_dir())
        self.var_driver = tk.StringVar(value="")
        _customer = core.default_customer_info()
        self.var_first = tk.StringVar(value=_customer["first"])
        self.var_last = tk.StringVar(value=_customer["last"])
        self.var_email = tk.StringVar(value=_customer["email"])
        self.var_org = tk.StringVar(value=_customer["org"])
        self.var_do_mdk = tk.BooleanVar(value=False)
        self.var_auto_mdk = tk.BooleanVar(value=True)
        self.var_do_packs = tk.BooleanVar(value=True)
        self.var_agree = tk.BooleanVar(value=True)
        self.var_auto_download = tk.BooleanVar(value=True)
        self.var_do_project = tk.BooleanVar(value=True)
        self.var_do_build = tk.BooleanVar(value=True)
        self.var_tip = tk.BooleanVar(value=bool(self.settings.get("show_startup_tip", True)))

        self._build_style()
        self._build_ui()
        self.after(100, self._pump)
        self._start_detection()

    # ------------------------------------------------------------------
    def _build_style(self):
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("TFrame", background="#F5F7FA")
        st.configure("Card.TFrame", background="#FFFFFF", relief="solid", borderwidth=1)
        st.configure("TLabel", background="#F5F7FA", foreground="#1F2937", font=("Microsoft YaHei UI", 10))
        st.configure("Card.TLabel", background="#FFFFFF", foreground="#1F2937", font=("Microsoft YaHei UI", 10))
        st.configure("Head.TLabel", background="#FFFFFF", foreground="#0F172A",
                     font=("Microsoft YaHei UI", 12, "bold"))
        st.configure("Title.TLabel", background="#F5F7FA", foreground="#0F172A",
                     font=("Microsoft YaHei UI", 17, "bold"))
        st.configure("Sub.TLabel", background="#F5F7FA", foreground="#475569",
                     font=("Microsoft YaHei UI", 9))
        st.configure("Ok.TLabel", background="#FFFFFF", foreground="#15803D",
                     font=("Microsoft YaHei UI", 10))
        st.configure("Bad.TLabel", background="#FFFFFF", foreground="#B91C1C",
                     font=("Microsoft YaHei UI", 10))
        st.configure("TButton", font=("Microsoft YaHei UI", 10), padding=5)
        st.configure("Accent.TButton", font=("Microsoft YaHei UI", 11, "bold"), padding=8)
        st.configure("TCheckbutton", background="#FFFFFF", foreground="#1F2937",
                     font=("Microsoft YaHei UI", 10))
        st.configure("Treeview", font=("Microsoft YaHei UI", 9), rowheight=23)
        st.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

    def _card(self, parent, title):
        outer = ttk.Frame(parent, style="Card.TFrame", padding=12)
        outer.pack(fill="x", padx=14, pady=7)
        ttk.Label(outer, text=title, style="Head.TLabel").pack(anchor="w")
        body = ttk.Frame(outer, style="Card.TFrame")
        body.pack(fill="x", pady=(8, 0))
        return body

    def _make_scrollable(self, parent):
        """给页签建立垂直可滚动容器，返回 (canvas, inner_frame)。

        inner_frame 通过 create_window 嵌入 canvas；内容高度超出视口时
        由 scrollregion + 滚动条保证全部可达，不再出现控件被裁掉的情况。
        """
        holder = ttk.Frame(parent, style="TFrame")
        holder.pack(fill="both", expand=True)
        canvas = tk.Canvas(holder, highlightthickness=0, bg="#F5F7FA")
        scrollbar = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        inner = ttk.Frame(canvas, style="TFrame")
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _sync_region(_event):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _sync_width(event):
            # 让内部框架始终与视口同宽，避免横向被压缩或出现横向滚动。
            canvas.itemconfig(window_id, width=max(event.width, 100))

        inner.bind("<Configure>", _sync_region)
        canvas.bind("<Configure>", _sync_width)
        self._scroll_canvases.append(canvas)
        return canvas, inner

    def _on_global_wheel(self, event):
        """全局滚轮分发：按鼠标位置找到所属 Canvas 并滚动它。

        绑定在顶层窗口上，Tk 的 bindtags 会把子控件的滚轮事件一并送到这里，
        因此鼠标停在卡片、复选框或按钮上时同样可以滚动。
        """
        if isinstance(event.widget, (tk.Text, tk.Listbox)):
            # 多行文本自身还有内容可滚时交给它；已到底则继续滚动整个页面。
            try:
                if event.widget.yview() != (0.0, 1.0):
                    return
            except tk.TclError:
                pass
        x, y = event.x_root, event.y_root
        for canvas in self._scroll_canvases:
            try:
                if not canvas.winfo_exists() or not canvas.winfo_ismapped():
                    continue
                cx, cy = canvas.winfo_rootx(), canvas.winfo_rooty()
                cw, ch = canvas.winfo_width(), canvas.winfo_height()
            except tk.TclError:
                continue
            if cx <= x <= cx + cw and cy <= y <= cy + ch:
                delta = getattr(event, "delta", 0)
                num = getattr(event, "num", 0)
                if num == 4:
                    units = -3
                elif num == 5:
                    units = 3
                else:
                    units = int(-delta / 120) * 3 if delta else 0
                if units:
                    canvas.yview_scroll(units, "units")
                return "break"
        return None

    def _build_action_bar(self, parent):
        """固定在页签顶部的操作条：不随内容滚动，始终可见。"""
        self.action_bar = ttk.Frame(parent, style="Card.TFrame", padding=(10, 8))
        self.action_bar.pack(fill="x", padx=12, pady=(10, 0))
        row = ttk.Frame(self.action_bar, style="Card.TFrame")
        row.pack(fill="x")
        self.btn_run = ttk.Button(row, text="▶  开始一键配置", style="Accent.TButton",
                                  command=self._start_config)
        self.btn_run.pack(side="left")
        self.btn_download = ttk.Button(row, text="⬇  立即下载 MDK（Arm 官方 CDN）",
                                       command=self._download_mdk_now)
        self.btn_download.pack(side="left", padx=6)
        ttk.Button(row, text="打开工程目录", command=self._open_project_dir).pack(side="left", padx=6)
        ttk.Button(row, text="查看环境报告", command=self._open_report).pack(side="left", padx=6)
        ttk.Label(self.action_bar,
                  text="操作按钮固定在顶部；下方内容可用鼠标滚轮或右侧滚动条上下滚动。",
                  style="Card.TLabel", foreground="#475569").pack(anchor="w", pady=(6, 0))

        dl = ttk.Frame(self.action_bar, style="Card.TFrame")
        dl.pack(fill="x", pady=(6, 0))
        self._dl_ref = None
        self._dl_started = 0.0
        self.lbl_dl = ttk.Label(dl, text="MDK 下载：未开始", style="Card.TLabel",
                                foreground="#1E3A8A")
        self.lbl_dl.pack(side="left")
        self.pbar = ttk.Progressbar(dl, orient="horizontal", mode="determinate",
                                    maximum=100.0, length=300)
        self.pbar.pack(side="left", padx=10, fill="x", expand=True)
        self.pbar["value"] = 0

    def _reset_dl_progress(self, text: str = "MDK 下载：准备中…") -> None:
        self._dl_ref = None
        self._dl_started = time.time()
        self.pbar["value"] = 0
        self.lbl_dl.configure(text=text)

    def _on_download_progress(self, cur: int, total: int) -> None:
        """下载进度回调（工作线程调用），转交给 UI 线程刷新控件。"""
        self.msgq.put(("dl", (cur, total), ""))

    def _update_dl_progress(self, cur: int, total: int) -> None:
        now = time.time()
        if self._dl_ref is None:
            self._dl_ref = (cur, now)
            rate = 0.0
        else:
            dt = now - self._dl_ref[1]
            rate = (cur - self._dl_ref[0]) / dt if dt >= 0.6 else 0.0
            if dt >= 0.6:
                self._dl_ref = (cur, now)
        pct = cur * 100.0 / total if total else 0.0
        self.pbar["value"] = pct
        if cur <= 0:
            tail = "正在建立连接…"
        elif cur >= total and total:
            tail = "已完成"
        elif rate >= 1024:
            tail = "%s · 剩余约 %s" % (fmt_rate(rate), fmt_eta((total - cur) / rate))
        elif rate > 0:
            tail = "速度极慢（不足 1 KB/s），预计剩余 %s" % fmt_eta((total - cur) / rate)
        else:
            tail = "已下载 %.0f MB" % (cur / 1048576.0)
        self.lbl_dl.configure(
            text="MDK 下载：%.1f%%   %.0f / %.0f MB   %s"
                 % (pct, cur / 1048576.0, total / 1048576.0, tail))

    def _download_mdk_now(self):
        """直接从 Arm 官方 CDN 下载 MDK 安装包，不打开任何网页。"""
        if self.busy:
            messagebox.showinfo("提示", "已有任务正在进行，请等待完成。")
            return
        self.busy = True
        self.btn_download.configure(state="disabled", text="下载中…")
        dest = os.path.join(app_dir(), "downloads")
        self.log.delete("1.0", "end")
        self._reset_dl_progress()

        def work():
            last = [-1]
            try:
                self._log("开始从 Arm 官方 CDN 下载 MDK 评估版安装包"
                          "（约 913 MB，自适应 %d~%d 条连接分段并发，可断点续传）…"
                          % (core.MDK_START_CONNECTIONS, core.MDK_CONNECTIONS))

                def progress(cur, total):
                    self._on_download_progress(cur, total)
                    pct = int(cur * 100.0 / total / 10) * 10
                    if pct != last[0]:
                        last[0] = pct
                        self._log("MDK 下载进度：%d%%（%d / %d MB）" %
                                  (pct, cur // 1048576, total // 1048576))

                path, note = core.download_mdk_installer(
                    dest, core.MDK_EVAL_DEFAULT, progress=progress)
                self._log(note, "ok" if path else "bad")
                if not path:
                    self._log("提示：可改用浏览器或下载工具访问下面这个官方直链，"
                              "下完把 MDK539.EXE 放进 %s 再重试，工具会直接用本地文件：\n%s"
                              % (dest, core.official_mdk_url(core.MDK_EVAL_DEFAULT)))
            except Exception:
                self._log("下载异常：\n" + traceback.format_exc(), "bad")
            finally:
                self.msgq.put(("mdk_done", "", ""))

        threading.Thread(target=work, daemon=True).start()

    def _open_official_download(self):
        """保留官方产品页入口，供查阅许可条款；不是配置流程的一步。"""
        webbrowser.open(core.OFFICIAL["mdk_download"])

    def _build_ui(self):
        header = ttk.Frame(self, padding=(14, 12, 14, 4))
        header.pack(fill="x")
        ttk.Label(header, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(header,
                  text="目标芯片：STM32F103C8T6 (Cortex-M3, 64KB Flash / 20KB RAM)  ·  "
                       "本工具只使用官方安装与授权流程，不提供任何破解功能",
                  style="Sub.TLabel").pack(anchor="w", pady=(3, 0))

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=6)
        main = ttk.Frame(nb)
        lic = ttk.Frame(nb)
        src = ttk.Frame(nb)
        nb.add(main, text="  一键配置  ")
        nb.add(lic, text="  授权与合规  ")
        nb.add(src, text="  官方资料  ")

        # 核心按钮固定在首屏，不参与滚动；其余内容放进可滚动容器。
        self._build_action_bar(main)
        self.main_canvas, main_inner = self._make_scrollable(main)
        self._build_main(main_inner)
        _lic_canvas, lic_inner = self._make_scrollable(lic)
        self._build_license(lic_inner)
        _src_canvas, src_inner = self._make_scrollable(src)
        self._build_sources(src_inner)

        # 顶层绑定可覆盖后代控件的滚轮事件（Tk bindtags 含 toplevel）。
        self.bind("<MouseWheel>", self._on_global_wheel, add="+")
        self.bind("<Button-4>", self._on_global_wheel, add="+")
        self.bind("<Button-5>", self._on_global_wheel, add="+")

        self.status = tk.StringVar(value="就绪")
        bar = ttk.Frame(self, padding=(14, 4, 14, 10))
        bar.pack(fill="x")
        ttk.Label(bar, textvariable=self.status, style="Sub.TLabel").pack(side="left")

    def _build_main(self, parent):
        # 空白电脑引导：明确唯一需要人工的一步，避免用户面对一堆空输入框无从下手
        guide = ttk.Frame(parent, style="Card.TFrame", padding=12)
        guide.pack(fill="x", padx=14, pady=7)
        ttk.Label(guide, text="空白电脑：只需点一次「▶ 开始一键配置」",
                  style="Head.TLabel").pack(anchor="w")
        for text in (
            "① 从 Arm 官方 CDN 自动下载 MDK 评估版安装包（MDK539.EXE，约 913 MB，支持断点续传）。",
            "② 用 Keil 官方无人值守参数静默安装到上方推荐路径。",
            "③ 安装器件包：优先用随本工具附带的 downloads 文件夹（完全离线），"
            "没有时自动从 Keil 官网下载并安装。",
            "④ 自动生成 STM32F103C8T6 模板工程，并调用 UV4 编译验证。",
        ):
            ttk.Label(guide, text=text, wraplength=900, justify="left",
                      style="Card.TLabel").pack(anchor="w", pady=2)
        ttk.Label(guide,
                  text="全程不打开网页。可点顶部「⬇ 立即下载 MDK」提前下载，中断后再次运行会自动续传；"
                       "已装好 Keil 的电脑请取消勾选下方「自动下载并安装 Keil MDK」。",
                  wraplength=900, justify="left", style="Card.TLabel").pack(anchor="w", pady=(4, 0))
        ttk.Label(guide,
                  text="说明：Arm 的最终用户许可协议不允许把 MDK 安装包二进制打包进本工具再分发，"
                       "因此采用运行时从官方地址下载；授权请使用官方免费 MDK-Community。",
                  wraplength=900, justify="left", foreground="#B45309",
                  style="Card.TLabel").pack(anchor="w", pady=(4, 0))

        # ① 安装路径建议
        body = self._card(parent, "① 安装路径建议（启动即提示，可修改）")
        row = ttk.Frame(body, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="建议安装到：", style="Card.TLabel").pack(side="left")
        ent = ttk.Entry(row, textvariable=self.var_path, font=("Consolas", 11), width=58)
        ent.pack(side="left", padx=(4, 8), fill="x", expand=True)
        ttk.Button(row, text="浏览…", command=self._browse_path).pack(side="left")
        ttk.Button(row, text="恢复建议", command=self._restore_recommendation).pack(side="left", padx=(6, 0))
        ttk.Label(body, textvariable=self.var_reason, wraplength=900,
                  justify="left", style="Card.TLabel").pack(anchor="w", pady=(8, 2))
        self.path_result = tk.Text(body, height=5, wrap="word", font=("Microsoft YaHei UI", 9),
                                   bg="#FBFCFE", relief="solid", borderwidth=1)
        self.path_result.pack(fill="x", pady=(4, 0))
        self.path_result.tag_config("ok", foreground="#15803D")
        self.path_result.tag_config("err", foreground="#B91C1C")
        self.path_result.tag_config("warn", foreground="#B45309")
        self.var_path.trace_add("write", lambda *_: self._refresh_path_checks())

        # ② 环境体检
        body2 = self._card(parent, "② 本机环境体检")
        top = ttk.Frame(body2, style="Card.TFrame")
        top.pack(fill="x")
        ttk.Button(top, text="重新检测", command=self._start_detection).pack(side="left")
        ttk.Label(top, text="（只读检测，不会修改 Keil 安装）", style="Card.TLabel").pack(side="left", padx=8)
        self.tree = ttk.Treeview(body2, columns=("item", "value"), show="headings", height=6)
        self.tree.heading("item", text="检测项")
        self.tree.heading("value", text="结果")
        self.tree.column("item", width=210, anchor="w")
        self.tree.column("value", width=700, anchor="w")
        self.tree.pack(fill="x", pady=(8, 0))

        # ③ 配置选项与执行日志（主操作按钮已移到顶部固定操作条）
        body3 = self._card(parent, "③ 配置选项与日志")
        opts = ttk.Frame(body3, style="Card.TFrame")
        opts.pack(fill="x")
        self.chk_mdk = ttk.Checkbutton(opts, text="安装 MDK Core（空白电脑自动勾选）",
                                       variable=self.var_do_mdk)
        self.chk_mdk.grid(row=0, column=0, sticky="w", padx=(0, 18))
        ttk.Checkbutton(opts, text="安装缺失器件包（离线 .pack）",
                        variable=self.var_do_packs).grid(row=0, column=1, sticky="w")
        ttk.Checkbutton(opts, text="同意器件包内置许可（开始配置即视为同意）",
                        variable=self.var_agree).grid(row=1, column=0, sticky="w", padx=(0, 18), pady=(4, 0))
        ttk.Checkbutton(opts, text="生成 STM32F103C8T6 模板工程",
                        variable=self.var_do_project).grid(row=1, column=1, sticky="w", pady=(4, 0))
        ttk.Checkbutton(opts, text="用本机 UV4 实际编译验证",
                        variable=self.var_do_build).grid(row=2, column=0, sticky="w", padx=(0, 18), pady=(4, 0))
        ttk.Checkbutton(opts, text="启动时显示路径提示",
                        variable=self.var_tip, command=self._save_tip).grid(row=2, column=1, sticky="w", pady=(4, 0))
        ttk.Checkbutton(opts, text="自动从 Keil 官网下载缺失器件包（推荐，无需自备 .pack）",
                        variable=self.var_auto_download).grid(row=3, column=0, columnspan=2,
                                                               sticky="w", pady=(4, 0))
        self.chk_auto_mdk = ttk.Checkbutton(
            opts, text="自动从 Arm 官方 CDN 下载并安装 Keil MDK（约 913 MB，可断点续传）",
            variable=self.var_auto_mdk)
        self.chk_auto_mdk.grid(row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.lbl_mdk_note = ttk.Label(opts, text="", style="Card.TLabel",
                                      foreground="#9A3412", wraplength=880,
                                      justify="left")
        self.lbl_mdk_note.grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))

        files = ttk.Frame(body3, style="Card.TFrame")
        files.pack(fill="x", pady=(10, 4))
        ttk.Label(files, text="已有 MDK 安装包目录（可留空，自动下载）：",
                  style="Card.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Entry(files, textvariable=self.var_installer_dir, width=46).grid(row=0, column=1, sticky="we", padx=5)
        ttk.Button(files, text="选择", command=lambda: self._pick_dir(self.var_installer_dir)).grid(row=0, column=2)
        ttk.Label(files, text="离线 Pack 目录（可留空，自动从官网下载）：",
                  style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(files, textvariable=self.var_pack_dir, width=46).grid(row=1, column=1, sticky="we", padx=5, pady=(4, 0))
        ttk.Button(files, text="选择", command=lambda: self._pick_dir(self.var_pack_dir)).grid(row=1, column=2, pady=(4, 0))
        ttk.Label(files, text="驱动安装程序：", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(files, textvariable=self.var_driver, width=46).grid(row=2, column=1, sticky="we", padx=5, pady=(4, 0))
        ttk.Button(files, text="选择", command=self._pick_driver).grid(row=2, column=2, pady=(4, 0))
        ttk.Label(files,
                  text="Keil 官方安装器登记信息（可改；留空会自动填中性值，避免新电脑里四项全空白）：",
                  style="Card.TLabel").grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
        reg = ttk.Frame(files, style="Card.TFrame")
        reg.grid(row=4, column=0, columnspan=3, sticky="w")
        for i, (label, var) in enumerate((("名", self.var_first), ("姓", self.var_last),
                                          ("邮箱", self.var_email), ("公司", self.var_org))):
            ttk.Label(reg, text=label, style="Card.TLabel").grid(row=0, column=i * 2,
                                                                 sticky="w", padx=(0, 4))
            ttk.Entry(reg, textvariable=var, width=18).grid(row=0, column=i * 2 + 1,
                                                            sticky="w", padx=(0, 10))
        files.columnconfigure(1, weight=1)

        self.log = tk.Text(body3, height=6, wrap="word", font=("Consolas", 9),
                           bg="#0F172A", fg="#E2E8F0", relief="solid", borderwidth=1)
        self.log.pack(fill="x", pady=(10, 0))
        self.log.tag_config("ok", foreground="#86EFAC")
        self.log.tag_config("bad", foreground="#FCA5A5")
        self.log.tag_config("info", foreground="#93C5FD")

    def _build_license(self, parent):
        body = self._card(parent, "授权与合规说明")
        txt = tk.Text(body, wrap="word", font=("Microsoft YaHei UI", 10),
                      bg="#FBFCFE", relief="solid", borderwidth=1, height=22)
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", core.license_guidance_text())
        txt.configure(state="disabled")
        row = ttk.Frame(body, style="Card.TFrame")
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="打开 MDK-Community 官方激活说明",
                   command=lambda: webbrowser.open(core.OFFICIAL["community_activation"])).pack(side="left")
        ttk.Button(row, text="打开官方免费版介绍",
                   command=lambda: webbrowser.open(core.OFFICIAL["community"])).pack(side="left", padx=6)

    def _build_sources(self, parent):
        body = self._card(parent, "已联网核实的官方来源")
        for title, url in core.official_sources():
            row = ttk.Frame(body, style="Card.TFrame")
            row.pack(fill="x", pady=3)
            ttk.Label(row, text="• " + title, width=52, anchor="w",
                      style="Card.TLabel").pack(side="left")
            ttk.Label(row, text=url, style="Card.TLabel", foreground="#1D4ED8").pack(side="left")
            ttk.Button(row, text="打开", command=lambda u=url: webbrowser.open(u)).pack(side="right")
        note = ("说明：本工具不分发 Keil MDK 安装包与器件包，只调用官方安装器、"
                "官方 cpackget 与本机已下载的 .pack 文件；安装包请从上述官方页面获取。")
        ttk.Label(body, text=note, wraplength=900, justify="left",
                  style="Card.TLabel").pack(anchor="w", pady=(10, 0))

    # ------------------------------------------------------------------
    def _log(self, text: str, tag: str = "info"):
        self.msgq.put(("log", text, tag))

    def _pump(self):
        try:
            while True:
                kind, a, b = self.msgq.get_nowait()
                if kind == "log":
                    self.log.insert("end", a + "\n", b)
                    self.log.see("end")
                elif kind == "status":
                    self.status.set(a)
                elif kind == "dl":
                    self._update_dl_progress(a[0], a[1])
                elif kind == "env":
                    self._apply_env(a)
                elif kind == "report":
                    self.report_path = a
                    self._log("环境报告已保存：" + a, "ok")
                elif kind == "done":
                    self.busy = False
                    self.btn_run.configure(state="normal", text="▶  开始一键配置")
                elif kind == "mdk_done":
                    self.busy = False
                    self.btn_download.configure(state="normal",
                                                text="⬇  立即下载 MDK（Arm 官方 CDN）")
        except queue.Empty:
            pass
        self.after(120, self._pump)

    def _start_detection(self):
        self._log("开始只读环境体检…")
        self.msgq.put(("status", "正在检测本机 Keil 环境…", ""))

        def work():
            try:
                env = core.probe_environment()
                self.msgq.put(("env", env, ""))
                self._log("环境体检完成", "ok")
            except Exception:
                self._log("环境体检异常：\n" + traceback.format_exc(), "bad")
            finally:
                self.msgq.put(("status", "就绪", ""))

        threading.Thread(target=work, daemon=True).start()

    def _apply_env(self, env: dict):
        self.env = env
        # 空白电脑自动勾上「安装 MDK Core」，用户直接点一次「开始一键配置」即可；
        # 已装 Keil 的机器不仅不勾，而且把两个 MDK 相关勾选框置灰并说明原因——
        # 否则用户勾了却什么也不发生（装配逻辑里 primary 存在时确实不会重装）。
        if not env["installations"]:
            self.var_do_mdk.set(True)
            self.var_auto_mdk.set(True)
            self.chk_mdk.state(["!disabled"])
            self.chk_auto_mdk.state(["!disabled"])
            self.lbl_mdk_note.configure(text="")
        else:
            self.var_do_mdk.set(False)
            self.chk_mdk.state(["disabled"])
            self.chk_auto_mdk.state(["disabled"])
            first = env["primary"]
            self.lbl_mdk_note.configure(
                text="本机已装 Keil %s（%s）：为避免多份 UV4/TOOLS.INI 冲突，"
                     "工具不会重复安装，这两项已置灰。若要体验「空白电脑」的完整安装流程，"
                     "请换一台没有 Keil 的电脑；本机可用下面的路径体检、器件包、模板工程与编译验证。"
                     % (first.version, first.root))
        rec = env["recommendation"]
        self.var_path.set(rec.path)
        self.var_reason.set(rec.reason + "  ｜  " + rec.official_note)
        self.env_ready.set()

        for row in self.tree.get_children():
            self.tree.delete(row)
        installs = env["installations"]
        for i in installs:
            self.tree.insert("", "end", values=(
                "Keil 安装", "%s  ·  版本 %s  ·  %s  ·  %s%s" %
                (i.root, i.version or "未知", i.kind, i.source,
                 ("  ⚠ " + i.path_risk) if i.path_risk else "")))
        if not installs:
            self.tree.insert("", "end", values=("Keil 安装", "未检测到 Keil，需要安装 MDK Core"))
        self.tree.insert("", "end", values=("Pack 根目录", env["pack_root"] or "未定位"))
        for name in core.REQUIRED_PACKS:
            vers = env["installed_packs"].get(name, [])
            self.tree.insert("", "end", values=(
                "器件包 " + name,
                ("已安装 " + "/".join(vers)) if vers else "未安装（需要离线 .pack）"))
        self.tree.insert("", "end", values=(
            "其它已装包", ", ".join(sorted(k for k in env["installed_packs"]
                                          if k not in core.REQUIRED_PACKS)) or "无"))
        self.tree.insert("", "end", values=(
            "离线 .pack 缓存", "%d 个" % len(env["offline_packs"])))
        self.tree.insert("", "end", values=(
            "cpackget 工具", env["cpackget"] or "未找到"))
        drv = env["drivers"]
        self.tree.insert("", "end", values=(
            "调试器驱动", "ST-Link: %s ｜ CH34x: %s ｜ KEIL USB: %s" %
            ("已装" if (drv["stlink_driver"] or drv.get("stlink_in_store"))
             else "未检出",
             "已装" if drv["ch34x_driver"] else "未检出",
             "已装" if drv["keil_usb_driver"] else "未检出")))
        self.tree.insert("", "end", values=(
            "当前已连接设备", ", ".join(drv["connected_devices"]) or "无（未插入调试器）"))
        self.tree.insert("", "end", values=(
            "推荐安装路径", rec.path + "（备选 " + rec.alternative + "）"))
        self._refresh_path_checks()

        if self.var_tip.get():
            messagebox.showinfo(
                "安装路径建议",
                "建议把 Keil MDK 安装到：\n\n    %s\n\n理由：%s\n\n"
                "禁止：中文/空格/系统受保护目录（如 D:\\学习资料\\Keil、C:\\Program Files\\Keil）。\n"
                "备选：%s\n\n%s" %
                (rec.path, rec.reason, rec.alternative, rec.official_note))

    def _refresh_path_checks(self):
        path = self.var_path.get()
        checks = core.validate_install_path_text(path)
        if path and os.path.isabs(path):
            roots = [i.root for i in self.env.get("installations", [])]
            checks += core.check_path_runtime(path, roots)
        self.path_result.configure(state="normal")
        self.path_result.delete("1.0", "end")
        if not path:
            self.path_result.insert("end", "正在生成路径建议…\n")
        else:
            for c in checks:
                tag = "ok" if c.passed else ("err" if c.severity == "error" else "warn")
                mark = "通过" if c.passed else ("阻断" if c.severity == "error" else "提示")
                self.path_result.insert("end", "[%s] %s  %s\n" % (mark, c.code, c.message), tag)
            blocked = core.has_blocking_error(checks)
            self.path_result.insert(
                "end",
                ("结论：该路径可用，可执行一键配置。\n" if not blocked
                 else "结论：该路径不可用，一键配置将跳过所有写操作，请先修正路径。\n"),
                "ok" if not blocked else "err")
        self.path_result.configure(state="disabled")

    # ------------------------------------------------------------------
    def _browse_path(self):
        d = filedialog.askdirectory(title="选择 Keil MDK 安装目录（必须纯英文、无空格）")
        if d:
            self.var_path.set(os.path.normpath(d))

    def _pick_dir(self, var):
        d = filedialog.askdirectory(title="选择目录")
        if d:
            var.set(os.path.normpath(d))

    def _pick_driver(self):
        p = filedialog.askopenfilename(title="选择 ST-Link 驱动安装程序",
                                       filetypes=[("可执行程序", "*.exe"), ("所有文件", "*.*")])
        if p:
            self.var_driver.set(p)

    def _restore_recommendation(self):
        if self.env.get("recommendation"):
            self.var_path.set(self.env["recommendation"].path)

    def _save_tip(self):
        self.settings["show_startup_tip"] = bool(self.var_tip.get())
        save_settings(self.settings)

    def _open_project_dir(self):
        d = os.path.join(app_dir(), "STM32F103C8_Template")
        if os.path.isdir(d):
            os.startfile(d)
        else:
            messagebox.showinfo("提示", "尚未生成模板工程，请先执行一键配置。\n目标目录：" + d)

    def _open_report(self):
        if self.report_path and os.path.isfile(self.report_path):
            os.startfile(self.report_path)
        else:
            messagebox.showinfo("提示", "尚未生成环境报告，请先执行一键配置。")

    def _start_config(self):
        if self.busy:
            return
        checks = core.validate_install_path_text(self.var_path.get())
        if core.has_blocking_error(checks):
            messagebox.showerror("路径不合法", "当前安装路径含阻断项，请先在上方修正路径。")
            return
        if (self.var_do_mdk.get() and not self.var_auto_mdk.get()
                and not self.var_installer_dir.get()):
            messagebox.showinfo("需要官方安装包",
                                "已关闭自动下载，请指定已有 MDK5xx.exe 所在目录，"
                                "或重新勾选「自动从 Arm 官方 CDN 下载并安装 Keil MDK」。")
            return
        self.busy = True
        self.btn_run.configure(state="disabled", text="配置进行中…")
        self.log.delete("1.0", "end")
        self._reset_dl_progress("MDK 下载：等待开始…")
        self.settings["last_path"] = self.var_path.get()
        save_settings(self.settings)

        plan = {
            "chosen_path": self.var_path.get(),
            "project_dir": os.path.join(app_dir(), "STM32F103C8_Template"),
            "installer_dir": self.var_installer_dir.get(),
            "pack_dir": self.var_pack_dir.get(),
            "driver_installer": self.var_driver.get(),
            "agree_pack_license": bool(self.var_agree.get()),
            "auto_download_packs": bool(self.var_auto_download.get()),
            "auto_download_mdk": bool(self.var_auto_mdk.get()),
            "mdk_version": core.MDK_EVAL_DEFAULT,
            "pack_download_dir": os.path.join(app_dir(), "downloads"),
            "progress": self._on_download_progress,
            "first": self.var_first.get(), "last": self.var_last.get(),
            "email": self.var_email.get(), "org": self.var_org.get(),
            "do_install_mdk": bool(self.var_do_mdk.get()),
            "do_install_packs": bool(self.var_do_packs.get()),
            "do_install_stlink_driver": True,
            "do_configure_uvision_admin": True,
            "do_generate_project": bool(self.var_do_project.get()),
            "do_build_project": bool(self.var_do_build.get()),
        }

        def work():
            try:
                report = core.run_configuration(plan, log=self._log)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                out = os.path.join(app_dir(), "logs", "report_%s.json" % stamp)
                core.write_report(report, out)
                self.msgq.put(("report", out, ""))
                self._log("一键配置结束。", "ok")
            except Exception:
                self._log("配置过程异常：\n" + traceback.format_exc(), "bad")
            finally:
                self.msgq.put(("done", "", ""))
                self.msgq.put(("status", "就绪", ""))

        threading.Thread(target=work, daemon=True).start()


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
