import json
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from api import project_info
from api.log_redaction import normalize_log
from api.task_result import RESULT_LABELS, clear_result, read_result
from api.updates import UpdateError, check_update, download_update
from api.ai_setup import (
    ANSWER_MODES, CUSTOM_PROVIDERS, DEEPSEEK_SETUP, answer_mode, apply_answer_selection,
    effective_answer_config, provider_choices, provider_names,
)
from api.timeutil import beijing_now
import solo_config
import solo_update
from ulearning.service import SITE_CHOICES, saved_account
from solo_ai import (
    TIKU_BOOLEANS,
    TIKU_DEFAULTS,
)


PAPER = "#f4f8f5"
WHITE = "#ffffff"
INK = "#24352f"
MUTED = "#50635b"
LINE = "#d7e4dc"
MINT = "#e0f0e7"
GREEN = "#17624d"
PEACH = "#fff3e8"
PLUM = "#f4edf8"
SKY = "#eaf2fc"
CONSOLE = "#202b35"
FONT = "Microsoft YaHei UI"
STATUS_COLORS = {
    "idle": ("#ecefeb", MUTED),
    "running": (SKY, "#294e84"),
    "success": (MINT, "#175741"),
    "failed": ("#fbecef", "#8b3042"),
    "stopped": ("#f7e4d2", "#78451f"),
}


OPTION_HELP = {
    "username": "学习通登录账号。未启用 Cookie 登录时，与密码一起使用。",
    "password": "账号的登录密码；界面遮罩，但保存后仍以明文写入本机 config.ini。",
    "cookies": "填写完整 Cookie（形如 name=value; name2=value2）。留空时尝试使用本机 cookies.txt。",
    "course_list": "英文逗号分隔多个课程 ID；all 或留空表示全部课程。“读取课程”可多选回填。",
    "use_cookies": "勾选：忽略账号密码，使用 Cookie 登录；不勾选：使用账号和密码。过期 Cookie 需更新。",
    "user_agent": "可选的任务 User-Agent。留空使用内置兼容值；一般无需修改。",
    "jobs": "同时处理的章节数，1 到 16。建议从 1 开始，过高并发可能触发平台限制。",
    "speed": "音视频播放速度，1 为原速，最大 2。实际有效时长及完成状态以平台返回为准。",
    "video_mode": "normal：仅处理未完成视频并续播；replay_all：所有视频从头播放。开启“完整累积音视频时长”时会优先重看。",
    "force_video_time": "勾选后会从头重看已完成的音视频并累积完整时长，normal 续播不再生效；不会重做作业、文档或直播。不保证平台计入有效时长。",
    "notopen_action": "retry：稍后重试未开放的任务点；continue：跳过该任务点继续。不会绕过课程开放限制。",
    "retry_interval": "失败或未开放章节再次尝试前的等待秒数，可填小数且不能小于 0。",
    "add_learning_count": "主任务完成后，继续轮询访问章节以增加学习次数；会显著延长运行时间。",
    "target_count": "增加学习次数时的目标总次数，所有章节轮流访问，每访问一次计 1 次。",
    "service_mode": "DeepSeek 只需填写官方 API Key。也可选择题库、关闭答题，或接入其他 AI。",
    "bank_provider": "选择题库服务，或选择「关闭答题」。",
    "custom_provider": "选择自定义 AI 或 SiliconFlow；使用支持视觉的模型才能识别图片。",
    "deepseek_key": "由 DeepSeek 开放平台创建；本机配置明文保存，请勿分享。",
    "tokens": "言溪题库或 LIKE 知识库的 Token，多个用英文逗号分隔；仅所选第三方题库使用。",
    "url": "TikuAdapter 适配器地址，例如本机或局域网中的 tikuAdapter 服务；仅适配器题库使用。",
    "go_authorization": "仅 TikuGo 使用，可留空。",
    "endpoint": "填写 AI 基础地址，通常以 /v1 结尾。题目和选项会发送给你配置的服务。",
    "key": "AI 服务的 API Key；界面遮罩，但本机 config.ini 为明文。不要分享配置文件，调用可能产生费用。",
    "model": "填写服务商提供的准确模型 ID。开启图片识别时需选择支持视觉的模型。",
    "http_proxy": "可选 HTTP(S) 代理地址；留空不显式设置代理（仍可能使用系统环境代理）。仅对 AI 服务生效。",
    "ai_vision": "仅 AI 服务。开启后将题目图片发送给配置的视觉模型，依次检测 Responses、Chat Completions、Anthropic Messages。",
    "siliconflow_endpoint": "硅基流动完整请求地址，需包含 /v1/chat/completions；支持填写自定义兼容端点。",
    "siliconflow_key": "硅基流动 API Key；界面遮罩，本机明文保存。请求会向所填地址发送题目和选项，可能产生费用。",
    "siliconflow_model": "填写硅基流动账号可用的准确模型 ID，例如服务商模型列表中的标识。",
    "check_llm_connection": "启动任务时额外发送一次测试请求，可能消耗额度；失败会记入日志，现有任务逻辑仍继续运行。",
    "submit": "不勾选：只保存找到的答案，需自行检查和提交。勾选：允许自动提交；解锁章节重试时可能忽略覆盖率阈值。AI 不保证答对。",
    "cover_rate": "0 到 1；0.9 表示找到答案的题目达到 90% 才通常允许提交。它不是正确率；解锁章节重试存在例外。",
    "delay": "查询多个题目之间的等待秒数，可填小数且不能小于 0；与 API 最小请求间隔共同生效。",
    "min_interval_seconds": "同一 AI 实例两次请求之间的最小间隔，整数秒；0 表示不额外限流，并发章节会共享该实例的请求锁。",
    "true_list": "判断题答案命中这些词时判为“正确”，英文逗号分隔。",
    "false_list": "判断题答案命中这些词时判为“错误”，英文逗号分隔。",
    "notify_provider": "任务完成或失败时的外部通知：ServerChan、Qmsg、Bark 或 Telegram；留空关闭。",
    "notify_url": "推送服务 URL，通常已包含密钥；界面遮罩，本机明文保存。",
    "notify_tg_chat_id": "仅 Telegram 使用：接收消息的 Chat ID；界面遮罩。",
    "homework_enabled": "作业答题总开关：取消勾选后「作业答题」页只做只读查询，不执行任何作答。",
    "homework_submit": "作业独立提交开关：不勾选只保存（不写入成绩）；勾选后覆盖率达标即提交。建议先做「解析自检」。",
    "homework_cover_rate": "作业提交所需的最低题库覆盖率，0 到 1；低于该值只保存。覆盖率不等于正确率。",
    "homework_max_works": "单次「作业答题」最多处理的作业份数，1 到 100；超过部分需再次运行。",
    "homework_only_undone": "只处理状态为未交的作业；取消勾选会连已交作业一起处理（可能覆盖已交答卷）。",
    "homework_random_fill": "题库全部未命中时随机选择选项或填空，会降低正确率；默认关闭。",
    "homework_delay": "每份作业之间的等待秒数，可填小数且不能小于 0，用于降低请求频率。",
}


def worker_command(mode, config_path):
    entry = [] if getattr(sys, "frozen", False) else [
        str(Path(__file__).resolve().with_name("solo.py"))
    ]
    return [sys.executable, *entry, mode, "-c", str(config_path)]


def terminate_worker(process):
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=10, check=False,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


class SoloWindow:
    HISTORY_LIMIT = 50

    def __init__(self, root, app_dir, config_path):
        self.root = root
        self.app_dir = Path(app_dir)
        self.config_path = Path(config_path)
        self.output_queue = queue.Queue()
        self.course_results = queue.Queue()
        self.ai_results = queue.Queue()
        self.update_results = queue.Queue()
        self.update_busy = False
        self.update_prompted = None
        self.homework_results = queue.Queue()
        self.worker_lock = threading.Lock()
        self.closed = threading.Event()
        self.process = None
        self.course_process = None
        self.course_fetch_pending = False
        self.ai_process = None
        self.homework_process = None
        self.ulearning_process = None
        self.ulearning_results = queue.Queue()
        self.ulearning_pending = False
        self.ulearning_courses = []
        self._ulearning_checked = set()
        self._ulearning_names = {}
        self._ulearning_kinds = {}
        self.ulearning_tree_cache = []
        # 运行位：None / "course" / "homework"，启动前就占位，避免线程未赋值时的空档
        self.run_owner = None
        self.run_active = False
        self.homework_items = []
        self.ai_check_pending = False
        self.task_log = None
        self.task_log_path = None
        self.current_history_id = None
        self.stop_requested = False
        self.after_id = None
        self.values = {}
        self.widgets = {}
        self.help_labels = {}
        self.scroll_canvases = []
        self.history_entries = []
        self._configure_style()
        self._build()
        self._load_config()
        self._load_history()
        self._poll_process()
        if getattr(sys, "frozen", False):
            self.root.after(800, self._startup_updates)

    def _configure_style(self):
        self.root.title("学习通单人助手")
        self.root.geometry("1080x780")
        self.root.minsize(900, 650)
        self.root.configure(bg=PAPER)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=PAPER)
        style.configure("Panel.TFrame", background=WHITE)
        style.configure("Launch.TFrame", background=PEACH)
        style.configure("TLabel", background=PAPER, foreground=INK, font=(FONT, 10))
        style.configure("Panel.TLabel", background=WHITE)
        style.configure("Help.TLabel", background=WHITE, foreground=MUTED, font=(FONT, 9))
        style.configure("Warn.TLabel", background=WHITE, foreground="#8a491c", font=(FONT, 9))
        style.configure("Title.TLabel", font=(FONT, 20, "bold"))
        style.configure("Hint.TLabel", foreground=MUTED, font=(FONT, 9))
        style.configure("Clock.TLabel", background=SKY, foreground="#294e84", font=(FONT, 9), padding=(9, 5))
        style.configure("Launch.TLabel", background=PEACH, foreground="#734329", font=(FONT, 11, "bold"))
        for state, (background, foreground) in STATUS_COLORS.items():
            style.configure(f"{state}.Status.TLabel", background=background, foreground=foreground,
                            font=(FONT, 9, "bold"), padding=(8, 4))
        for tone, background, foreground in (
            ("Mint", MINT, GREEN), ("Sky", SKY, "#294e84"),
            ("Peach", PEACH, "#734329"), ("Plum", PLUM, "#674375"),
        ):
            style.configure(f"{tone}.Section.TLabel", background=background, foreground=foreground,
                            font=(FONT, 11, "bold"), padding=(11, 6))
        style.configure("TButton", font=(FONT, 9), padding=(10, 5),
                        background=WHITE, bordercolor=LINE, lightcolor=WHITE, darkcolor=WHITE, foreground=INK)
        style.map("TButton", background=[("disabled", "#edf1ee"), ("pressed", MINT), ("active", PAPER)],
                  foreground=[("disabled", "#6c746f")], bordercolor=[("focus", GREEN)])
        style.configure("Primary.TButton", font=(FONT, 10, "bold"), padding=(15, 7))
        style.map("Primary.TButton", background=[("disabled", "#e2eae5"), ("pressed", "#104735"),
                  ("active", "#205841"), ("!disabled", GREEN)],
                  foreground=[("disabled", MUTED), ("!disabled", WHITE)],
                  bordercolor=[("focus", INK), ("!disabled", GREEN)])
        style.map("Stop.TButton", foreground=[("disabled", "#6c746f"), ("!disabled", "#8b3042")],
                  background=[("disabled", "#f1eeeb"), ("active", "#fbecef")])
        style.configure("TEntry", padding=6, fieldbackground=WHITE, foreground=INK, bordercolor=LINE)
        style.map("TEntry", bordercolor=[("focus", GREEN)])
        style.configure("TCombobox", padding=5, foreground=INK, bordercolor=LINE)
        style.map("TCombobox", fieldbackground=[("readonly", WHITE)], bordercolor=[("focus", GREEN)])
        style.configure("TCheckbutton", background=WHITE, foreground=INK, font=(FONT, 10))
        style.map("TCheckbutton", background=[("active", PAPER)], indicatorcolor=[("selected", "#aad6bf")])
        style.configure("TNotebook", background=PAPER, borderwidth=0, bordercolor=LINE,
                        lightcolor=LINE, darkcolor=LINE, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", padding=(19, 8), font=(FONT, 10, "bold"),
                        bordercolor=LINE, darkcolor=LINE, lightcolor=WHITE)
        style.map("TNotebook.Tab", background=[("selected", MINT), ("active", "#eaf2ed"), ("!selected", PAPER)],
                  foreground=[("selected", GREEN), ("!selected", MUTED)], bordercolor=[("selected", "#b5d6c5")],
                  padding=[("selected", (19, 8))], lightcolor=[("selected", MINT), ("!selected", WHITE)])
        style.configure("TPanedwindow", background=PAPER)
        style.configure("Sash", sashthickness=8, gripcount=3)
        style.configure("TScrollbar", background="#dbe9e0", troughcolor=PAPER, arrowcolor=MUTED,
                        bordercolor=LINE, lightcolor=PAPER, darkcolor=LINE)
        style.map("TScrollbar", background=[("pressed", "#c0d8ca"), ("active", "#cce0d3")])
        style.configure("Treeview", rowheight=30, font=(FONT, 9), fieldbackground=WHITE,
                        background=WHITE, foreground=INK, bordercolor=LINE)
        style.configure("Treeview.Heading", font=(FONT, 9, "bold"), padding=(7, 5),
                        background=MINT, foreground=INK, bordercolor=LINE)
        style.map("Treeview", background=[("selected", "#d1e7db")], foreground=[("selected", INK)])

    def _build(self):
        outer = ttk.Frame(self.root, padding=(24, 18))
        outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 15))
        mark = tk.Canvas(header, width=42, height=42, bg=MINT, highlightthickness=0, takefocus=False)
        mark.create_polygon(10, 12, 17, 12, 21, 15, 25, 12, 32, 12, 32, 28,
                            25, 28, 21, 31, 17, 28, 10, 28, fill=WHITE, outline=GREEN, width=2)
        mark.create_line(21, 15, 21, 30, fill=GREEN, width=2)
        mark.create_line(27, 10, 27, 19, fill="#bc7447", width=2)
        mark.pack(side="left", padx=(0, 11))
        ttk.Label(header, text="学习通单人助手", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text="北京时间 · UTC+8", style="Clock.TLabel").pack(side="right")
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill="both", expand=True)
        run_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
        homework_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
        config_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
        ai_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
        ulearning_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
        about_tab = ttk.Frame(self.tabs, padding=(0, 12, 0, 0))
        self.tabs.add(run_tab, text="运行控制")
        self.tabs.add(homework_tab, text="作业答题（测试）")
        self.tabs.add(config_tab, text="单人配置")
        self.tabs.add(ai_tab, text="AI 答题")
        self.tabs.add(ulearning_tab, text="优学院")
        self.tabs.add(about_tab, text="关于")

        self._build_run_tab(run_tab)
        self._build_homework_tab(homework_tab)
        self._build_config_tab(config_tab)
        self._build_ai_tab(ai_tab)
        self._build_ulearning_tab(ulearning_tab)
        self._build_about_tab(about_tab)
        self.about_tab = about_tab
        self.tabs.enable_traversal()
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        # 页签全部建好后再读一次答题来源, 此时 AI 页的变量才存在
        self._refresh_ulearning_hint()

    def _refresh_ulearning_hint(self):
        hint = getattr(self, "_ulearning_ai_var", None)
        if hint is not None:
            hint.set(f"当前答题来源：{self._answer_source_label()}")

    def _panel(self, parent, title, subtitle=None, tone="Mint"):
        frame = ttk.Frame(parent, style="Panel.TFrame", padding=(14, 11))
        ttk.Label(frame, text=title, style=f"{tone}.Section.TLabel").pack(anchor="w", pady=(0, 6))
        if subtitle:
            ttk.Label(frame, text=subtitle, style="Help.TLabel").pack(anchor="w", pady=(0, 8))
        return frame

    def _build_run_tab(self, parent):
        controls = ttk.Frame(parent, style="Launch.TFrame", padding=(13, 9))
        controls.pack(fill="x", pady=(0, 10))
        ttk.Label(controls, text="任务控制", style="Launch.TLabel").pack(side="left", padx=(0, 12))
        self.status_var = tk.StringVar(value="未运行")
        self.status_label = ttk.Label(controls, textvariable=self.status_var, style="idle.Status.TLabel")
        self.status_label.pack(side="left")
        self.start_button = ttk.Button(controls, text="启动任务", style="Primary.TButton", command=self.start_task)
        self.start_button.pack(side="right", padx=(8, 0))
        self.stop_button = ttk.Button(controls, text="停止", style="Stop.TButton", command=self.stop_task, state="disabled")
        self.stop_button.pack(side="right")

        panes = ttk.PanedWindow(parent, orient="vertical")
        panes.pack(fill="both", expand=True)
        log_panel = self._panel(panes, "任务输出", tone="Sky")
        panes.add(log_panel, weight=3)
        self.log_text = tk.Text(
            log_panel, wrap="word", state="disabled", bg=CONSOLE, fg="#e6f2ed",
            selectbackground="#365f63", selectforeground=WHITE,
            insertbackground=WHITE, relief="flat", padx=12, pady=10,
            highlightthickness=1, highlightbackground=CONSOLE, highlightcolor="#86cbb0",
            font=("Cascadia Mono", 10), height=10,
        )
        scrollbar = ttk.Scrollbar(log_panel, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        history = self._panel(panes, "任务历史", "最近 50 次任务；日志保存在 logs 目录。")
        panes.add(history, weight=2)
        toolbar = ttk.Frame(history, style="Panel.TFrame")
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="查看日志", command=self.open_history_log).pack(side="left")
        ttk.Button(toolbar, text="再次运行", command=self.rerun_history).pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="打开日志目录", command=self.open_log_dir).pack(side="left", padx=(8, 0))
        columns = ("started", "status", "courses", "params", "exit")
        self.history_tree = ttk.Treeview(history, columns=columns, show="headings", height=5)
        self.history_tree.tag_configure("alternate", background="#f6faf7")
        for state, (_, foreground) in STATUS_COLORS.items():
            self.history_tree.tag_configure(state, foreground=foreground)
        for column, title, width in (
            ("started", "开始时间", 150),
            ("status", "状态", 80),
            ("courses", "课程", 200),
            ("params", "参数", 230),
            ("exit", "退出码", 70),
        ):
            self.history_tree.heading(column, text=title, anchor="w")
            self.history_tree.column(column, width=width, anchor="w", stretch=True)
        history_scroll = ttk.Scrollbar(history, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=history_scroll.set)
        self.history_tree.pack(side="left", fill="both", expand=True)
        history_scroll.pack(side="right", fill="y")
        self.history_tree.bind("<Double-1>", lambda _event: self.open_history_log())

    def _build_homework_tab(self, parent):
        controls = ttk.Frame(parent, style="Launch.TFrame", padding=(13, 9))
        controls.pack(fill="x", pady=(0, 8))
        ttk.Label(controls, text="作业自动答题", style="Launch.TLabel").pack(side="left", padx=(0, 12))
        ttk.Label(controls, text="测试", style="Clock.TLabel").pack(side="left", padx=(0, 12))
        self.homework_status_var = tk.StringVar(value="未开始")
        self.homework_status_label = ttk.Label(
            controls, textvariable=self.homework_status_var, style="idle.Status.TLabel"
        )
        self.homework_status_label.pack(side="left")
        self.homework_refresh_button = ttk.Button(
            controls, text="拉取作业列表", style="Primary.TButton", command=self.homework_refresh
        )
        self.homework_refresh_button.pack(side="right")
        # 让用户随时看到当前提交模式，避免误以为点按钮就一定提交或不提交
        self.homework_mode_var = tk.StringVar(value="")
        ttk.Label(controls, textvariable=self.homework_mode_var,
                  style="Hint.TLabel").pack(side="left", padx=(12, 0))

        # 操作按钮单独一行：默认窗口宽度下 4 个按钮并排会挤掉“拉取作业列表”
        actions = ttk.Frame(parent, style="Panel.TFrame", padding=(4, 0, 4, 8))
        actions.pack(fill="x")
        # 先 pack 右侧按钮，再 pack 左侧提示文本：否则长文本会先占满整行把按钮挤出去
        self.homework_submit_button = ttk.Button(
            actions, text="直接提交", style="Stop.TButton",
            command=lambda: self.homework_answer("submit"), state="disabled",
        )
        self.homework_submit_button.pack(side="right", padx=(8, 6))
        self.homework_save_button = ttk.Button(
            actions, text="仅保存", command=lambda: self.homework_answer("save"), state="disabled"
        )
        self.homework_save_button.pack(side="right", padx=(8, 0))
        self.homework_dry_button = ttk.Button(
            actions, text="解析自检", command=lambda: self.homework_answer("dry"), state="disabled"
        )
        self.homework_dry_button.pack(side="right")
        ttk.Label(
            actions,
            text="答题结果请人工复核",
            style="Help.TLabel",
        ).pack(side="left", padx=(6, 12))
        ttk.Button(actions, text="使用须知", command=lambda: self.tabs.select(self.about_tab)).pack(side="left")

        panes = ttk.PanedWindow(parent, orient="vertical")
        panes.pack(fill="both", expand=True)

        list_panel = self._panel(
            panes, "作业列表", "解析自检不写入答卷；覆盖率不代表正确率。", tone="Mint"
        )
        panes.add(list_panel, weight=3)
        columns = ("course", "title", "deadline", "status")
        tree_holder = ttk.Frame(list_panel, style="Panel.TFrame")
        tree_holder.pack(fill="both", expand=True)
        self.homework_tree = ttk.Treeview(
            tree_holder, columns=columns, show="headings", height=8, selectmode="extended"
        )
        self.homework_tree.tag_configure("alternate", background="#f6faf7")
        for column, title, width, anchor in (
            ("course", "课程", 150, "w"),
            ("title", "作业", 250, "w"),
            ("deadline", "截止时间", 130, "w"),
            ("status", "状态", 70, "center"),
        ):
            self.homework_tree.heading(column, text=title)
            self.homework_tree.column(column, width=width, minwidth=60, anchor=anchor)
        tree_scroll = ttk.Scrollbar(tree_holder, orient="vertical", command=self.homework_tree.yview)
        tree_scroll_x = ttk.Scrollbar(tree_holder, orient="horizontal", command=self.homework_tree.xview)
        self.homework_tree.configure(yscrollcommand=tree_scroll.set, xscrollcommand=tree_scroll_x.set)
        self.homework_tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll.grid(row=0, column=1, sticky="ns")
        tree_scroll_x.grid(row=1, column=0, sticky="ew")
        tree_holder.rowconfigure(0, weight=1)
        tree_holder.columnconfigure(0, weight=1)

        log_panel = self._panel(
            panes, "作业输出", "题库作答、覆盖率与提交结果；默认只保存，确认后再提交。", tone="Sky"
        )
        panes.add(log_panel, weight=2)
        self.homework_log_text = tk.Text(
            log_panel, wrap="word", state="disabled", bg=CONSOLE, fg="#e6f2ed",
            selectbackground="#365f63", selectforeground=WHITE,
            insertbackground=WHITE, relief="flat", padx=12, pady=10,
            highlightthickness=1, highlightbackground=CONSOLE, highlightcolor="#86cbb0",
            font=("Cascadia Mono", 10), height=9,
        )
        log_scroll = ttk.Scrollbar(log_panel, orient="vertical", command=self.homework_log_text.yview)
        self.homework_log_text.configure(yscrollcommand=log_scroll.set)
        self.homework_log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def _build_about_tab(self, parent):
        body = self._scroll_body(parent)
        development = self._panel(body, "开发信息", f"学习通单人助手 · v{project_info.VERSION} · Build {project_info.BUILD_NUMBER}", tone="Sky")
        development.pack(fill="x", pady=(0, 14))
        for label, value in (
            ("项目开发与维护", f"{project_info.MAINTAINER} 与项目贡献者"),
            ("原始项目", "Samueli924/chaoxing"),
            ("开发技术", "Python · Flask（Web） · Tkinter（Windows）"),
            ("开源协议", "GPL-3.0"),
        ):
            row = ttk.Frame(development, style="Panel.TFrame")
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, width=18, style="Panel.TLabel").pack(side="left")
            ttk.Label(row, text=value, style="Panel.TLabel").pack(side="left")
        links = ttk.Frame(development, style="Panel.TFrame")
        links.pack(fill="x", pady=(8, 0))
        for label, url in (
            ("源代码", project_info.REPOSITORY),
            ("原始项目", project_info.UPSTREAM),
            ("版本发布", project_info.REPOSITORY + "/releases"),
            ("问题反馈", project_info.REPOSITORY + "/issues"),
        ):
            ttk.Button(links, text=label, command=lambda target=url: webbrowser.open(target)).pack(side="left", padx=(0, 8))
        update = ttk.Frame(development, style="Panel.TFrame")
        update.pack(fill="x", pady=(10, 0))
        self.update_button = ttk.Button(update, text="检查更新", command=self._check_update)
        self.update_button.pack(side="left")
        if solo_update.supported():
            self.update_download_button = ttk.Button(update, text="仅下载", command=lambda: self._check_update(download_only=True))
            self.update_download_button.pack(side="left", padx=(8, 0))
        self.update_label = ttk.Label(development, style="Panel.TLabel", wraplength=600, justify="left")
        self.update_label.pack(fill="x", pady=(4, 0))
        notices = self._panel(body, "使用须知与免责说明", tone="Peach")
        notices.pack(fill="x")
        for text in project_info.USAGE_NOTICES:
            label = ttk.Label(notices, text=text, style="Panel.TLabel", wraplength=670, justify="left")
            label.pack(fill="x", pady=(4, 8))
            label.bind("<Configure>", lambda event: event.widget.configure(wraplength=max(260, event.width - 4)))

    def _startup_updates(self):
        try:
            notice = solo_update.startup_notice(sys.executable, "v" + project_info.VERSION,
                                               project_info.BUILD_NUMBER)
            if notice.get("recovery_required"):
                messagebox.showwarning("需要手动恢复", "自动恢复未完成。请保留程序目录中的更新备份，关闭程序后手动安装。", parent=self.root)
                return
            if notice.get("error"):
                messagebox.showwarning("更新未完成", "已保留或恢复旧版本。", parent=self.root)
            elif notice:
                self._show_release_notes(notice)
        except OSError:
            pass
        self.root.after(3000, lambda: solo_update.cleanup(sys.executable))
        self._check_update(automatic=True)
        self.root.after(6 * 60 * 60 * 1000, self._periodic_update)

    def _periodic_update(self):
        self._check_update(automatic=True)
        self.root.after(6 * 60 * 60 * 1000, self._periodic_update)

    def _show_release_notes(self, notice):
        dialog = tk.Toplevel(self.root)
        dialog.title("更新日志")
        dialog.transient(self.root)
        dialog.geometry("640x480")
        body = ttk.Frame(dialog, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"{notice['tag']} · Build {notice['build']}").pack(anchor="w")
        content = ttk.Frame(body)
        content.pack(fill="both", expand=True, pady=(12, 10))
        text = tk.Text(content, wrap="word", padx=10, pady=8, relief="flat")
        scrollbar = ttk.Scrollbar(content, command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        text.insert("1.0", notice.get("notes") or "此版本没有填写发布说明。")
        text.configure(state="disabled")
        ttk.Button(body, text="关闭", command=dialog.destroy).pack(anchor="e")

    def _check_update(self, automatic=False, download_only=False):
        if self.update_busy:
            return
        self.update_busy = True
        self.update_button.configure(state="disabled")
        self.update_label.configure(text="正在检查…")

        def check():
            try:
                state = "automatic" if automatic else "download" if download_only else "checked"
                self.update_results.put((state, check_update("windows")))
            except UpdateError as exc:
                self.update_results.put(("silent" if automatic else "error", str(exc)))

        threading.Thread(target=check, daemon=True).start()

    def _update_finished(self, state, value):
        self.update_busy = False
        self.update_button.configure(state="normal")
        if state == "staged":
            try:
                solo_update.launch_helper(value)
            except OSError:
                self._release_run("update")
                self.update_label.configure(text="无法启动更新程序，旧版未替换。")
                solo_update.discard(value)
                return
            self.close()
            return
        if state not in {"checked", "automatic", "download"}:
            self._release_run("update")
            self.update_label.configure(text="" if state == "silent" else value)
            return
        asset = value
        if not asset.available:
            self.update_label.configure(text="当前已是最新构建。")
            return
        self.update_label.configure(text=f"可更新至 {asset.tag} · Build {asset.build}")
        if solo_update.supported() and state != "download":
            key = (asset.tag, asset.build)
            if state == "automatic" and self.update_prompted == key:
                return
            if self.run_active or self.course_fetch_pending or self.ai_check_pending:
                if state != "automatic":
                    messagebox.showinfo("无法更新", "请等待当前任务或检查结束，再安装更新。", parent=self.root)
                else:
                    self.root.after(60000, lambda: self._check_update(automatic=True))
                return
            self.update_prompted = key
            if not messagebox.askyesno("发现新版本",
                                        f"{asset.tag} · Build {asset.build}\n\n立即安装并重新启动？",
                                        parent=self.root):
                return
            if not self._claim_run("update"):
                return
            self.update_busy = True
            self.update_button.configure(state="disabled")
            self.update_label.configure(text="正在下载并校验…")

            def stage():
                try:
                    self.update_results.put(("staged", solo_update.stage(asset)))
                except (OSError, UpdateError):
                    self.update_results.put(("error", "更新下载或暂存失败，旧版未替换。"))

            threading.Thread(target=stage, daemon=True).start()
            return
        target = filedialog.asksaveasfilename(
            parent=self.root, title="下载更新包", defaultextension=".exe",
            initialfile=f"ChaoxingSolo-{asset.tag}-build{asset.build}.exe",
            filetypes=[("Windows 程序", "*.exe")],
        )
        if not target:
            return
        target = Path(target).resolve()
        if target == Path(sys.executable).resolve():
            self.update_label.configure(text="不能覆盖当前运行中的程序，请选择其他位置。")
            return
        self.update_button.configure(state="disabled")
        self.update_busy = True
        self.update_label.configure(text="正在下载并校验…")

        def download():
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w+b", dir=target.parent, delete=False) as output:
                    temporary = output.name
                    route = download_update(asset, output)
                os.replace(temporary, target)
                self.update_results.put(("done", f"校验通过（{route}）：{target}"))
            except (OSError, UpdateError):
                self.update_results.put(("error", "无法下载、校验或保存更新包，请重试。"))
            finally:
                clear_result(temporary)

        threading.Thread(target=download, daemon=True).start()

    # ---- 作业答题：列表 / 作答 / 结果 ----
    def _update_homework_mode(self, *_args):
        """状态条实时显示「提交：开/关」，减少对默认行为的误解。"""
        if not hasattr(self, "homework_mode_var"):
            return
        if not self._homework_enabled():
            self.homework_mode_var.set("已暂停（只读）")
            return
        variable = self.values.get("homework_submit")
        enabled = bool(variable.get()) if variable is not None else False
        self.homework_mode_var.set("提交：开" if enabled else "提交：关（默认只保存）")

    def _homework_enabled(self):
        variable = self.values.get("homework_enabled")
        return True if variable is None else bool(variable.get())

    def _homework_busy(self, busy, text=None, state="running"):
        if text:
            self.homework_status_var.set(text)
            self.homework_status_label.configure(style=f"{state}.Status.TLabel")
        self.homework_refresh_button.configure(state="disabled" if busy else "normal")
        has_items = bool(self.homework_items) and self._homework_enabled()
        for button in (self.homework_dry_button, self.homework_save_button, self.homework_submit_button):
            button.configure(state="disabled" if busy or not has_items else "normal")

    def _homework_append(self, line):
        line = normalize_log(line).strip()
        if not line:
            return
        self.homework_log_text.configure(state="normal")
        self.homework_log_text.insert("end", line + "\n")
        line_count = int(self.homework_log_text.index("end-1c").split(".")[0])
        if line_count > 800:
            self.homework_log_text.delete("1.0", f"{line_count - 800}.0")
        self.homework_log_text.see("end")
        self.homework_log_text.configure(state="disabled")

    def homework_refresh(self):
        if self.homework_process is not None:
            return
        # 与课程任务共用运行位：先占位再起线程，线程里的 homework_process 挡不住空档
        if not self._claim_run("homework"):
            return
        try:
            self.save_config(show_message=False, validate_ai=False)
        except (OSError, ValueError) as exc:
            self._release_run("homework")
            messagebox.showerror("保存失败", str(exc))
            return
        self._homework_busy(True, "正在登录并拉取作业…", "running")
        self._homework_append("—— 拉取作业列表 ——")
        result_path = self.app_dir / f".homework-{uuid.uuid4().hex}.json"
        command = worker_command("--solo-homework", self.config_path)
        command.extend(["list", "--output", str(result_path)])
        threading.Thread(
            target=self._homework_worker,
            args=(command, result_path, "list", 300),
            daemon=True,
        ).start()

    def homework_answer(self, mode):
        if self.homework_process is not None:
            return
        if not self._homework_enabled():
            messagebox.showinfo(
                "作业答题已暂停",
                "请先在「单人配置 → 作业自动答题」勾选「启用作业答题」，保存后再作答。",
            )
            return
        selection = list(self.homework_tree.selection())
        if not selection:
            messagebox.showinfo("未选择作业", "请先在作业列表中勾选要处理的作业。")
            return
        if not self._claim_run("homework"):
            return
        if mode == "submit" and not messagebox.askyesno(
            "确认提交所选作业", project_info.SUBMIT_WARNING, default=messagebox.NO
        ):
            self._release_run("homework")
            return
        try:
            self.save_config(show_message=False, validate_ai=False)
        except (OSError, ValueError) as exc:
            self._release_run("homework")
            messagebox.showerror("保存失败", str(exc))
            return

        labels = {"dry": "解析自检", "save": "仅保存", "submit": "直接提交"}
        self._homework_busy(True, f"正在{labels.get(mode, '处理')}…", "running")
        self._homework_append(f"—— {labels.get(mode, mode)}：{len(selection)} 份作业 ——")
        result_path = self.app_dir / f".homework-{uuid.uuid4().hex}.json"
        command = worker_command("--solo-homework", self.config_path)
        command.extend(["answer", "--output", str(result_path)])
        for work_id in selection:
            command.extend(["--work-id", str(work_id)])
        if mode == "dry":
            command.append("--dry-run")
        elif mode == "submit":
            command.append("--submit")
        else:
            command.append("--save-only")
        threading.Thread(
            target=self._homework_worker,
            args=(command, result_path, mode, 900),
            daemon=True,
        ).start()

    def _homework_worker(self, command, result_path, kind, timeout):
        process = None
        try:
            with self.worker_lock:
                if self.closed.is_set():
                    # 窗口已关闭：不启动子进程，但必须归还运行位
                    self.run_owner = None
                    self.run_active = False
                    return
                process = subprocess.Popen(
                    command, cwd=self.app_dir, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=self._worker_env(),
                )
                self.homework_process = process
            code = process.wait(timeout=timeout)
            payload = {}
            if result_path.exists():
                try:
                    payload = json.loads(result_path.read_text(encoding="utf-8"))
                except ValueError:
                    payload = {}
            if not isinstance(payload, dict):
                payload = {}
            self.homework_results.put((kind, code, payload))
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            if process is not None:
                terminate_worker(process)
            self.homework_results.put((kind, 1, {"ok": False, "error": str(exc)}))
        except Exception as exc:  # noqa: BLE001 - 任何异常都要把结果回传，否则运行位不归还
            if process is not None:
                terminate_worker(process)
            self.homework_results.put(
                (kind, 1, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            )
        finally:
            with self.worker_lock:
                self.homework_process = None
            try:
                result_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _show_homework_result(self, kind, code, payload):
        # 任务结束（成功/失败/启动失败）都从队列回到这里，统一归还运行位
        self.homework_process = None
        self._release_run("homework")
        payload = payload or {}
        ok = bool(payload.get("ok"))
        error = payload.get("error") or ""
        if kind == "list":
            items = payload.get("items") or []
            self.homework_items = [item for item in items if isinstance(item, dict)]
            for iid in self.homework_tree.get_children():
                self.homework_tree.delete(iid)
            for index, item in enumerate(self.homework_items):
                work_id = str(item.get("work_id", ""))
                if not work_id:
                    continue
                tags = ("alternate",) if index % 2 else ()
                self.homework_tree.insert(
                    "", "end", iid=work_id, tags=tags,
                    values=(
                        item.get("course_name") or item.get("course_id") or "—",
                        item.get("title") or "(未命名作业)",
                        item.get("deadline") or "—",
                        item.get("status") or ("未交" if item.get("undone") else "已交"),
                    ),
                )
            self._homework_busy(False)
            if ok:
                self.homework_status_var.set(f"已拉取 {len(self.homework_items)} 份作业")
                self.homework_status_label.configure(style="success.Status.TLabel")
                self._homework_append(f"共 {len(self.homework_items)} 份作业")
            else:
                self.homework_status_var.set("拉取失败")
                self.homework_status_label.configure(style="failed.Status.TLabel")
                self._homework_append(f"拉取失败：{error or '请检查登录配置与网络'}")
            return

        self._homework_busy(False)
        results = payload.get("results") or []
        for item in results:
            if not isinstance(item, dict):
                continue
            rate = item.get("cover_rate")
            rate_text = f"{rate * 100:.0f}%" if isinstance(rate, (int, float)) else "—"
            mode_text = "已提交" if item.get("py_flag") == "" else "仅保存"
            head = "✓" if item.get("ok") else "✗"
            self._homework_append(
                f"{head} {item.get('title') or item.get('work_id')} · "
                f"命中 {item.get('hit', 0)}/{item.get('total', 0)} · 覆盖率 {rate_text} · "
                f"{mode_text}{' · ' + item.get('error', '') if item.get('error') else ''}"
            )
        if ok:
            self.homework_status_var.set(f"完成：{len(results)} 份")
            self.homework_status_label.configure(style="success.Status.TLabel")
        else:
            self.homework_status_var.set("执行失败")
            self.homework_status_label.configure(style="failed.Status.TLabel")
            self._homework_append(f"执行失败：{error or '请查看作业输出'}")

    def _set_status(self, text, state):
        self.status_var.set(text)
        self.status_label.configure(style=f"{state}.Status.TLabel")

    def _build_config_tab(self, parent):
        body = self._scroll_body(parent)
        self._config_footer(parent)

        account = self._panel(body, "登录与课程")
        account.pack(fill="x", pady=(0, 14))
        self._entry(account, "账号", "username")
        self._entry(account, "密码", "password", show="•")
        self._entry(account, "Cookie", "cookies", show="•")
        self._entry(account, "任务 User-Agent（可选）", "user_agent")
        self._course_entry(account)
        self._check(account, "使用 Cookie 登录", "use_cookies")

        behavior = self._panel(body, "运行参数", tone="Sky")
        behavior.pack(fill="x", pady=(0, 14))
        self._entry(behavior, "章节并发数（1–16）", "jobs")
        self._entry(behavior, "播放速度（1.0–2.0）", "speed")
        self._choice(behavior, "视频模式", "video_mode", ("normal", "replay_all"))
        self._check(behavior, "重看已完成音视频并累积完整时长", "force_video_time")
        self.force_note = ttk.Label(
            behavior,
            text="",
            style="Warn.TLabel",
            wraplength=650,
            justify="left",
        )
        self.force_note.pack(fill="x", pady=(2, 4))
        self.values["force_video_time"].trace_add("write", self._update_force_note)
        self._choice(behavior, "未开放任务点处理", "notopen_action", ("retry", "continue"))
        self._entry(behavior, "重试间隔（秒）", "retry_interval")
        self._check(behavior, "增加章节学习次数", "add_learning_count")
        self._entry(behavior, "目标学习次数", "target_count")

        notification = self._panel(body, "完成通知", "任务完成或异常结束时推送到外部服务；留空关闭。", tone="Peach")
        notification.pack(fill="x", pady=(0, 14))
        self._choice(
            notification,
            "通知提供方",
            "notify_provider",
            solo_config.NOTIFICATION_PROVIDERS,
        )
        self._entry(notification, "通知 URL", "notify_url", show="•")
        self._entry(notification, "Telegram Chat ID", "notify_tg_chat_id", show="•")
        self.values["notify_provider"].trace_add("write", self._update_notify_fields)

        homework = self._panel(
            body,
            "作业自动答题（测试）",
            project_info.HOMEWORK_NOTICE,
            tone="Plum",
        )
        homework.pack(fill="x", pady=(0, 14))
        self._check(homework, "启用作业答题", "homework_enabled")
        self._check(homework, "允许覆盖率达标后直接提交", "homework_submit")
        self.values["homework_enabled"].trace_add("write", self._update_homework_mode)
        self.values["homework_submit"].trace_add("write", self._update_homework_mode)
        self._entry(homework, "作业最低覆盖率（0–1）", "homework_cover_rate")
        self._entry(homework, "单次作业数量上限（1–100）", "homework_max_works")
        self._check(homework, "只处理未交作业", "homework_only_undone")
        self._check(homework, "未命中时随机作答", "homework_random_fill")
        self._entry(homework, "每份作业间隔（秒）", "homework_delay")

    def _scroll_body(self, parent):
        viewport = ttk.Frame(parent)
        viewport.pack(fill="both", expand=True)
        canvas = tk.Canvas(viewport, background=PAPER, highlightthickness=0)
        scrollbar = ttk.Scrollbar(viewport, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas)
        body.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        body_window = canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(body_window, width=event.width))
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.scroll_canvases.append(canvas)
        return body

    def _on_mousewheel(self, event):
        for canvas in self.scroll_canvases:
            if canvas.winfo_ismapped():
                widget = self.root.winfo_containing(event.x_root, event.y_root)
                while widget is not None:
                    if widget == canvas:
                        canvas.yview_scroll(-int(event.delta / 120) or (-1 if event.delta > 0 else 1), "units")
                        return "break"
                    widget = getattr(widget, "master", None)

    def _config_footer(self, parent, ai=False):
        actions = ttk.Frame(parent, padding=(0, 12, 0, 0))
        actions.pack(fill="x", side="bottom")
        ttk.Button(actions, text="保存配置", style="Primary.TButton", command=self._save_clicked).pack(side="right")
        if ai:
            self.check_ai_button = ttk.Button(actions, text="测试 AI 连接", command=self.check_ai_connection)
            self.check_ai_button.pack(side="right", padx=(0, 8))
            self.ai_status_var = tk.StringVar(value="未测试")
            self.ai_status_label = ttk.Label(actions, textvariable=self.ai_status_var, style="idle.Status.TLabel")
            self.ai_status_label.pack(side="left")
        else:
            ttk.Label(actions, text="保存后，下次启动任务时生效", style="Hint.TLabel").pack(side="left")
        ttk.Label(
            parent, text=f"配置文件：{self.config_path}", style="Hint.TLabel",
            wraplength=700,
        ).pack(anchor="w", side="bottom", pady=(8, 0))

    def _build_ai_tab(self, parent):
        body = self._scroll_body(parent)
        self._config_footer(parent, ai=True)
        service = self._panel(body, "答题服务", tone="Plum")
        service.pack(fill="x", pady=(0, 14))
        self._choice(service, "答题来源", "service_mode", tuple(ANSWER_MODES.values()))
        self.provider_selectors = {}
        for mode, label in (("bank", "题库提供方"), ("custom", "AI 提供方")):
            row = ttk.Frame(service, style="Panel.TFrame")
            self.provider_selectors[mode] = row
            self._choice(row, label, f"{mode}_provider", ())
        self.provider_frames = {}
        self.provider_host = ttk.Frame(body)
        self.provider_host.pack(fill="x")
        deepseek = self._panel(self.provider_host, "DeepSeek 官方接入", tone="Sky")
        self.provider_frames["deepseek"] = (deepseek, {"deepseek"})
        self._entry(deepseek, "DeepSeek API Key", "deepseek_key", show="•")
        self._build_deepseek_guide(deepseek)
        for provider, title, fields, supports in (
            (
                "AI", "AI 连接配置",
                (("接口基础地址（Endpoint）", "endpoint"), ("API Key", "key"),
                 ("模型 ID", "model"), ("HTTP 代理（可选）", "http_proxy")),
                {"AI"},
            ),
            (
                "SiliconFlow", "SiliconFlow 连接配置",
                (("完整请求地址", "siliconflow_endpoint"),
                 ("API Key", "siliconflow_key"), ("模型 ID", "siliconflow_model")),
                {"SiliconFlow"},
            ),
            (
                "third_party", "第三方题库配置",
                (("题库 Token", "tokens"),),
                {"TikuYanxi", "TikuLike"},
            ),
            ("adapter", "题库适配器", (("适配器 URL", "url"),), {"TikuAdapter"}),
            ("go", "TikuGo 配置", (("TikuGo Token（选填）", "go_authorization"),), {"TikuGo"}),
        ):
            panel = self._panel(self.provider_host, title, tone="Sky")
            self.provider_frames[provider] = (panel, supports)
            for label, key in fields:
                self._entry(
                    panel,
                    label,
                    key,
                    show="•" if key in {"key", "siliconflow_key", "tokens", "go_authorization"} else None,
                )
            if provider == "AI":
                self._check(panel, "AI 图片识别", "ai_vision")
            if provider in CUSTOM_PROVIDERS:
                ttk.Label(panel, text=DEEPSEEK_SETUP["privacy_note"], style="Help.TLabel",
                          wraplength=520).pack(anchor="w", pady=(6, 0))
        options = self._panel(body, "答题与提交", tone="Peach")
        options.pack(fill="x", pady=(0, 14))
        self._check(options, "启动时检查 AI 连接", "check_llm_connection")
        self._check(options, "允许自动提交答案", "submit")
        self._entry(options, "最低覆盖率（0–1）", "cover_rate")
        self._entry(options, "题目查询间隔（秒）", "delay")
        self._entry(options, "API 最小请求间隔（整数秒）", "min_interval_seconds")
        self._entry(options, "判断题“正确”词表", "true_list")
        self._entry(options, "判断题“错误”词表", "false_list")
        self.provider_options = {}
        for key in ("service_mode", "bank_provider", "custom_provider"):
            self.values[key].trace_add("write", self._update_provider)

    def _build_ulearning_tab(self, parent):
        body = self._scroll_body(parent)
        saved = saved_account(self.app_dir)
        account = self._panel(body, "优学院账号", "密码以明文保存在 ucourse_data 目录；仅本机使用。", tone="Peach")
        account.pack(fill="x", pady=(0, 14))
        site_row = ttk.Frame(account, style="Panel.TFrame")
        site_row.pack(fill="x", pady=5)
        ttk.Label(site_row, text="站点", style="Panel.TLabel", width=14, anchor="w").pack(side="left")
        self.ulearning_site = tk.StringVar(value="ulearning")
        site_box = ttk.Combobox(
            site_row, textvariable=self.ulearning_site, state="readonly",
            values=list(SITE_CHOICES), width=22,
        )
        site_box.pack(side="left")
        self.ulearning_site_label = ttk.Label(site_row, text=SITE_CHOICES["ulearning"], style="Help.TLabel")
        self.ulearning_site_label.pack(side="left", padx=(10, 0))
        self.ulearning_site.trace_add(
            "write", lambda *_: self.ulearning_site_label.configure(
                text=SITE_CHOICES.get(self.ulearning_site.get(), ""))
        )
        for label, attr, show in (("账号", "ulearning_user", None), ("密码", "ulearning_password", "•")):
            row = ttk.Frame(account, style="Panel.TFrame")
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, style="Panel.TLabel", width=14, anchor="w").pack(side="left")
            value = tk.StringVar()
            ttk.Entry(row, textvariable=value, show=show).pack(side="left", fill="x", expand=True)
            setattr(self, attr, value)
        # 预填上次保存的优学院账号，避免每次重输
        for key, attr in (("site", self.ulearning_site), ("username", self.ulearning_user),
                          ("password", self.ulearning_password)):
            if saved.get(key):
                attr.set(saved[key])

        tree = self._panel(body, "课件树（课程 / 教材 / 章 / 节 / 页面）",
                           "读取后逐级勾选；不勾选任何行表示全部。选中行按 Delete 可从本次任务中移除。", tone="Mint")
        tree.pack(fill="both", expand=True, pady=(0, 14))
        toolbar = ttk.Frame(tree, style="Panel.TFrame")
        toolbar.pack(fill="x", pady=(0, 8))
        self.ulearning_fetch_button = ttk.Button(toolbar, text="读取课程", command=self.ulearning_fetch_courses)
        self.ulearning_fetch_button.pack(side="left")
        self.ulearning_tree_button = ttk.Button(
            toolbar, text="读取课件树", command=self.ulearning_fetch_tree)
        self.ulearning_tree_button.pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="全选", command=lambda: self._ulearning_select("all")).pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="全不选", command=lambda: self._ulearning_select("none")).pack(side="left", padx=(8, 0))
        ttk.Button(toolbar, text="移除选中", command=self.ulearning_remove_selected).pack(side="left", padx=(8, 0))
        self.ulearning_course_tree = ttk.Treeview(
            tree, columns=("kind", "progress"), show="tree headings", height=13,
        )
        self.ulearning_course_tree.heading("#0", text="课程 / 教材 / 章 / 节 / 页面", anchor="w")
        self.ulearning_course_tree.heading("kind", text="类型", anchor="w")
        self.ulearning_course_tree.heading("progress", text="待完成", anchor="w")
        self.ulearning_course_tree.column("#0", width=430, anchor="w")
        self.ulearning_course_tree.column("kind", width=80, anchor="w")
        self.ulearning_course_tree.column("progress", width=90, anchor="w")
        self.ulearning_course_tree.tag_configure("course", background=MINT)
        tree_scroll = ttk.Scrollbar(tree, orient="vertical", command=self.ulearning_course_tree.yview)
        self.ulearning_course_tree.configure(yscrollcommand=tree_scroll.set)
        self.ulearning_course_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        self.ulearning_course_tree.bind("<Button-1>", self._ulearning_toggle)
        self.ulearning_course_tree.bind("<Delete>", lambda _event: self.ulearning_remove_selected())
        ttk.Label(tree, text="点击行切换勾选，会自动带上它的全部下级；再点一次取消。", style="Help.TLabel").pack(
            anchor="w", pady=(6, 0))

        options = self._panel(body, "运行选项", "只处理未完成页面；全程复用上游心跳与上报协议。", tone="Plum")
        options.pack(fill="x", pady=(0, 14))
        self.ulearning_anti = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            options, text="启用反刷课检测（每个教材先以 0 时长上报，再上报真实学习时长）",
            variable=self.ulearning_anti,
        ).pack(anchor="w")
        ttk.Label(
            options,
            text="开启后会先触发一次平台检测刷新，可能耗时两分钟；是否计入学习时长以平台回执为准。",
            style="Help.TLabel", wraplength=720,
        ).pack(anchor="w", pady=(4, 0))
        self.ulearning_full = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="全刷模式（不清理已完成页面）", variable=self.ulearning_full).pack(
            anchor="w", pady=(8, 0))
        ttk.Label(
            options,
            text="题目答案优先取平台参考答案；平台没有答案时，用「AI 答题」页已配置的题库或 AI 补答。"
                 "单选、多选需要题干里带 A/B/C/D 选项文本，否则会跳过该题。",
            style="Help.TLabel", wraplength=720, justify="left",
        ).pack(anchor="w", pady=(8, 0))
        ttk.Label(
            options, textvariable=self._ulearning_ai_hint(), style="Help.TLabel", wraplength=720,
        ).pack(anchor="w", pady=(2, 0))

        timing = self._panel(body, "学习时长与冷却", "文档、题目、纯文本分别设定上报时长区间（秒）；冷却作用于每节之间。", tone="Peach")
        timing.pack(fill="x", pady=(0, 14))
        self.ulearning_study = {}
        defaults = {"document": ("文档", 180, 360), "question": ("题目", 180, 360), "content": ("纯文本", 180, 360)}
        for kind, (label, low, high) in defaults.items():
            row = ttk.Frame(timing, style="Panel.TFrame")
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=f"{label}时长", style="Panel.TLabel", width=14, anchor="w").pack(side="left")
            low_var = tk.StringVar(value=str(low))
            high_var = tk.StringVar(value=str(high))
            ttk.Entry(row, textvariable=low_var, width=8).pack(side="left")
            ttk.Label(row, text=" – ", style="Panel.TLabel").pack(side="left")
            ttk.Entry(row, textvariable=high_var, width=8).pack(side="left")
            ttk.Label(row, text="秒", style="Help.TLabel").pack(side="left", padx=(6, 0))
            self.ulearning_study[kind] = (low_var, high_var)
        sleep_row = ttk.Frame(timing, style="Panel.TFrame")
        sleep_row.pack(fill="x", pady=4)
        ttk.Label(sleep_row, text="小节冷却", style="Panel.TLabel", width=14, anchor="w").pack(side="left")
        self.ulearning_sleep = tk.StringVar(value="1")
        ttk.Entry(sleep_row, textvariable=self.ulearning_sleep, width=8).pack(side="left")
        ttk.Label(sleep_row, text="秒（0–120，每节上报后等待）", style="Help.TLabel").pack(side="left", padx=(6, 0))

        console = self._panel(body, "优学院运行日志", tone="Sky")
        console.pack(fill="both", expand=True)
        self.ulearning_text = tk.Text(
            console, wrap="word", state="disabled", bg=CONSOLE, fg="#e6f2ed", relief="flat",
            padx=12, pady=10, highlightthickness=1, highlightbackground=CONSOLE,
            font=("Cascadia Mono", 10), height=12,
        )
        console_scroll = ttk.Scrollbar(console, orient="vertical", command=self.ulearning_text.yview)
        self.ulearning_text.configure(yscrollcommand=console_scroll.set)
        self.ulearning_text.pack(side="left", fill="both", expand=True)
        console_scroll.pack(side="right", fill="y")

        actions = ttk.Frame(parent, padding=(0, 12, 0, 0))
        actions.pack(fill="x", side="bottom")
        self.ulearning_status = tk.StringVar(value="未开始")
        self.ulearning_status_label = ttk.Label(actions, textvariable=self.ulearning_status, style="idle.Status.TLabel")
        self.ulearning_status_label.pack(side="left")
        self.ulearning_start_button = ttk.Button(
            actions, text="开始刷课", style="Primary.TButton", command=self.ulearning_start)
        self.ulearning_start_button.pack(side="right", padx=(8, 0))
        self.ulearning_stop_button = ttk.Button(
            actions, text="停止", style="Stop.TButton", command=self.ulearning_stop, state="disabled")
        self.ulearning_stop_button.pack(side="right")

    def _ulearning_ai_hint(self):
        """优学院页显示的当前答题来源；读取的是「AI 答题」页已保存的配置。"""
        if not hasattr(self, "_ulearning_ai_var"):
            self._ulearning_ai_var = tk.StringVar(value="")
        self._ulearning_ai_var.set(f"当前答题来源：{self._answer_source_label()}")
        return self._ulearning_ai_var

    def _answer_source_label(self):
        try:
            mode = self._selected_mode()
            config = effective_answer_config(self._tiku_values())
        except (AttributeError, KeyError, TypeError, ValueError):
            return "未配置（仅用平台答案）"
        if mode == "deepseek":
            return "DeepSeek" if config.get("key") else "DeepSeek（未填 Key，仅用平台答案）"
        if mode == "custom":
            provider = CUSTOM_PROVIDERS.get(self._selected_provider(mode), "")
            return f"其他 AI（{provider}）" if config.get("key") else "其他 AI（未填 Key，仅用平台答案）"
        names = [name for name in provider_names(config.get("provider", "")) if name]
        return f"题库（{', '.join(names)}）" if names else "未配置（仅用平台答案）"

    def _ulearning_log(self, line):
        self.ulearning_text.configure(state="normal")
        self.ulearning_text.insert("end", normalize_log(str(line)).rstrip() + "\n")
        keep = int(self.ulearning_text.index("end-1c").split(".")[0])
        if keep > 2000:
            self.ulearning_text.delete("1.0", f"{keep - 1500}.0")
        self.ulearning_text.see("end")
        self.ulearning_text.configure(state="disabled")

    def _ulearning_selection(self):
        """返回 (课程, 教材, 节, 页面) 四层勾选；空集合表示该层不过滤。"""
        buckets = {"c": set(), "t": set(), "h": set(), "s": set(), "p": set()}
        for item in self._ulearning_checked:
            kind = self._ulearning_kinds.get(item, "")
            prefix = {"course": "c", "textbook": "t", "chapter": "h", "section": "s", "page": "p"}.get(kind)
            if not prefix:
                continue
            raw = str(item)[1:] if str(item)[:1].isalpha() else str(item)
            if raw.isdigit():
                buckets[prefix].add(int(raw))
        # 章本身不参与过滤: 勾章时其下的节与页已被一并勾选
        return buckets["c"], buckets["t"], buckets["s"], buckets["p"]

    def ulearning_remove_selected(self):
        """把选中的行（含整棵子树）从树里移除, 本次任务不再包含。"""
        tree = self.ulearning_course_tree
        rows = tree.selection()
        if not rows:
            messagebox.showinfo("移除节点", "请先在课件树里选中要移除的行。")
            return
        removed = 0
        for row in rows:
            if not tree.exists(row):
                continue

            def drop(parent):
                nonlocal removed
                for child in tree.get_children(parent):
                    drop(child)
                self._ulearning_checked.discard(parent)
                self._ulearning_names.pop(parent, None)
                self._ulearning_kinds.pop(parent, None)
                removed += 1

            drop(row)
            tree.delete(row)
        self._ulearning_log(f"[优学院] 已从本次任务移除 {removed} 个节点")

    def _ulearning_toggle(self, event):
        tree = self.ulearning_course_tree
        row = tree.identify_row(event.y)
        if not row:
            return
        # 勾选/取消都作用到整棵子树, 避免只勾了课程却漏掉下面的章和节
        items = []
        def collect(node):
            items.append(node)
            for child in tree.get_children(node):
                collect(child)
        collect(row)
        marking = row not in self._ulearning_checked
        for item in items:
            if marking:
                self._ulearning_checked.add(item)
                tree.item(item, text=f"[✓] {self._ulearning_names[item]}")
            else:
                self._ulearning_checked.discard(item)
                tree.item(item, text=f"[ ] {self._ulearning_names[item]}")

    def _ulearning_select(self, mode):
        tree = self.ulearning_course_tree
        self._ulearning_checked.clear()
        if mode == "all":
            def mark_all(node):
                for child in tree.get_children(node):
                    self._ulearning_checked.add(child)
                    mark_all(child)
            mark_all("")
        for item in self._ulearning_names:
            if tree.exists(item):
                mark = "✓" if item in self._ulearning_checked else " "
                tree.item(item, text=f"[{mark}] {self._ulearning_names[item]}")

    def _ulearning_payload(self):
        return {
            "site": self.ulearning_site.get(),
            "username": self.ulearning_user.get().strip(),
            "password": self.ulearning_password.get(),
        }

    def _ulearning_study_payload(self):
        """把界面里的时长/冷却收成 dict; 非法输入直接报错, 不静默发送。"""
        study = {}
        names = {"document": "文档", "question": "题目", "content": "纯文本"}
        for kind, (low_var, high_var) in self.ulearning_study.items():
            try:
                low = int(low_var.get())
                high = int(high_var.get())
            except ValueError:
                raise ValueError(f"{names[kind]}时长请填写整数秒。") from None
            if low < 0 or high < low:
                raise ValueError(f"{names[kind]}时长需满足 0 ≤ 最小值 ≤ 最大值。")
            if high > 3600:
                raise ValueError(f"{names[kind]}时长上限为 3600 秒。")
            study[kind] = {"min": low, "max": high}
        try:
            sleep = float(self.ulearning_sleep.get())
        except ValueError:
            raise ValueError("小节冷却请填写数字秒。") from None
        if not 0 <= sleep <= 120:
            raise ValueError("小节冷却需在 0 到 120 秒之间。")
        study["sleep"] = sleep
        return study

    def ulearning_fetch_courses(self):
        if self.ulearning_pending or self.ulearning_process is not None:
            return
        payload = self._ulearning_payload()
        if not payload["username"] or not payload["password"]:
            messagebox.showerror("缺少优学院账号", "请填写优学院账号和密码。")
            return
        self.ulearning_pending = True
        self.ulearning_fetch_button.configure(state="disabled")
        self.ulearning_start_button.configure(state="disabled")
        self.ulearning_status.set("正在登录优学院…")
        self.ulearning_status_label.configure(style="running.Status.TLabel")
        threading.Thread(
            target=self._ulearning_worker, args=("courses", {**payload}), daemon=True).start()

    def ulearning_fetch_tree(self):
        """读取五层课件树：课程 → 教材 → 章 → 节 → 页面。"""
        if self.ulearning_pending or self.ulearning_process is not None:
            return
        payload = self._ulearning_payload()
        if not payload["username"] or not payload["password"]:
            messagebox.showerror("缺少优学院账号", "请填写优学院账号和密码。")
            return
        courses, textbooks, _sections, _pages = self._ulearning_selection()
        payload.update(courseIds=sorted(courses), textbookIds=sorted(textbooks))
        self.ulearning_pending = True
        self.ulearning_fetch_button.configure(state="disabled")
        self.ulearning_tree_button.configure(state="disabled")
        self.ulearning_start_button.configure(state="disabled")
        self.ulearning_status.set("正在解析课件树…")
        self.ulearning_status_label.configure(style="running.Status.TLabel")
        self._ulearning_log("[优学院] 开始读取课件树")
        threading.Thread(target=self._ulearning_worker, args=("tree", payload), daemon=True).start()

    def ulearning_start(self):
        if self.ulearning_pending or self.ulearning_process is not None:
            return
        payload = self._ulearning_payload()
        if not payload["username"] or not payload["password"]:
            messagebox.showerror("缺少优学院账号", "请填写优学院账号和密码。")
            return
        courses, textbooks, sections, pages = self._ulearning_selection()
        try:
            study = self._ulearning_study_payload()
        except ValueError as exc:
            messagebox.showerror("时长设置有误", str(exc))
            return
        payload.update(
            courseIds=sorted(courses), textbookIds=sorted(textbooks),
            sectionIds=sorted(sections), pageIds=sorted(pages),
            antiDetection=bool(self.ulearning_anti.get()), fullRun=bool(self.ulearning_full.get()),
            study=study,
        )
        self.ulearning_status.set("正在准备课件…")
        self.ulearning_status_label.configure(style="running.Status.TLabel")
        self.ulearning_start_button.configure(state="disabled")
        self.ulearning_stop_button.configure(state="normal")
        self._ulearning_log(
            f"[优学院] 开始；课程 {sorted(courses) or '全部'}，教材 {sorted(textbooks) or '全部'}，"
            f"节 {len(sections) or '全部'}，页面 {len(pages) or '全部'}"
        )
        threading.Thread(target=self._ulearning_worker, args=("run", payload), daemon=True).start()

    def ulearning_stop(self):
        terminate_worker(self.ulearning_process)
        self.ulearning_status.set("已停止")
        self.ulearning_status_label.configure(style="stopped.Status.TLabel")

    def _ulearning_worker(self, action, payload):
        self.ulearning_pending = True
        result_path = self.app_dir / f".ulearning-{uuid.uuid4().hex}.json"
        payload_path = self.app_dir / f".ulearning-{uuid.uuid4().hex}.json.in"
        log_path = payload_path.with_suffix(".log")
        payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        command = worker_command("--solo-ulearning", self.config_path)
        # 窗口化子进程没有控制台，日志必须落到文件，再逐行回读
        command.extend([
            action, "--payload-file", str(payload_path), "--output", str(result_path),
            "--solo-log", str(log_path),
        ])
        process = None
        try:
            env = {**self._worker_env(), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            process = subprocess.Popen(
                command, cwd=self.app_dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env=env,
            )
            self.ulearning_process = process
            code = self._pump_ulearning_log(process, log_path)
            if result_path.exists():
                body = json.loads(result_path.read_text(encoding="utf-8"))
            else:
                body = {"ok": False, "error": "优学院子进程未返回结果，请查看上方日志。"}
            self.ulearning_results.put((action, code, body))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.ulearning_results.put((action, 1, {"ok": False, "error": str(exc)}))
        finally:
            self.ulearning_process = None
            for path in (result_path, payload_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _pump_ulearning_log(self, process, log_path):
        """跟随子进程日志文件，直到进程退出且文件读尽。"""
        stream = None
        try:
            while True:
                if stream is None and log_path.exists():
                    try:
                        stream = log_path.open("r", encoding="utf-8", errors="replace")
                    except OSError:
                        stream = None
                if stream is not None:
                    for line in stream.readlines():
                        self.ulearning_results.put(("log", line))
                code = process.poll()
                if code is not None:
                    if stream is not None:
                        for line in stream.readlines():
                            self.ulearning_results.put(("log", line))
                    return code
                time.sleep(0.2)
        finally:
            if stream is not None:
                stream.close()
            try:
                log_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _show_ulearning_result(self, *message):
        if message[0] == "log":
            self._ulearning_log(message[1])
            return
        action, code, body = message
        self.ulearning_pending = False
        self.ulearning_fetch_button.configure(state="normal")
        self.ulearning_tree_button.configure(state="normal")
        self.ulearning_start_button.configure(state="normal")
        self.ulearning_stop_button.configure(state="disabled")
        ok = isinstance(body, dict) and body.get("ok")
        if action == "courses":
            if not ok:
                self.ulearning_status.set("读取课程失败")
                self.ulearning_status_label.configure(style="failed.Status.TLabel")
                messagebox.showerror("读取优学院课程失败", str((body or {}).get("error", "未知错误"))[:1800])
                return
            self._ulearning_show_courses(body["result"].get("courses", []))
            self.ulearning_status.set(f"已读取 {len(self.ulearning_courses)} 门课程")
            self.ulearning_status_label.configure(style="success.Status.TLabel")
            return
        if action == "tree":
            if not ok:
                self.ulearning_status.set("读取课件树失败")
                self.ulearning_status_label.configure(style="failed.Status.TLabel")
                messagebox.showerror("读取课件树失败", str((body or {}).get("error", "未知错误"))[:1800])
                return
            self._ulearning_show_tree(body["result"].get("courses", []))
            self.ulearning_status.set("课件树已读取")
            self.ulearning_status_label.configure(style="success.Status.TLabel")
            return
        if ok:
            self.ulearning_status.set("刷课流程已结束")
            self.ulearning_status_label.configure(style="success.Status.TLabel")
        else:
            self.ulearning_status.set("刷课失败，请查看日志")
            self.ulearning_status_label.configure(style="failed.Status.TLabel")
            self._ulearning_log((body or {}).get("error", "未知错误"))

    def _ulearning_show_courses(self, courses):
        tree = self.ulearning_course_tree
        tree.delete(*tree.get_children(""))
        self._ulearning_checked = set()
        self._ulearning_names = {}
        self._ulearning_kinds = {}
        self.ulearning_courses = courses or []
        for course in self.ulearning_courses:
            course_id = f"c{course.get('courseId')}"
            name = f"{course.get('name', '未命名')} · {course.get('teacherName', '')}"
            self._ulearning_names[course_id] = name
            self._ulearning_kinds[course_id] = "course"
            tree.insert(
                "", "end", iid=course_id, text=f"[ ] {name}", values=("课程", f"{course.get('learnProgress', 0)}%"),
                tags=("course",), open=True,
            )
            for textbook in course.get("textbooks") or []:
                textbook_id = f"t{textbook.get('textbookId')}"
                textbook_name = textbook.get("name", "未命名教材")
                self._ulearning_names[textbook_id] = textbook_name
                self._ulearning_kinds[textbook_id] = "textbook"
                tree.insert(
                    course_id, "end", iid=textbook_id, text=f"[ ] {textbook_name}",
                    values=("教材", "-"),
                )

    PAGE_KINDS = {5: "文档/文本", 6: "视频", 7: "题目"}

    def _ulearning_show_tree(self, courses):
        """渲染五层课件树: 课程 → 教材 → 章 → 节 → 页面。"""
        tree = self.ulearning_course_tree
        tree.delete(*tree.get_children(""))
        self._ulearning_checked = set()
        self._ulearning_names = {}
        self._ulearning_kinds = {}
        self.ulearning_courses = courses or []
        for course in self.ulearning_courses:
            course_id = f"c{course.get('id')}"
            self._ulearning_names[course_id] = course.get("name", "未命名课程")
            self._ulearning_kinds[course_id] = "course"
            tree.insert(
                "", "end", iid=course_id, text=f"[ ] {course.get('name', '未命名课程')}",
                values=("课程", course.get("pending", 0)), tags=("course",), open=False,
            )
            for textbook in course.get("textbooks") or []:
                textbook_id = f"t{textbook.get('id')}"
                self._ulearning_names[textbook_id] = textbook.get("name", "未命名教材")
                self._ulearning_kinds[textbook_id] = "textbook"
                tree.insert(
                    course_id, "end", iid=textbook_id, text=f"[ ] {textbook.get('name', '未命名教材')}",
                    values=("教材", textbook.get("pending", 0)), open=False,
                )
                for chapter in textbook.get("chapters") or []:
                    chapter_id = f"h{chapter.get('id')}"
                    self._ulearning_names[chapter_id] = chapter.get("name", "未命名章")
                    self._ulearning_kinds[chapter_id] = "chapter"
                    tree.insert(
                        textbook_id, "end", iid=chapter_id,
                        text=f"[ ] {chapter.get('name', '未命名章')}",
                        values=("章", chapter.get("pending", 0)), open=False,
                    )
                    for section in chapter.get("sections") or []:
                        section_id = f"s{section.get('id')}"
                        self._ulearning_names[section_id] = section.get("name", "未命名节")
                        self._ulearning_kinds[section_id] = "section"
                        tree.insert(
                            chapter_id, "end", iid=section_id,
                            text=f"[ ] {section.get('name', '未命名节')}",
                            values=("节", section.get("pending", 0)), open=False,
                        )
                        for page in section.get("pages") or []:
                            page_id = f"p{page.get('id')}"
                            label = f"{page.get('name', '未命名页面')}"
                            if page.get("complete"):
                                label += "（已完成）"
                            self._ulearning_names[page_id] = label
                            self._ulearning_kinds[page_id] = "page"
                            tree.insert(
                                section_id, "end", iid=page_id, text=f"[ ] {label}",
                                values=(self.PAGE_KINDS.get(page.get("type"), "其他"), "-"),
                            )
    def _build_deepseek_guide(self, parent):
        guide = ttk.Frame(parent, style="Panel.TFrame")
        guide.pack(fill="x", pady=(0, 8))
        notice = ttk.Label(guide, text=DEEPSEEK_SETUP["vision_note"] + "\n" + DEEPSEEK_SETUP["privacy_note"],
                           style="Help.TLabel", justify="left", wraplength=600)
        notice.pack(fill="x", pady=(0, 8))
        notice.bind("<Configure>", lambda event: notice.configure(wraplength=max(180, event.width - 8)))
        actions = ttk.Frame(guide, style="Panel.TFrame")
        actions.pack(fill="x")
        ttk.Button(actions, text="注册、充值与接入教程", command=self._open_deepseek_guide).pack(side="left")

    def _open_deepseek_guide(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("DeepSeek 注册、充值与接入")
        dialog.transient(self.root)
        panel = self._panel(dialog, "DeepSeek 接入教程", tone="Sky")
        panel.pack(fill="both", expand=True)
        for number, (title, text, target) in enumerate(DEEPSEEK_SETUP["steps"], 1):
            ttk.Label(panel, text=f"{number}. {title}", style="Panel.TLabel").pack(anchor="w", pady=(8, 2))
            ttk.Label(panel, text=text, style="Help.TLabel", wraplength=440).pack(anchor="w")
            if target:
                url = DEEPSEEK_SETUP[target]
                ttk.Button(panel, text=f"打开{title}页面", command=lambda href=url: webbrowser.open(href)).pack(
                    anchor="w", pady=(2, 0))
        ttk.Label(
            panel, text=f"{DEEPSEEK_SETUP['endpoint']}  ·  {DEEPSEEK_SETUP['model']}\n"
                        "「测试 AI 连接」只验证文字。测试图片请使用作业的「解析自检」。",
            style="Help.TLabel", wraplength=440,
        ).pack(anchor="w", pady=(4, 12))
        ttk.Button(panel, text="官方模型与计费说明", command=lambda: webbrowser.open(DEEPSEEK_SETUP["models"])).pack(side="left")
        ttk.Button(panel, text="关闭", command=dialog.destroy).pack(side="right")
        dialog.bind("<Escape>", lambda _event: dialog.destroy())

    def _selected_mode(self):
        label = self.values["service_mode"].get()
        return next((mode for mode, text in ANSWER_MODES.items() if text == label), "bank")

    def _selected_provider(self, mode):
        if mode == "deepseek":
            return "deepseek"
        label = self.values[f"{mode}_provider"].get()
        return self.provider_options.get(mode, {}).get(label, "")

    def _load_answer_selection(self, config):
        self.stored_answer_selection = {key: config.get(key, "") for key in ("provider", "service_mode")}
        for mode in self.provider_selectors:
            options, provider = provider_choices(config, mode)
            self.provider_options[mode] = {label: key for key, label in options.items()}
            widget = f"{mode}_provider"
            self.widgets[widget].configure(values=tuple(options.values()))
            self.values[widget].set(options[provider])
        self.values["service_mode"].set(ANSWER_MODES[answer_mode(config)])

    def _update_provider(self, *_args):
        mode = self._selected_mode()
        providers = set(provider_names(self._selected_provider(mode)))
        self._refresh_ulearning_hint()
        for key, row in self.provider_selectors.items():
            if key == mode:
                row.pack(fill="x")
            else:
                row.pack_forget()
        for panel, supports in self.provider_frames.values():
            if providers & supports:
                panel.pack(fill="x", pady=(0, 14))
            else:
                panel.pack_forget()

    def _update_notify_fields(self, *_args):
        telegram = self.values["notify_provider"].get() == "Telegram"
        self.widgets["notify_tg_chat_id"].configure(state="normal" if telegram else "disabled")

    def _update_force_note(self, *_args):
        enabled = self.values["force_video_time"].get()
        self.force_note.configure(
            text=(
                "已启用：已看完的音视频也会从 0 秒重看，normal 续播被覆盖。"
                if enabled else
                "未启用：仅续播未完成视频；已看完的视频不会重看。"
            ),
            foreground="#8a491c" if enabled else MUTED,
        )

    def _help(self, parent, key):
        label = ttk.Label(parent, text=OPTION_HELP[key], style="Help.TLabel", wraplength=650, justify="left")
        label.pack(fill="x", pady=(4, 5))
        label.bind("<Configure>", lambda event: label.configure(wraplength=max(180, event.width - 8)))
        self.help_labels[key] = label

    def _entry(self, parent, label, key, show=None):
        group = ttk.Frame(parent, style="Panel.TFrame")
        group.pack(fill="x", pady=5)
        row = ttk.Frame(group, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text=label, style="Panel.TLabel", width=27, anchor="w").pack(side="left")
        value = tk.StringVar()
        entry = ttk.Entry(row, textvariable=value, show=show)
        entry.pack(side="left", fill="x", expand=True)
        self.values[key] = value
        self.widgets[key] = entry
        self._help(group, key)

    def _course_entry(self, parent):
        group = ttk.Frame(parent, style="Panel.TFrame")
        group.pack(fill="x", pady=5)
        row = ttk.Frame(group, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(
            row, text="课程 ID",
            style="Panel.TLabel", width=27, anchor="w",
        ).pack(side="left")
        value = tk.StringVar()
        entry = ttk.Entry(row, textvariable=value)
        entry.pack(side="left", fill="x", expand=True)
        self.widgets["course_list"] = entry
        self.values["course_list"] = value
        self.fetch_courses_button = ttk.Button(
            row, text="读取课程", command=self.fetch_courses
        )
        self.fetch_courses_button.pack(side="left", padx=(8, 0))
        self._help(group, "course_list")

    def _check(self, parent, label, key):
        row = ttk.Frame(parent, style="Panel.TFrame")
        row.pack(fill="x", pady=(8, 0))
        value = tk.BooleanVar()
        widget = ttk.Checkbutton(row, text=label, variable=value)
        widget.pack(anchor="w")
        self.values[key] = value
        self.widgets[key] = widget
        self._help(row, key)

    def _choice(self, parent, label, key, choices, editable=False):
        group = ttk.Frame(parent, style="Panel.TFrame")
        group.pack(fill="x", pady=5)
        row = ttk.Frame(group, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text=label, style="Panel.TLabel", width=27, anchor="w").pack(side="left")
        value = tk.StringVar()
        widget = ttk.Combobox(
            row, textvariable=value, values=choices,
            state="normal" if editable else "readonly",
        )
        widget.pack(side="left", fill="x", expand=True)
        self.values[key] = value
        self.widgets[key] = widget
        self._help(group, key)

    def _load_config(self):
        try:
            config = solo_config.load(self.config_path)
        except ValueError as exc:
            messagebox.showerror("配置无法读取", str(exc))
            config = {
                section: dict(values)
                for section, values in solo_config.DEFAULTS.items()
            }
        flat = solo_config.to_flat(config)
        for key, value in flat.items():
            if key == "service_mode":
                continue
            target = self.values.get(key)
            if target is None:
                continue
            if isinstance(target, tk.BooleanVar):
                target.set(str(value).lower() == "true")
            else:
                target.set(value)
        self._load_answer_selection(config["tiku"])
        notify = config["notification"]["provider"].strip()
        if notify and notify not in solo_config.NOTIFICATION_PROVIDERS:
            self.widgets["notify_provider"].configure(
                values=(*solo_config.NOTIFICATION_PROVIDERS, notify)
            )
        self.values["notify_provider"].set(notify)
        self._update_provider()
        self._update_notify_fields()
        self._update_force_note()
        self._update_homework_mode()

    def _tiku_values(self):
        values = dict(self.stored_answer_selection)
        for key in TIKU_DEFAULTS:
            if key in self.values and key != "service_mode":
                value = self.values[key].get()
                values[key] = str(value).lower() if key in TIKU_BOOLEANS else value.strip()
        mode = self._selected_mode()
        apply_answer_selection(values, mode, self._selected_provider(mode))
        return values

    def _flat_values(self):
        values = {}
        for key, variable in self.values.items():
            value = variable.get()
            values[key] = str(value).lower() if isinstance(variable, tk.BooleanVar) else str(value).strip()
        values.update(self._tiku_values())
        return values

    def _save_clicked(self):
        try:
            self.save_config()
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法保存配置", str(exc))

    def save_config(self, show_message=True, validate_ai=True):
        config = solo_config.save(
            self.config_path,
            self._flat_values(),
            check=True,
            check_ai=validate_ai,
        )
        self._load_config()
        if show_message:
            messagebox.showinfo("已保存", "配置已保存，下次启动任务时生效。密码与密钥保存在本机明文配置中，请勿分享。")
        return config

    def fetch_courses(self):
        if self.run_owner == "update" or self.course_fetch_pending or self.ai_check_pending:
            return
        username = self.values["username"].get().strip()
        password = self.values["password"].get().strip()
        use_cookies = self.values["use_cookies"].get()
        if not use_cookies and (not username or not password):
            messagebox.showerror("缺少登录信息", "请先填写账号和密码，或启用 Cookie 登录。")
            return
        try:
            self.save_config(show_message=False, validate_ai=False)
        except (OSError, ValueError) as exc:
            messagebox.showerror("保存失败", str(exc))
            return

        self.course_fetch_pending = True
        self.fetch_courses_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.check_ai_button.configure(state="disabled")
        self._set_status("正在登录并读取课程…", "running")
        command = worker_command("--solo-courses", self.config_path)
        result_path = self.app_dir / f".courses-{uuid.uuid4().hex}.json"
        command.extend(["--courses-output", str(result_path)])
        threading.Thread(
            target=self._fetch_courses_worker, args=(command, result_path), daemon=True
        ).start()

    def _worker_env(self):
        return {
            **os.environ,
            "TZ": "Asia/Shanghai",
            "CHAOXING_USER_AGENT": self.values["user_agent"].get().strip(),
        }

    def _fetch_courses_worker(self, command, result_path):
        process = None
        try:
            with self.worker_lock:
                if self.closed.is_set():
                    return
                process = subprocess.Popen(
                    command, cwd=self.app_dir, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=self._worker_env(),
                )
                self.course_process = process
            code = process.wait(timeout=120)
            payload = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
            if not isinstance(payload, dict):
                raise ValueError("课程列表响应格式有误，请重新读取。")
            courses = payload.get("courses")
            detail = payload.get("error") or ""
            self.course_results.put((code, courses, detail))
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            if process is not None:
                terminate_worker(process)
            self.course_results.put((1, None, str(exc)))
        finally:
            with self.worker_lock:
                self.course_process = None
            try:
                result_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _show_courses_result(self, returncode, courses, detail):
        self.course_fetch_pending = False
        self.fetch_courses_button.configure(state="normal")
        if self.process is None:
            self.start_button.configure(state="normal")
            self.check_ai_button.configure(state="normal")
        if (
            returncode != 0 or not isinstance(courses, list)
            or any(not isinstance(course, dict) or not course.get("courseId") for course in courses)
        ):
            self._set_status("读取课程失败", "failed")
            self._append_log(detail or "读取课程失败，请检查登录配置和网络。")
            messagebox.showerror(
                "读取课程失败",
                detail[-1800:] if detail else "登录失败或课程列表无法解析，请查看任务输出。",
            )
            return
        self._set_status(f"已读取 {len(courses)} 门课程", "success")
        if not courses:
            messagebox.showinfo("课程列表为空", "账号登录成功，但没有读取到可用课程。")
            return
        self._open_course_picker(courses)

    def check_ai_connection(self):
        if self.run_owner == "update" or self.ai_check_pending or self.course_fetch_pending or self.process is not None:
            return
        try:
            if not CUSTOM_PROVIDERS.keys() & set(provider_names(effective_answer_config(self._tiku_values())["provider"])):
                raise ValueError("请先选择 DeepSeek 或其他 AI 接入。")
            self.save_config(show_message=False)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法测试 AI", str(exc))
            return
        self.ai_check_pending = True
        self.ai_status_var.set("正在测试…")
        self.ai_status_label.configure(style="running.Status.TLabel")
        self.check_ai_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.fetch_courses_button.configure(state="disabled")
        result_path = self.app_dir / f".ai-check-{uuid.uuid4().hex}.json"
        command = worker_command("--solo-ai-check", self.config_path)
        command.extend(["--ai-output", str(result_path)])
        threading.Thread(target=self._check_ai_worker, args=(command, result_path), daemon=True).start()

    def _check_ai_worker(self, command, result_path):
        process = None
        try:
            with self.worker_lock:
                if self.closed.is_set():
                    return
                process = subprocess.Popen(
                    command, cwd=self.app_dir, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=self._worker_env(),
                )
                self.ai_process = process
            code = process.wait(timeout=90)
            payload = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
            if not isinstance(payload, dict):
                raise ValueError("AI 测试结果格式有误，请重新测试。")
            success = code == 0 and payload.get("ok") is True
            self.ai_results.put((success, payload.get("message") or "AI 测试进程未返回有效结果。"))
        except subprocess.TimeoutExpired:
            terminate_worker(process)
            self.ai_results.put((False, "AI 连接测试超时（90 秒），已停止测试进程。请检查地址、代理和网络后重试。"))
        except (OSError, ValueError) as exc:
            if process is not None:
                terminate_worker(process)
            self.ai_results.put((False, f"无法完成 AI 测试：{exc}"))
        finally:
            with self.worker_lock:
                self.ai_process = None
            try:
                result_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _show_ai_result(self, success, message):
        self.ai_check_pending = False
        self.ai_status_var.set("连接测试通过" if success else "连接测试失败")
        self.ai_status_label.configure(style="success.Status.TLabel" if success else "failed.Status.TLabel")
        self.check_ai_button.configure(state="normal")
        if self.process is None:
            self.start_button.configure(state="normal")
            self.fetch_courses_button.configure(state="normal")
        self._append_log(message)
        if success:
            messagebox.showinfo("AI 连接测试", message)
        else:
            messagebox.showerror("AI 连接测试", message)

    def _open_course_picker(self, courses):
        dialog = tk.Toplevel(self.root)
        dialog.title("选择课程")
        dialog.geometry("820x520")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.minsize(600, 360)
        dialog.configure(bg=PAPER)
        ttk.Label(dialog, text="课程列表", style="Mint.Section.TLabel").pack(anchor="w", padx=14, pady=12)
        body = ttk.Frame(dialog, padding=(14, 0, 14, 10))
        body.pack(fill="both", expand=True)
        listing = tk.Listbox(
            body, selectmode="extended", font=(FONT, 10), bg=WHITE, fg=INK,
            selectbackground=MINT, selectforeground=INK, relief="flat",
            highlightthickness=1, highlightbackground=LINE, highlightcolor=GREEN,
        )
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=listing.yview)
        horizontal = ttk.Scrollbar(body, orient="horizontal", command=listing.xview)
        listing.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        listing.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        selected_ids = set(self.values["course_list"].get().split(","))
        for course in courses:
            listing.insert(
                "end",
                f"{course.get('title', '未命名课程')} | 教师: {course.get('teacher', '')} | "
                f"课程ID: {course.get('courseId', '')} | 班级: {course.get('clazzId', '')}",
            )
            if str(course.get("courseId")) in selected_ids or "all" in selected_ids:
                listing.selection_set(listing.size() - 1)

        controls = ttk.Frame(dialog, padding=(14, 0, 14, 14))
        controls.pack(fill="x")
        ttk.Button(
            controls, text="全部", command=lambda: listing.selection_set(0, "end")
        ).pack(side="left")

        def apply_selection():
            indexes = listing.curselection()
            ids = []
            for index in indexes:
                course_id = str(courses[index].get("courseId", "")).strip()
                if course_id and course_id not in ids:
                    ids.append(course_id)
            if ids:
                self.values["course_list"].set(",".join(ids))
                try:
                    self.save_config(show_message=False, validate_ai=False)
                except (OSError, ValueError) as exc:
                    messagebox.showerror("保存课程失败", str(exc), parent=dialog)
                    return
            else:
                messagebox.showwarning("尚未选择课程", "请至少选择一门课程。", parent=dialog)
                return
            dialog.destroy()

        ttk.Button(controls, text="使用所选课程", style="Primary.TButton", command=apply_selection).pack(side="right")
        ttk.Button(controls, text="取消", command=dialog.destroy).pack(side="right", padx=(0, 8))
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        listing.focus_set()

    # ---------- 任务历史 ----------

    def _history_path(self):
        return self.app_dir / "history.json"

    def _log_dir(self):
        return self.app_dir / "logs"

    def _load_history(self):
        try:
            data = json.loads(self._history_path().read_text(encoding="utf-8"))
            self.history_entries = [entry for entry in data if isinstance(entry, dict)][: self.HISTORY_LIMIT]
        except (OSError, ValueError):
            self.history_entries = []
        self._refresh_history()

    def _write_history(self):
        path = self._history_path()
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(
            json.dumps(self.history_entries, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temp.replace(path)

    def _record_history(self, **entry):
        record = {
            "id": uuid.uuid4().hex,
            "started_at": beijing_now().strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "",
            "status": "running",
            "courses": "",
            "jobs": "",
            "speed": "",
            "video_mode": "",
            "force_video_time": False,
            "provider": "",
            "service_mode": "",
            "exit_code": None,
            "log_path": "",
        }
        record.update(entry)
        self.history_entries.insert(0, record)
        del self.history_entries[self.HISTORY_LIMIT:]
        self.current_history_id = record["id"]
        try:
            self._write_history()
        except OSError:
            pass
        self._refresh_history()
        return record["id"]

    def _update_history(self, **changes):
        if not self.current_history_id:
            return
        for entry in self.history_entries:
            if entry.get("id") == self.current_history_id:
                entry.update(changes)
                break
        try:
            self._write_history()
        except OSError:
            pass
        self._refresh_history()

    def _refresh_history(self):
        tree = getattr(self, "history_tree", None)
        if tree is None:
            return
        for item in tree.get_children():
            tree.delete(item)
        labels = {"running": "运行中", "success": "已完成", "failed": "异常", "stopped": "已停止"}
        for index, entry in enumerate(self.history_entries):
            state = entry.get("status") or "idle"
            tags = (state, "alternate") if index % 2 else (state,)
            params = (
                f"{'DeepSeek' if entry.get('service_mode') == 'deepseek' else entry.get('provider') or '无题库'} · "
                f"{entry.get('jobs') or '?'} 线程 · {entry.get('speed') or '?'}x"
            )
            if entry.get("force_video_time"):
                params += " · 完整重看"
            tree.insert(
                "",
                "end",
                iid=entry.get("id"),
                tags=tags,
                values=(
                    entry.get("started_at", ""),
                    labels.get(entry.get("status"), entry.get("status", "")),
                    entry.get("courses") or "全部课程",
                    params,
                    "" if entry.get("exit_code") is None else entry["exit_code"],
                ),
            )

    def _selected_history(self):
        selection = self.history_tree.selection()
        if not selection:
            messagebox.showinfo("任务历史", "请先选择一条任务记录。")
            return None
        target = selection[0]
        return next((entry for entry in self.history_entries if entry.get("id") == target), None)

    def open_history_log(self):
        entry = self._selected_history()
        if not entry:
            return
        path = Path(entry.get("log_path", ""))
        if not path.is_file():
            messagebox.showinfo("任务历史", "该任务没有可用日志。")
            return
        self._open_path(path)

    def _open_path(self, path):
        try:
            if os.name == "nt":
                os.startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            messagebox.showerror("无法打开", str(exc))

    def open_log_dir(self):
        directory = self._log_dir()
        directory.mkdir(parents=True, exist_ok=True)
        self._open_path(directory)

    def rerun_history(self):
        entry = self._selected_history()
        if not entry:
            return
        if self.process and self.process.poll() is None:
            messagebox.showinfo("任务运行中", "请先停止当前任务。")
            return
        self.values["course_list"].set(entry.get("courses") or "")
        for key in ("jobs", "speed", "video_mode"):
            if entry.get(key):
                self.values[key].set(str(entry[key]))
        self.values["force_video_time"].set(bool(entry.get("force_video_time")))
        self._load_answer_selection(entry)
        # 按标签名选中「单人配置」，不要用索引：新增「作业答题」标签页后索引会漂移
        for index, tab in enumerate(self.tabs.tabs()):
            if self.tabs.tab(tab, "text") == "单人配置":
                self.tabs.select(index)
                break
        self.start_task()

    # ---------- 任务执行 ----------

    RUN_OWNER_LABELS = {"course": "课程任务", "homework": "作业答题", "update": "软件更新"}

    def _claim_run(self, owner: str) -> bool:
        """启动前先占位：进程句柄要等线程里才赋值，靠它判断会留出启动空档。

        课程任务与作业答题共用一个运行位；同一侧快速重复点击也会被挡下。
        """
        if self.run_active:
            other = self.RUN_OWNER_LABELS.get(self.run_owner, self.run_owner)
            if other == self.RUN_OWNER_LABELS.get(owner):
                messagebox.showinfo("正在运行", f"{other}正在进行中，请等待本次结束。")
            else:
                messagebox.showinfo(
                    "已有任务在运行",
                    f"当前正在运行{other}，请等待它结束或在对应页面停止后再试。",
                )
            return False
        self.run_owner = owner
        self.run_active = True
        return True

    def _release_run(self, owner: str) -> None:
        if self.run_owner == owner:
            self.run_owner = None
            self.run_active = False

    def start_task(self):
        if self.ai_check_pending or self.course_fetch_pending:
            return False
        if self.process and self.process.poll() is None:
            return False
        if not self._claim_run("course"):
            return False
        try:
            if not self.values["course_list"].get().strip():
                raise ValueError("请先读取并选择课程，或填写课程 ID。")
            if not self.values["use_cookies"].get() and not all(
                self.values[key].get().strip() for key in ("username", "password")
            ):
                raise ValueError("请先填写账号和密码，或启用 Cookie 登录。")
            if int(self.values["jobs"].get()) < 1:
                raise ValueError("章节并发数必须大于等于 1。")
            speed = float(self.values["speed"].get())
            if not math.isfinite(speed) or not 1 <= speed <= 2:
                raise ValueError("播放速度必须介于 1.0 和 2.0 之间。")
            if self.values["notopen_action"].get() not in {"retry", "continue"}:
                raise ValueError("请选择未开放任务点处理方式。")
            if self.values["video_mode"].get() not in {"normal", "replay_all"}:
                raise ValueError("请选择视频模式。")
            if self.values["force_video_time"].get() and not messagebox.askyesno(
                "已启用完整重看",
                "“重看已完成音视频并累积完整时长”已勾选。\n"
                "本次任务会把已看完的音视频从 0 秒重新播放，normal 续播不生效。\n\n"
                "如只想续播未完成视频，请取消勾选。是否继续启动？",
            ):
                self._release_run("course")
                return False
            config = self.save_config(show_message=False)
            command = worker_command("--solo-worker", self.config_path)
            self.task_log_path = self.app_dir / f".solo-run-{uuid.uuid4().hex}.log"
            self.task_log = self.task_log_path.open("w+", encoding="utf-8", errors="replace")
            command.extend(["--solo-log", str(self.task_log_path)])
            self.process = subprocess.Popen(
                command,
                cwd=self.app_dir,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env=self._worker_env(),
            )
        except (OSError, ValueError) as exc:
            self._close_task_log()
            self._append_log(f"启动失败：{exc}")
            messagebox.showerror("无法启动任务", str(exc))
            # 启动失败必须归还运行位，否则作业答题会被永久挡住
            self._release_run("course")
            return False

        self.stop_requested = False
        self._record_history(
            courses=self.values["course_list"].get().strip(),
            jobs=self.values["jobs"].get().strip(),
            speed=self.values["speed"].get().strip(),
            video_mode=self.values["video_mode"].get(),
            force_video_time=bool(self.values["force_video_time"].get()),
            provider=config["tiku"]["provider"],
            service_mode=config["tiku"]["service_mode"],
        )
        self._set_status("任务运行中", "running")
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.fetch_courses_button.configure(state="disabled")
        self.check_ai_button.configure(state="disabled")
        return True

    def stop_task(self):
        if self.process and self.process.poll() is None:
            self.stop_requested = True
            terminate_worker(self.process)
            self._set_status("正在停止", "stopped")

    def close(self):
        if self.run_owner == "update" and self.update_busy:
            return
        if self.after_id is not None:
            try:
                self.root.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        if self.process and self.process.poll() is None:
            if not messagebox.askyesno("退出", "任务仍在运行。退出将停止当前任务，是否继续？"):
                return
            self.stop_requested = True
            terminate_worker(self.process)
            self._finish_task(self.process.returncode, "stopped")
        self.closed.set()
        self.run_owner = None
        self.run_active = False
        with self.worker_lock:
            terminate_worker(self.course_process)
            terminate_worker(self.ai_process)
            terminate_worker(self.homework_process)
            terminate_worker(self.ulearning_process)
        self._close_task_log()
        self.root.destroy()

    def _close_task_log(self):
        if self.task_log is not None:
            try:
                self.task_log.close()
            except OSError:
                pass
            self.task_log = None
        if self.task_log_path is not None:
            try:
                self.task_log_path.unlink(missing_ok=True)
            except OSError:
                pass
            self.task_log_path = None

    def _archive_task_log(self):
        if self.task_log is not None:
            try:
                self.task_log.close()
            except OSError:
                pass
            self.task_log = None
        if self.task_log_path is None:
            return ""
        source = self.task_log_path
        self.task_log_path = None
        if not source.exists():
            return ""
        directory = self._log_dir()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            stamp = beijing_now().strftime("%Y%m%d-%H%M%S")
            destination = directory / f"run-{stamp}-{uuid.uuid4().hex[:8]}.log"
            os.replace(source, destination)
            return str(destination)
        except OSError:
            return str(source)

    def _finish_task(self, code, status):
        log_path = self._archive_task_log()
        code = code if isinstance(code, int) else None
        self._update_history(
            finished_at=beijing_now().strftime("%Y-%m-%d %H:%M:%S"),
            status=status,
            exit_code=code,
            log_path=log_path,
        )
        self.current_history_id = None

    def _poll_process(self):
        while True:
            try:
                self._update_finished(*self.update_results.get_nowait())
                if self.closed.is_set():
                    return
            except queue.Empty:
                break
        if self.task_log is not None:
            try:
                for line in self.task_log.readlines():
                    self._append_log(line.rstrip())
            except (OSError, ValueError):
                pass
        while True:
            try:
                self._show_ai_result(*self.ai_results.get_nowait())
            except queue.Empty:
                break
        while True:
            try:
                self._show_courses_result(*self.course_results.get_nowait())
            except queue.Empty:
                break
        while True:
            try:
                self._show_homework_result(*self.homework_results.get_nowait())
            except queue.Empty:
                break
        while True:
            try:
                self._show_ulearning_result(*self.ulearning_results.get_nowait())
            except queue.Empty:
                break
        while True:
            try:
                self._append_log(self.output_queue.get_nowait())
            except queue.Empty:
                break
        if self.process and self.process.poll() is not None:
            code = self.process.returncode
            result_path = self.task_log_path.with_suffix(".result.json") if self.task_log_path else None
            outcome, pending = read_result(result_path, code)
            clear_result(result_path)
            if self.stop_requested:
                outcome, pending = "interrupted", 0
            status = {"completed": "success", "interrupted": "stopped"}.get(outcome, "failed")
            message = RESULT_LABELS[outcome] + (f"（{pending} 个）" if pending else "")
            self._set_status(message, status)
            self._append_log(f"{message} · 退出码 {code}")
            self.start_button.configure(state="normal")
            self.stop_button.configure(state="disabled")
            self.process = None
            self._release_run("course")
            self.fetch_courses_button.configure(state="normal")
            self.check_ai_button.configure(state="normal")
            self._finish_task(code, status)
        self.after_id = self.root.after(250, self._poll_process)

    def _append_log(self, line):
        line = normalize_log(line).strip()
        if not line:
            return
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > 1200:
            self.log_text.delete("1.0", f"{line_count - 1200}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")


def launch(app_dir, config_path):
    root = tk.Tk()
    SoloWindow(root, app_dir, config_path)
    root.mainloop()
