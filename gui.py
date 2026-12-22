# -*- coding: utf-8 -*-
"""工作台 · wxauto 现代轻量桌面客户端（基于 CustomTkinter，零臃肿依赖）。"""

from __future__ import annotations

import json
import os
import queue
import tempfile
import threading
import tkinter as tk
from datetime import datetime
from tkinter import messagebox
from typing import Any, Dict, List, Optional, Tuple

import customtkinter as ctk

from llm_client import LLMClient
from main import CONFIG_PATH, LOG_PATH, STATE_PATH, run_loop
from rules import ConfigLoader, RuleEngine
from wx_vision import (
    compute_layout,
    extract_chat_title,
    extract_pending_incoming,
    ocr_roi,
    parse_chat_bubbles,
)
from wx_win32 import (
    enable_dpi_awareness,
    ensure_wechat_ready,
    find_wechat_hwnd,
    grab_window_image,
    is_window_minimized,
    is_window_offscreen,
    restore_window_onscreen,
)

# 统一视觉体系（浅色, 深色）
C_BG = ("#F4F6F9", "#0B1120")
C_SIDEBAR = ("#FFFFFF", "#111827")
C_CARD = ("#FFFFFF", "#161F30")
C_CARD_ALT = ("#F8FAFC", "#1E293B")
C_BORDER = ("#E2E8F0", "#263348")
C_TEXT = ("#0F172A", "#F1F5F9")
C_MUTED = ("#64748B", "#94A3B8")
C_NAV_HOVER = ("#F1F5F9", "#1E293B")
C_NAV_ACTIVE = ("#E8F8EF", "#123526")
C_NAV_ACTIVE_TEXT = ("#059669", "#34D399")

C_PRIMARY = "#07C160"
C_PRIMARY_HOVER = "#06A350"
C_DANGER = "#EF4444"
C_DANGER_HOVER = "#DC2626"
C_AMBER = "#F59E0B"
C_BLUE = "#3B82F6"
C_SECONDARY = ("#E2E8F0", "#263348")
C_SECONDARY_HOVER = ("#CBD5E1", "#334155")

PROVIDER_PRESETS = {
    "智谱 (免费)": ("https://open.bigmodel.cn/api/paas/v4/", "glm-4-flash"),
    "DeepSeek": ("https://api.deepseek.com/v1", "deepseek-chat"),
    "MiniMax": ("https://api.minimax.chat/v1", "MiniMax-M3.1-Flash"),
    "Gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-4-hydrogen"),
    "本地 Ollama": ("http://localhost:11434/v1", "qwen2.5:7b"),
}

FONT_FAMILY = "Microsoft YaHei UI"


def font(size: int = 13, bold: bool = False) -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_FAMILY, size=size, weight="bold" if bold else "normal")


def save_json_atomic(path: str, data: Dict[str, Any]) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".wxauto_cfg_", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
        raise


class AddTargetDialog(ctk.CTkToplevel):
    """现代圆角新增好友/群聊弹窗。"""

    def __init__(self, master: ctk.CTk, kind: str) -> None:
        super().__init__(master)
        self.result: Optional[str] = None
        is_friend = kind == "friend"
        self.title("添加好友规则" if is_friend else "添加群聊规则")
        self.geometry("420x200")
        self.resizable(False, False)
        self.configure(fg_color=C_CARD)
        self.transient(master)
        self.grab_set()

        hint = (
            "请输入好友备注名（须与微信顶栏显示完全一致）"
            if is_friend
            else "请输入微信群名称（不要带末尾人数括号）"
        )
        ctk.CTkLabel(self, text="新增好友白名单" if is_friend else "新增群聊白名单", font=font(16, True), text_color=C_TEXT).pack(
            anchor="w", padx=22, pady=(20, 4)
        )
        ctk.CTkLabel(self, text=hint, font=font(12), text_color=C_MUTED).pack(anchor="w", padx=22, pady=(0, 12))

        self.entry = ctk.CTkEntry(
            self,
            height=38,
            corner_radius=10,
            font=font(13),
            placeholder_text="例如：好友A" if is_friend else "例如：测试群",
        )
        self.entry.pack(fill="x", padx=22, pady=(0, 18))
        self.entry.bind("<Return>", lambda _e: self._confirm())
        self.entry.bind("<Escape>", lambda _e: self.destroy())

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=22)
        ctk.CTkButton(
            btn_row,
            text="取消",
            width=88,
            height=34,
            corner_radius=8,
            fg_color=C_SECONDARY,
            hover_color=C_SECONDARY_HOVER,
            text_color=C_TEXT,
            font=font(13),
            command=self.destroy,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btn_row,
            text="确认添加",
            width=104,
            height=34,
            corner_radius=8,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color="#FFFFFF",
            font=font(13, True),
            command=self._confirm,
        ).pack(side="right")

        self.after(60, self.entry.focus_set)

    def _confirm(self) -> None:
        val = self.entry.get().strip()
        if val:
            self.result = val
            self.destroy()


class WorkbenchApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("light")
        ctk.set_default_color_theme("green")

        self.title("工作台")
        self.geometry("1040x680")
        self.minsize(900, 600)
        self.configure(fg_color=C_BG)

        self.cfg_loader = ConfigLoader(CONFIG_PATH)
        self.cfg: Dict[str, Any] = self._load_cfg_safe()

        self.log_queue: queue.Queue[str] = queue.Queue()
        self.status_queue: queue.Queue[str] = queue.Queue()
        self.stop_event: Optional[threading.Event] = None
        self.worker_thread: Optional[threading.Thread] = None
        self.is_running = False

        self.active_page = "overview"
        self.nav_buttons: Dict[str, ctk.CTkButton] = {}
        self.pages: Dict[str, ctk.CTkFrame] = {}

        self.rule_items: List[Tuple[str, str]] = []
        self.rule_cards: Dict[Tuple[str, str], ctk.CTkButton] = {}
        self.selected_rule: Optional[Tuple[str, str]] = None
        self._toast_after_id: Optional[str] = None

        self._build_layout()
        self._refresh_overview()
        self._refresh_rule_list()
        self._load_settings_into_ui()
        self._refresh_sandbox_targets()
        self._select_page("overview")

        self._poll_queues()
        self._refresh_wechat_status()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # 配置读写
    # ------------------------------------------------------------------
    def _load_cfg_safe(self) -> Dict[str, Any]:
        if not os.path.exists(CONFIG_PATH):
            example_path = os.path.join(os.path.dirname(CONFIG_PATH), "config.example.json")
            if os.path.exists(example_path):
                try:
                    with open(example_path, "r", encoding="utf-8") as sf:
                        data = json.load(sf)
                    if isinstance(data, dict):
                        save_json_atomic(CONFIG_PATH, data)
                        return data
                except Exception:
                    pass
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception as e:
                messagebox.showerror("配置读取失败", f"读取 config.json 出错：\n{e}")
        return {
            "api": {
                "base_url": "https://open.bigmodel.cn/api/paas/v4/",
                "api_key": "",
                "model": "glm-4-flash",
                "temperature": 0.7,
                "timeout_seconds": 20,
                "max_retries": 2,
            },
            "bot": {
                "my_names": ["你的名字"],
                "check_interval_seconds": 1.0,
                "settle_seconds": 0.35,
                "cooldown_seconds": 3.0,
                "max_history_turns": 6,
                "auto_switch_red_badge": True,
                "auto_lock_wechat_on_start": True,
                "auto_hide_on_start": False,
                "dry_run": False,
                "reply_prefix": "",
            },
            "default_prompt": "",
            "friends": {},
            "groups": {},
            "blacklist": [
                "微信团队", "文件传输助手", "腾讯新闻", "微信支付",
                "服务通知", "订阅号消息", "公众号", "服务号",
            ],
        }

    def _persist_cfg(self, toast_msg: Optional[str] = None) -> bool:
        try:
            save_json_atomic(CONFIG_PATH, self.cfg)
            self._refresh_overview()
            self._refresh_sandbox_targets()
            if toast_msg:
                self._show_toast(toast_msg)
            return True
        except Exception as e:
            messagebox.showerror("保存失败", f"写入 config.json 失败：\n{e}")
            return False

    # ------------------------------------------------------------------
    # 整体框架：左侧导航栏 + 右侧卡片主区
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # 左侧边栏
        sidebar = ctk.CTkFrame(self, width=216, corner_radius=0, fg_color=C_SIDEBAR, border_width=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        # 品牌标识区
        brand = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=18, pady=(22, 20))

        badge = ctk.CTkFrame(brand, width=38, height=38, corner_radius=11, fg_color=C_PRIMARY)
        badge.pack(side="left")
        badge.pack_propagate(False)
        ctk.CTkLabel(badge, text="工", font=font(18, True), text_color="#FFFFFF").place(relx=0.5, rely=0.5, anchor="center")

        title_col = ctk.CTkFrame(brand, fg_color="transparent")
        title_col.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(title_col, text="工作台", font=font(17, True), text_color=C_TEXT).pack(anchor="w")
        ctk.CTkLabel(title_col, text="wxauto 智能回复", font=font(11), text_color=C_MUTED).pack(anchor="w")

        # 导航菜单
        nav_wrap = ctk.CTkFrame(sidebar, fg_color="transparent")
        nav_wrap.pack(fill="x", padx=12)

        nav_specs = [
            ("overview", "  📊  概览与日志"),
            ("rules", "  👥  好友与群规则"),
            ("settings", "  ⚙️  模型与设置"),
            ("sandbox", "  🧪  仿真沙盒"),
        ]
        for key, label in nav_specs:
            btn = ctk.CTkButton(
                nav_wrap,
                text=label,
                anchor="w",
                height=42,
                corner_radius=10,
                font=font(13, True),
                fg_color="transparent",
                hover_color=C_NAV_HOVER,
                text_color=C_TEXT,
                command=lambda k=key: self._select_page(k),
            )
            btn.pack(fill="x", pady=3)
            self.nav_buttons[key] = btn

        # 底部状态卡片与深浅主题切换
        bottom = ctk.CTkFrame(sidebar, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=16)

        wx_chip = ctk.CTkFrame(bottom, corner_radius=10, fg_color=C_CARD_ALT, border_width=1, border_color=C_BORDER)
        wx_chip.pack(fill="x", pady=(0, 12))
        self.lbl_side_wx = ctk.CTkLabel(
            wx_chip,
            text="● 正在检测微信...",
            font=font(11),
            text_color=C_MUTED,
            anchor="w",
            justify="left",
            wraplength=168,
        )
        self.lbl_side_wx.pack(fill="x", padx=10, pady=8)

        theme_row = ctk.CTkFrame(bottom, fg_color="transparent")
        theme_row.pack(fill="x", padx=4)
        ctk.CTkLabel(theme_row, text="深色模式", font=font(12), text_color=C_MUTED).pack(side="left")
        self.var_dark = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            theme_row,
            text="",
            width=42,
            variable=self.var_dark,
            progress_color=C_PRIMARY,
            command=self._toggle_theme,
        ).pack(side="right")

        # 右侧主容器
        self.main_wrap = ctk.CTkFrame(self, corner_radius=0, fg_color=C_BG)
        self.main_wrap.grid(row=0, column=1, sticky="nsew")
        self.main_wrap.grid_rowconfigure(0, weight=1)
        self.main_wrap.grid_columnconfigure(0, weight=1)

        self.pages["overview"] = self._build_overview_page(self.main_wrap)
        self.pages["rules"] = self._build_rules_page(self.main_wrap)
        self.pages["settings"] = self._build_settings_page(self.main_wrap)
        self.pages["sandbox"] = self._build_sandbox_page(self.main_wrap)

        # 非阻塞浮动轻提示 Toast
        self.toast_lbl = ctk.CTkLabel(
            self,
            text="",
            corner_radius=18,
            fg_color="#0F172A",
            text_color="#FFFFFF",
            font=font(12, True),
            padx=16,
            pady=7,
        )

    def _select_page(self, key: str) -> None:
        self.active_page = key
        for k, frame in self.pages.items():
            if k == key:
                frame.grid(row=0, column=0, sticky="nsew", padx=22, pady=18)
            else:
                frame.grid_forget()
        for k, btn in self.nav_buttons.items():
            if k == key:
                btn.configure(fg_color=C_NAV_ACTIVE, text_color=C_NAV_ACTIVE_TEXT)
            else:
                btn.configure(fg_color="transparent", text_color=C_TEXT)

    def _toggle_theme(self) -> None:
        ctk.set_appearance_mode("dark" if self.var_dark.get() else "light")

    def _show_toast(self, text: str, duration_ms: int = 2400) -> None:
        self.toast_lbl.configure(text=text)
        self.toast_lbl.place(relx=0.97, rely=0.95, anchor="se")
        self.toast_lbl.lift()
        if self._toast_after_id:
            self.after_cancel(self._toast_after_id)
        self._toast_after_id = self.after(duration_ms, self.toast_lbl.place_forget)

    # ------------------------------------------------------------------
    # Page 1: 概览与日志
    # ------------------------------------------------------------------
    def _build_overview_page(self, parent: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_rowconfigure(3, weight=1)
        page.grid_columnconfigure(0, weight=1)

        # 页头
        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        ctk.CTkLabel(hdr, text="工作台概览", font=font(20, True), text_color=C_TEXT).pack(side="left")

        self.btn_toggle = ctk.CTkButton(
            hdr,
            text="▶  启动监听",
            width=136,
            height=38,
            corner_radius=10,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color="#FFFFFF",
            font=font(13, True),
            command=self._toggle_listen,
        )
        self.btn_toggle.pack(side="right")

        # 4 个核心指标卡片
        kpi_row = ctk.CTkFrame(page, fg_color="transparent")
        kpi_row.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        for col in range(4):
            kpi_row.grid_columnconfigure(col, weight=1, uniform="kpi")

        self.kpi_state = self._make_kpi_card(kpi_row, 0, "监听状态", "● 已停止", C_AMBER)
        self.kpi_wx = self._make_kpi_card(kpi_row, 1, "微信窗口", "检测中...", C_TEXT)
        self.kpi_rules = self._make_kpi_card(kpi_row, 2, "生效规则", "0 好友 · 0 群", C_TEXT)
        self.kpi_model = self._make_kpi_card(kpi_row, 3, "当前模型", "未配置", C_TEXT)

        # 快捷控制卡片
        ctrl = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        ctrl.grid(row=2, column=0, sticky="ew", pady=(0, 12))

        top_ctrl = ctk.CTkFrame(ctrl, fg_color="transparent")
        top_ctrl.pack(fill="x", padx=16, pady=(12, 8))

        for txt, cmd in [
            ("👻  离屏隐藏微信", self._on_hide_wechat),
            ("🪟  还原微信窗口", self._on_show_wechat),
            ("🔍  诊断当前画面", self._on_inspect_wechat),
        ]:
            ctk.CTkButton(
                top_ctrl,
                text=txt,
                height=34,
                corner_radius=9,
                fg_color=C_SECONDARY,
                hover_color=C_SECONDARY_HOVER,
                text_color=C_TEXT,
                font=font(12, True),
                command=cmd,
            ).pack(side="left", padx=(0, 8))

        self.lbl_rules_detail = ctk.CTkLabel(top_ctrl, text="", font=font(12), text_color=C_MUTED)
        self.lbl_rules_detail.pack(side="right")

        sw_row = ctk.CTkFrame(ctrl, fg_color="transparent")
        sw_row.pack(fill="x", padx=16, pady=(2, 12))

        bot_cfg = self.cfg.get("bot") or {}
        self.var_dry_run = ctk.BooleanVar(value=bool(bot_cfg.get("dry_run", False)))
        self.var_auto_lock = ctk.BooleanVar(value=bool(bot_cfg.get("auto_lock_wechat_on_start", True)))
        self.var_auto_hide = ctk.BooleanVar(value=bool(bot_cfg.get("auto_hide_on_start", False)))

        ctk.CTkSwitch(
            sw_row, text="模拟模式 (不真发)", variable=self.var_dry_run, font=font(12), progress_color=C_AMBER
        ).pack(side="left", padx=(0, 20))
        ctk.CTkSwitch(
            sw_row,
            text="启动时自动拉起并锁定微信",
            variable=self.var_auto_lock,
            font=font(12),
            progress_color=C_PRIMARY,
            command=self._save_quick_toggles,
        ).pack(side="left", padx=(0, 20))
        ctk.CTkSwitch(
            sw_row,
            text="启动时自动离屏隐形",
            variable=self.var_auto_hide,
            font=font(12),
            progress_color=C_PRIMARY,
            command=self._save_quick_toggles,
        ).pack(side="left")

        # 实时日志终端卡片
        log_card = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        log_card.grid(row=3, column=0, sticky="nsew")
        log_card.grid_rowconfigure(1, weight=1)
        log_card.grid_columnconfigure(0, weight=1)

        log_hdr = ctk.CTkFrame(log_card, fg_color="transparent")
        log_hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 6))
        ctk.CTkLabel(log_hdr, text="实时运行日志", font=font(13, True), text_color=C_TEXT).pack(side="left")
        ctk.CTkButton(
            log_hdr,
            text="清空日志",
            width=76,
            height=26,
            corner_radius=7,
            fg_color=C_SECONDARY,
            hover_color=C_SECONDARY_HOVER,
            text_color=C_TEXT,
            font=font(11),
            command=self._clear_log,
        ).pack(side="right")

        term_wrap = ctk.CTkFrame(log_card, corner_radius=10, fg_color="#0F172A")
        term_wrap.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        term_wrap.grid_rowconfigure(0, weight=1)
        term_wrap.grid_columnconfigure(0, weight=1)

        self.txt_log = tk.Text(
            term_wrap,
            bg="#0F172A",
            fg="#E2E8F0",
            insertbackground="#FFFFFF",
            font=("Consolas", 10),
            relief=tk.FLAT,
            wrap=tk.WORD,
            state=tk.DISABLED,
            padx=12,
            pady=10,
            borderwidth=0,
            highlightthickness=0,
        )
        sb = ctk.CTkScrollbar(term_wrap, command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb.set)
        self.txt_log.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=4)
        sb.grid(row=0, column=1, sticky="ns", padx=(0, 4), pady=6)

        self.txt_log.tag_configure("ok", foreground="#34D399")
        self.txt_log.tag_configure("warn", foreground="#FBBF24")
        self.txt_log.tag_configure("err", foreground="#F87171")
        self.txt_log.tag_configure("in", foreground="#38BDF8")
        self.txt_log.tag_configure("out", foreground="#A7F3D0")
        self.txt_log.tag_configure("muted", foreground="#94A3B8")

        return page

    def _make_kpi_card(self, parent: ctk.CTkFrame, col: int, title: str, value: str, color: Any) -> ctk.CTkLabel:
        card = ctk.CTkFrame(parent, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        padx = (0, 6) if col == 0 else ((6, 0) if col == 3 else (6, 6))
        card.grid(row=0, column=col, sticky="nsew", padx=padx)
        ctk.CTkLabel(card, text=title, font=font(11), text_color=C_MUTED).pack(anchor="w", padx=14, pady=(12, 2))
        val_lbl = ctk.CTkLabel(card, text=value, font=font(14, True), text_color=color)
        val_lbl.pack(anchor="w", padx=14, pady=(0, 12))
        return val_lbl

    # ------------------------------------------------------------------
    # Page 2: 好友与群规则（独立人设不串台）
    # ------------------------------------------------------------------
    def _build_rules_page(self, parent: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=0)
        page.grid_columnconfigure(1, weight=1)

        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(hdr, text="好友与群聊规则", font=font(20, True), text_color=C_TEXT).pack(side="left")
        ctk.CTkLabel(hdr, text="每个好友/群拥有独立人设与独立上下文，彻底告别串台", font=font(12), text_color=C_MUTED).pack(
            side="left", padx=(12, 0), pady=(4, 0)
        )

        # 左栏：列表卡片
        left_card = ctk.CTkFrame(page, width=265, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        left_card.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        left_card.grid_propagate(False)
        left_card.grid_rowconfigure(1, weight=1)
        left_card.grid_columnconfigure(0, weight=1)

        add_bar = ctk.CTkFrame(left_card, fg_color="transparent")
        add_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=12)
        ctk.CTkButton(
            add_bar,
            text="+ 加好友",
            height=32,
            corner_radius=8,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color="#FFFFFF",
            font=font(12, True),
            command=lambda: self._add_rule("friend"),
        ).pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(
            add_bar,
            text="+ 加群聊",
            height=32,
            corner_radius=8,
            fg_color=C_BLUE,
            hover_color="#2563EB",
            text_color="#FFFFFF",
            font=font(12, True),
            command=lambda: self._add_rule("group"),
        ).pack(side="left", expand=True, fill="x")

        self.rule_scroll = ctk.CTkScrollableFrame(left_card, fg_color="transparent")
        self.rule_scroll.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 10))

        # 右栏：详情编辑卡片
        right_card = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        right_card.grid(row=1, column=1, sticky="nsew")
        right_card.grid_rowconfigure(4, weight=1)
        right_card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(right_card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 10))
        self.lbl_rule_title = ctk.CTkLabel(top, text="在左侧选择一个好友或群聊", font=font(16, True), text_color=C_TEXT)
        self.lbl_rule_title.pack(side="left")

        self.btn_del_rule = ctk.CTkButton(
            top,
            text="删除",
            width=64,
            height=30,
            corner_radius=8,
            fg_color="transparent",
            hover_color=("#FEE2E2", "#451A1A"),
            text_color=C_DANGER,
            border_width=1,
            border_color=C_DANGER,
            font=font(12),
            command=self._delete_rule,
        )
        self.btn_del_rule.pack(side="right", padx=(10, 0))

        self.var_rule_enabled = ctk.BooleanVar(value=True)
        self.sw_rule_enabled = ctk.CTkSwitch(
            top, text="启用自动回复", variable=self.var_rule_enabled, font=font(12, True), progress_color=C_PRIMARY
        )
        self.sw_rule_enabled.pack(side="right")

        # 群专属设置区
        self.frm_group_box = ctk.CTkFrame(right_card, corner_radius=10, fg_color=C_CARD_ALT, border_width=1, border_color=C_BORDER)
        self.var_group_mode = ctk.StringVar(value="仅 @我 才回")

        g_row1 = ctk.CTkFrame(self.frm_group_box, fg_color="transparent")
        g_row1.pack(fill="x", padx=12, pady=(10, 6))
        ctk.CTkLabel(g_row1, text="触发方式：", font=font(12, True), text_color=C_TEXT).pack(side="left", padx=(0, 8))
        self.seg_group_mode = ctk.CTkSegmentedButton(
            g_row1,
            values=["仅 @我 才回", "群里每条都回"],
            variable=self.var_group_mode,
            selected_color=C_PRIMARY,
            selected_hover_color=C_PRIMARY_HOVER,
            font=font(12, True),
        )
        self.seg_group_mode.pack(side="left")

        g_row2 = ctk.CTkFrame(self.frm_group_box, fg_color="transparent")
        g_row2.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkLabel(g_row2, text="额外触发词：", font=font(12), text_color=C_MUTED).pack(side="left", padx=(0, 8))
        self.ent_group_triggers = ctk.CTkEntry(
            g_row2, height=32, corner_radius=8, font=font(12), placeholder_text="逗号分隔，例如：@所有人, 汉达（可选）"
        )
        self.ent_group_triggers.pack(side="left", fill="x", expand=True)

        self.lbl_prompt_hint = ctk.CTkLabel(
            right_card,
            text="专属独立人设 Prompt（填写后完全覆盖默认人设，绝不串台；留空则沿用默认人设）",
            font=font(12),
            text_color=C_MUTED,
        )
        self.lbl_prompt_hint.grid(row=3, column=0, sticky="w", padx=18, pady=(8, 4))

        self.txt_rule_prompt = ctk.CTkTextbox(
            right_card,
            corner_radius=10,
            border_width=1,
            border_color=C_BORDER,
            fg_color=C_CARD_ALT,
            font=font(13),
            wrap="word",
        )
        self.txt_rule_prompt.grid(row=4, column=0, sticky="nsew", padx=18, pady=(0, 12))

        save_bar = ctk.CTkFrame(right_card, fg_color="transparent")
        save_bar.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 16))
        ctk.CTkButton(
            save_bar,
            text="💾  保存当前规则",
            width=148,
            height=36,
            corner_radius=9,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color="#FFFFFF",
            font=font(13, True),
            command=self._save_current_rule,
        ).pack(side="right")

        return page

    # ------------------------------------------------------------------
    # Page 3: 模型与设置
    # ------------------------------------------------------------------
    def _build_settings_page(self, parent: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_rowconfigure(2, weight=1)
        page.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(hdr, text="模型与全局设置", font=font(20, True), text_color=C_TEXT).pack(side="left")
        ctk.CTkButton(
            hdr,
            text="💾  保存全部设置",
            width=148,
            height=36,
            corner_radius=9,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color="#FFFFFF",
            font=font(13, True),
            command=self._save_settings,
        ).pack(side="right")

        # API 配置卡片
        api_card = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        api_card.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        api_card.grid_columnconfigure(1, weight=1)

        preset_row = ctk.CTkFrame(api_card, fg_color="transparent")
        preset_row.grid(row=0, column=0, columnspan=2, sticky="ew", padx=16, pady=(14, 8))
        ctk.CTkLabel(preset_row, text="一键填接口：", font=font(12, True), text_color=C_MUTED).pack(side="left", padx=(0, 8))
        for pname in PROVIDER_PRESETS:
            ctk.CTkButton(
                preset_row,
                text=pname,
                height=28,
                width=82,
                corner_radius=7,
                fg_color=C_SECONDARY,
                hover_color=C_SECONDARY_HOVER,
                text_color=C_TEXT,
                font=font(11, True),
                command=lambda n=pname: self._apply_provider_preset(n),
            ).pack(side="left", padx=3)

        def _field(r: int, label: str, widget: Any) -> Any:
            ctk.CTkLabel(api_card, text=label, font=font(12, True), text_color=C_TEXT, width=120, anchor="e").grid(
                row=r, column=0, sticky="e", padx=(14, 10), pady=5
            )
            widget.grid(row=r, column=1, sticky="ew", padx=(0, 16), pady=5)
            return widget

        self.ent_base_url = _field(1, "API Base URL", ctk.CTkEntry(api_card, height=34, corner_radius=8, font=font(12)))

        key_wrap = ctk.CTkFrame(api_card, fg_color="transparent")
        self.ent_api_key = ctk.CTkEntry(key_wrap, height=34, corner_radius=8, font=font(12), show="*")
        self.ent_api_key.pack(side="left", fill="x", expand=True)
        self.var_show_key = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            key_wrap,
            text="显示",
            width=46,
            variable=self.var_show_key,
            font=font(11),
            progress_color=C_PRIMARY,
            command=lambda: self.ent_api_key.configure(show="" if self.var_show_key.get() else "*"),
        ).pack(side="left", padx=(10, 0))
        _field(2, "API Key", key_wrap)

        self.ent_model = _field(3, "模型名称", ctk.CTkEntry(api_card, height=34, corner_radius=8, font=font(12)))
        self.ent_my_names = _field(
            4,
            "@我 识别名",
            ctk.CTkEntry(api_card, height=34, corner_radius=8, font=font(12), placeholder_text="逗号分隔，例如：小明, 微信昵称"),
        )

        param_row = ctk.CTkFrame(api_card, fg_color="transparent")
        ctk.CTkLabel(param_row, text="扫描间隔(s)", font=font(12), text_color=C_MUTED).pack(side="left")
        self.ent_interval = ctk.CTkEntry(param_row, width=62, height=30, corner_radius=8, font=font(12))
        self.ent_interval.pack(side="left", padx=(6, 14))
        ctk.CTkLabel(param_row, text="冷却(s)", font=font(12), text_color=C_MUTED).pack(side="left")
        self.ent_cooldown = ctk.CTkEntry(param_row, width=62, height=30, corner_radius=8, font=font(12))
        self.ent_cooldown.pack(side="left", padx=(6, 14))
        ctk.CTkLabel(param_row, text="超时(s)", font=font(12), text_color=C_MUTED).pack(side="left")
        self.ent_timeout = ctk.CTkEntry(param_row, width=62, height=30, corner_radius=8, font=font(12))
        self.ent_timeout.pack(side="left", padx=(6, 18))

        self.var_auto_switch = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            param_row, text="自动切入左栏红点", variable=self.var_auto_switch, font=font(12), progress_color=C_PRIMARY
        ).pack(side="left")
        _field(5, "运行参数", param_row)

        ctk.CTkFrame(api_card, height=6, fg_color="transparent").grid(row=6, column=0)

        # 默认人设卡片
        prompt_card = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        prompt_card.grid(row=2, column=0, sticky="nsew")
        prompt_card.grid_rowconfigure(1, weight=1)
        prompt_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            prompt_card,
            text="默认全局人设（仅当好友或群未设置专属人设时生效）",
            font=font(13, True),
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        self.txt_default_prompt = ctk.CTkTextbox(
            prompt_card,
            corner_radius=10,
            border_width=1,
            border_color=C_BORDER,
            fg_color=C_CARD_ALT,
            font=font(13),
            wrap="word",
        )
        self.txt_default_prompt.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))

        return page

    # ------------------------------------------------------------------
    # Page 4: 仿真沙盒
    # ------------------------------------------------------------------
    def _build_sandbox_page(self, parent: ctk.CTkFrame) -> ctk.CTkFrame:
        page = ctk.CTkFrame(parent, fg_color="transparent")
        page.grid_rowconfigure(2, weight=1)
        page.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        ctk.CTkLabel(hdr, text="仿真测试沙盒", font=font(20, True), text_color=C_TEXT).pack(side="left")
        ctk.CTkLabel(hdr, text="验证规则命中、@我过滤、独立人设与模型回复，绝不发到微信", font=font(12), text_color=C_MUTED).pack(
            side="left", padx=(12, 0), pady=(4, 0)
        )

        inp_card = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        inp_card.grid(row=1, column=0, sticky="ew", pady=(0, 12))

        row = ctk.CTkFrame(inp_card, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=14)

        self.var_sandbox_target = ctk.StringVar(value="")
        self.opt_sandbox_target = ctk.CTkOptionMenu(
            row,
            variable=self.var_sandbox_target,
            values=["暂无规则"],
            width=180,
            height=36,
            corner_radius=9,
            fg_color=C_SECONDARY,
            button_color=C_SECONDARY_HOVER,
            button_hover_color=C_SECONDARY_HOVER,
            text_color=C_TEXT,
            font=font(12, True),
        )
        self.opt_sandbox_target.pack(side="left", padx=(0, 10))

        self.ent_sandbox_msg = ctk.CTkEntry(
            row, height=36, corner_radius=9, font=font(13), placeholder_text="输入模拟收到的消息，例如：@小明 晚上吃啥"
        )
        self.ent_sandbox_msg.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.ent_sandbox_msg.insert(0, "@小明 晚上吃啥")
        self.ent_sandbox_msg.bind("<Return>", lambda _e: self._run_sandbox_test())

        self.btn_sandbox_run = ctk.CTkButton(
            row,
            text="▶  运行测试",
            width=116,
            height=36,
            corner_radius=9,
            fg_color=C_PRIMARY,
            hover_color=C_PRIMARY_HOVER,
            text_color="#FFFFFF",
            font=font(13, True),
            command=self._run_sandbox_test,
        )
        self.btn_sandbox_run.pack(side="right")

        out_card = ctk.CTkFrame(page, corner_radius=14, fg_color=C_CARD, border_width=1, border_color=C_BORDER)
        out_card.grid(row=2, column=0, sticky="nsew")
        out_card.grid_rowconfigure(0, weight=1)
        out_card.grid_columnconfigure(0, weight=1)

        self.txt_sandbox = ctk.CTkTextbox(
            out_card,
            corner_radius=10,
            fg_color=C_CARD_ALT,
            border_width=1,
            border_color=C_BORDER,
            font=font(13),
            wrap="word",
        )
        self.txt_sandbox.grid(row=0, column=0, sticky="nsew", padx=14, pady=14)
        self.txt_sandbox.insert("1.0", "选择一个测试对象并输入消息，点击「运行测试」即可预览真实回复效果。")

        return page

    # ------------------------------------------------------------------
    # 运行状态与日志刷新
    # ------------------------------------------------------------------
    def _append_log(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        self.log_queue.put(line)
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    def _classify_log_tag(self, line: str) -> str:
        if any(k in line for k in ("✅", "已保存", "已自动锁定")):
            return "ok"
        if any(k in line for k in ("❌", "🚫")):
            return "err"
        if any(k in line for k in ("⚠️", "⏸️", "🛑")):
            return "warn"
        if any(k in line for k in ("📩", "🔔", "🔍", "🎯")):
            return "in"
        if "📤" in line:
            return "out"
        if "⏭️" in line:
            return "muted"
        return ""

    def _poll_queues(self) -> None:
        try:
            while True:
                line = self.log_queue.get_nowait()
                tag = self._classify_log_tag(line)
                self.txt_log.configure(state=tk.NORMAL)
                if tag:
                    self.txt_log.insert(tk.END, line + "\n", tag)
                else:
                    self.txt_log.insert(tk.END, line + "\n")
                self.txt_log.see(tk.END)
                self.txt_log.configure(state=tk.DISABLED)
        except queue.Empty:
            pass

        latest = None
        try:
            while True:
                latest = self.status_queue.get_nowait()
        except queue.Empty:
            pass
        if latest is not None:
            short = latest.replace("已锁定 ", "")
            self.kpi_wx.configure(text=short[:18])
            self.lbl_side_wx.configure(text=f"● {latest}", text_color=C_PRIMARY if "已锁定" in latest else C_AMBER)

        self.after(120, self._poll_queues)

    def _clear_log(self) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _refresh_overview(self) -> None:
        api = self.cfg.get("api") or {}
        friends = [k for k, v in (self.cfg.get("friends") or {}).items() if isinstance(v, dict) and v.get("enabled", True)]
        groups = []
        for k, v in (self.cfg.get("groups") or {}).items():
            if isinstance(v, dict) and v.get("enabled", True):
                m = "@我" if (v.get("mode") or "mention_only") == "mention_only" else "全回"
                groups.append(f"{k}({m})")
        self.kpi_rules.configure(text=f"{len(friends)} 好友 · {len(groups)} 群聊")
        self.kpi_model.configure(text=str(api.get("model") or "未配置")[:20])
        parts = []
        if friends:
            parts.append("好友：" + "、".join(friends[:3]) + ("…" if len(friends) > 3 else ""))
        if groups:
            parts.append("群聊：" + "、".join(groups[:3]) + ("…" if len(groups) > 3 else ""))
        self.lbl_rules_detail.configure(text="   |   ".join(parts) if parts else "暂未启用任何白名单规则")

    def _refresh_wechat_status(self) -> None:
        hwnd, ver = find_wechat_hwnd()
        if not hwnd:
            self.kpi_wx.configure(text="未检测到", text_color=C_DANGER)
            self.lbl_side_wx.configure(text="● 未检测到 PC 微信\n请先登录微信", text_color=C_DANGER)
        elif is_window_minimized(hwnd):
            self.kpi_wx.configure(text=f"v{ver} · 已最小化", text_color=C_AMBER)
            self.lbl_side_wx.configure(text=f"● 微信 v{ver} 已最小化\n启动监听将自动拉起", text_color=C_AMBER)
        elif is_window_offscreen(hwnd):
            self.kpi_wx.configure(text=f"v{ver} · 离屏隐形", text_color=C_PRIMARY)
            self.lbl_side_wx.configure(text=f"● 微信 v{ver} 离屏隐形中\nHWND={hwnd}", text_color=C_PRIMARY)
        else:
            self.kpi_wx.configure(text=f"v{ver} · 已就绪", text_color=C_PRIMARY)
            self.lbl_side_wx.configure(text=f"● 微信 v{ver} 窗口就绪\nHWND={hwnd}", text_color=C_PRIMARY)

    def _save_quick_toggles(self) -> None:
        bot = self.cfg.setdefault("bot", {})
        bot["auto_lock_wechat_on_start"] = bool(self.var_auto_lock.get())
        bot["auto_hide_on_start"] = bool(self.var_auto_hide.get())
        self._persist_cfg("已更新启动选项")

    # ------------------------------------------------------------------
    # 监听启停 & 微信控制
    # ------------------------------------------------------------------
    def _toggle_listen(self) -> None:
        if self.is_running:
            if self.stop_event:
                self.stop_event.set()
            self.btn_toggle.configure(state="disabled", text="正在停止...")
            return

        self.cfg = self._load_cfg_safe()
        self.stop_event = threading.Event()
        dry = bool(self.var_dry_run.get())
        self.is_running = True
        self.kpi_state.configure(text="● 模拟运行中" if dry else "● 监听运行中", text_color=C_AMBER if dry else C_PRIMARY)
        self.btn_toggle.configure(text="⏹  停止监听", fg_color=C_DANGER, hover_color=C_DANGER_HOVER)

        def _worker():
            try:
                run_loop(
                    self.cfg_loader,
                    cli_dry_run=dry,
                    stop_event=self.stop_event,
                    log_fn=self._append_log,
                    status_fn=lambda s: self.status_queue.put(s),
                )
            except Exception as e:
                self._append_log(f"❌ 监听异常退出: {e}")
            finally:
                self.after(0, self._on_worker_stopped)

        self.worker_thread = threading.Thread(target=_worker, daemon=True)
        self.worker_thread.start()

    def _on_worker_stopped(self) -> None:
        self.is_running = False
        self.kpi_state.configure(text="● 已停止", text_color=C_AMBER)
        self.btn_toggle.configure(state="normal", text="▶  启动监听", fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER)
        self._refresh_wechat_status()

    def _on_hide_wechat(self) -> None:
        hwnd, ver = find_wechat_hwnd()
        if not hwnd:
            self._show_toast("未检测到 PC 微信窗口")
            return
        ensure_wechat_ready(hwnd, STATE_PATH, hide_offscreen=True)
        self._append_log(f"👻 已将微信窗口 (HWND={hwnd}, v{ver}) 隐藏至虚拟离屏。")
        self._refresh_wechat_status()
        self._show_toast("微信已隐藏到虚拟离屏")

    def _on_show_wechat(self) -> None:
        hwnd, ver = find_wechat_hwnd()
        if not hwnd:
            self._show_toast("未检测到 PC 微信窗口")
            return
        restore_window_onscreen(hwnd, STATE_PATH)
        self._append_log(f"🪟 已将微信窗口 (HWND={hwnd}, v{ver}) 还原到桌面。")
        self._refresh_wechat_status()
        self._show_toast("微信已还原到桌面")

    def _on_inspect_wechat(self) -> None:
        self._select_page("overview")
        self._append_log("🔍 正在诊断当前微信画面...")

        def _job():
            hwnd, ver = find_wechat_hwnd()
            if not hwnd:
                self._append_log("❌ 未找到 PC 微信主窗口。")
                return
            if is_window_minimized(hwnd):
                self._append_log(f"⏸️ 微信 HWND={hwnd} (v{ver}) 已最小化，请还原或点「离屏隐藏微信」。")
                return
            img, _rect, scale = grab_window_image(hwnd)
            if img is None:
                self._append_log("❌ 抓图失败。")
                return
            layout = compute_layout(img, scale=scale)
            title = extract_chat_title(ocr_roi(img, layout.roi_header()), layout)
            rules = RuleEngine(self.cfg_loader.get())
            target = rules.match_header(title)
            bubbles = parse_chat_bubbles(ocr_roi(img, layout.roi_chat()), img, layout)
            pending = extract_pending_incoming(bubbles)
            self._append_log(f"📐 诊断: HWND={hwnd} (v{ver}) {img.size} DPI={scale:.2f} | 顶栏={title!r}")
            if target:
                self._append_log(f"🎯 命中: [{target.kind}] {target.name} (mode={target.mode}) | 待回复={len(pending)}条")
                if pending:
                    ok, reason = rules.should_reply(target, pending)
                    self._append_log(f"🔎 触发判定: {ok} ({reason}) | 末尾={pending[-1][:45]!r}")
            else:
                self._append_log("🛡️ 当前会话不在启用白名单中（将被安全忽略）。")

        threading.Thread(target=_job, daemon=True).start()

    # ------------------------------------------------------------------
    # 规则页交互
    # ------------------------------------------------------------------
    def _refresh_rule_list(self) -> None:
        for child in self.rule_scroll.winfo_children():
            child.destroy()
        self.rule_items.clear()
        self.rule_cards.clear()

        for name, cfg in (self.cfg.get("friends") or {}).items():
            if isinstance(cfg, dict):
                self.rule_items.append(("friend", name))
                self._add_rule_card("friend", name, bool(cfg.get("enabled", True)), "好友")
        for name, cfg in (self.cfg.get("groups") or {}).items():
            if isinstance(cfg, dict):
                mode_tag = "群·@我" if (cfg.get("mode") or "mention_only") == "mention_only" else "群·全回"
                self.rule_items.append(("group", name))
                self._add_rule_card("group", name, bool(cfg.get("enabled", True)), mode_tag)

        if self.selected_rule in self.rule_cards:
            self._highlight_rule_card(self.selected_rule)
        elif self.rule_items:
            self._select_rule(self.rule_items[0])

    def _add_rule_card(self, kind: str, name: str, enabled: bool, badge: str) -> None:
        dot = "●" if enabled else "○"
        btn = ctk.CTkButton(
            self.rule_scroll,
            text=f" {dot}  [{badge}]  {name}",
            anchor="w",
            height=40,
            corner_radius=9,
            fg_color=C_CARD_ALT,
            hover_color=C_NAV_HOVER,
            text_color=C_TEXT if enabled else C_MUTED,
            font=font(12, enabled),
            command=lambda k=kind, n=name: self._select_rule((k, n)),
        )
        btn.pack(fill="x", pady=3, padx=2)
        self.rule_cards[(kind, name)] = btn

    def _highlight_rule_card(self, key: Tuple[str, str]) -> None:
        for k, btn in self.rule_cards.items():
            if k == key:
                btn.configure(fg_color=C_NAV_ACTIVE, text_color=C_NAV_ACTIVE_TEXT)
            else:
                bucket = self.cfg.get("friends" if k[0] == "friend" else "groups") or {}
                en = bool((bucket.get(k[1]) or {}).get("enabled", True))
                btn.configure(fg_color=C_CARD_ALT, text_color=C_TEXT if en else C_MUTED)

    def _select_rule(self, key: Tuple[str, str]) -> None:
        kind, name = key
        self.selected_rule = key
        self._highlight_rule_card(key)

        bucket = self.cfg.get("friends" if kind == "friend" else "groups") or {}
        item = bucket.get(name) or {}

        self.lbl_rule_title.configure(text=f"{'好友' if kind == 'friend' else '群聊'} · {name}")
        self.var_rule_enabled.set(bool(item.get("enabled", True)))
        self.txt_rule_prompt.delete("1.0", "end")
        self.txt_rule_prompt.insert("1.0", str(item.get("prompt") or ""))

        if kind == "group":
            self.frm_group_box.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 6))
            mode = str(item.get("mode") or "mention_only")
            self.var_group_mode.set("仅 @我 才回" if mode == "mention_only" else "群里每条都回")
            self.ent_group_triggers.delete(0, "end")
            self.ent_group_triggers.insert(0, ", ".join(item.get("extra_triggers") or []))
        else:
            self.frm_group_box.grid_forget()

    def _add_rule(self, kind: str) -> None:
        dlg = AddTargetDialog(self, kind)
        self.wait_window(dlg)
        name = dlg.result
        if not name:
            return
        bucket = self.cfg.setdefault("friends" if kind == "friend" else "groups", {})
        if name in bucket:
            self._show_toast(f"【{name}】已在规则列表中")
            return
        if kind == "friend":
            bucket[name] = {"enabled": True, "prompt": ""}
        else:
            bucket[name] = {"enabled": True, "mode": "mention_only", "extra_triggers": [], "prompt": ""}
        self.selected_rule = (kind, name)
        self._persist_cfg(f"已添加【{name}】")
        self._refresh_rule_list()
        self._select_rule((kind, name))

    def _delete_rule(self) -> None:
        if not self.selected_rule:
            return
        kind, name = self.selected_rule
        if not messagebox.askyesno("确认删除", f"确定删除规则【{name}】吗？"):
            return
        bucket = self.cfg.get("friends" if kind == "friend" else "groups") or {}
        bucket.pop(name, None)
        self.selected_rule = None
        self._persist_cfg(f"已删除【{name}】")
        self._refresh_rule_list()
        if not self.rule_items:
            self.lbl_rule_title.configure(text="在左侧选择一个好友或群聊")
            self.txt_rule_prompt.delete("1.0", "end")
            self.frm_group_box.grid_forget()

    def _save_current_rule(self) -> None:
        if not self.selected_rule:
            self._show_toast("请先选择一个好友或群聊")
            return
        kind, name = self.selected_rule
        bucket = self.cfg.setdefault("friends" if kind == "friend" else "groups", {})
        prompt = self.txt_rule_prompt.get("1.0", "end").strip()
        if kind == "friend":
            bucket[name] = {"enabled": bool(self.var_rule_enabled.get()), "prompt": prompt}
        else:
            raw_t = self.ent_group_triggers.get().replace("，", ",")
            triggers = [x.strip() for x in raw_t.split(",") if x.strip()]
            mode = "mention_only" if self.var_group_mode.get() == "仅 @我 才回" else "all"
            bucket[name] = {
                "enabled": bool(self.var_rule_enabled.get()),
                "mode": mode,
                "extra_triggers": triggers,
                "prompt": prompt,
            }
        if self._persist_cfg(f"已保存【{name}】规则（热生效）"):
            self._refresh_rule_list()
            self._append_log(f"💾 已保存规则【{name}】（独立人设已生效）")

    # ------------------------------------------------------------------
    # 设置页交互
    # ------------------------------------------------------------------
    def _apply_provider_preset(self, pname: str) -> None:
        base_url, model = PROVIDER_PRESETS[pname]
        self.ent_base_url.delete(0, "end")
        self.ent_base_url.insert(0, base_url)
        self.ent_model.delete(0, "end")
        self.ent_model.insert(0, model)
        self._show_toast(f"已填入 {pname} 接口与默认模型，记得核对 API Key 并保存")

    def _load_settings_into_ui(self) -> None:
        api = self.cfg.get("api") or {}
        bot = self.cfg.get("bot") or {}
        for ent, val in [
            (self.ent_base_url, str(api.get("base_url") or "")),
            (self.ent_api_key, str(api.get("api_key") or "")),
            (self.ent_model, str(api.get("model") or "")),
            (self.ent_my_names, ", ".join(bot.get("my_names") or [])),
            (self.ent_interval, str(bot.get("check_interval_seconds", 1.0))),
            (self.ent_cooldown, str(bot.get("cooldown_seconds", 3.0))),
            (self.ent_timeout, str(api.get("timeout_seconds", 20))),
        ]:
            ent.delete(0, "end")
            ent.insert(0, val)
        self.var_auto_switch.set(bool(bot.get("auto_switch_red_badge", True)))
        self.txt_default_prompt.delete("1.0", "end")
        self.txt_default_prompt.insert("1.0", str(self.cfg.get("default_prompt") or ""))

    def _save_settings(self) -> None:
        try:
            interval = max(0.5, float(self.ent_interval.get().strip()))
            cooldown = max(0.0, float(self.ent_cooldown.get().strip()))
            timeout = max(5.0, float(self.ent_timeout.get().strip()))
        except ValueError:
            messagebox.showerror("格式错误", "间隔、冷却和超时时间必须为数字。")
            return

        api = self.cfg.setdefault("api", {})
        api["base_url"] = self.ent_base_url.get().strip()
        api["api_key"] = self.ent_api_key.get().strip()
        api["model"] = self.ent_model.get().strip()
        api["timeout_seconds"] = timeout

        bot = self.cfg.setdefault("bot", {})
        raw_names = self.ent_my_names.get().replace("，", ",")
        bot["my_names"] = [x.strip() for x in raw_names.split(",") if x.strip()]
        bot["check_interval_seconds"] = interval
        bot["cooldown_seconds"] = cooldown
        bot["auto_switch_red_badge"] = bool(self.var_auto_switch.get())
        bot["auto_lock_wechat_on_start"] = bool(self.var_auto_lock.get())
        bot["auto_hide_on_start"] = bool(self.var_auto_hide.get())

        self.cfg["default_prompt"] = self.txt_default_prompt.get("1.0", "end").strip()
        if self._persist_cfg("全部设置已保存并热生效"):
            self._append_log("💾 已保存模型与全局设置")

    # ------------------------------------------------------------------
    # 沙盒测试
    # ------------------------------------------------------------------
    def _refresh_sandbox_targets(self) -> None:
        names = list((self.cfg.get("friends") or {}).keys()) + list((self.cfg.get("groups") or {}).keys())
        if not names:
            names = ["暂无规则"]
        self.opt_sandbox_target.configure(values=names)
        if self.var_sandbox_target.get() not in names:
            self.var_sandbox_target.set(names[0])

    def _run_sandbox_test(self) -> None:
        target_name = self.var_sandbox_target.get().strip()
        msg = self.ent_sandbox_msg.get().strip()
        if not target_name or target_name == "暂无规则" or not msg:
            self._show_toast("请先选择对象并输入测试消息")
            return
        self.btn_sandbox_run.configure(state="disabled", text="测试中...")
        self.txt_sandbox.delete("1.0", "end")
        self.txt_sandbox.insert("1.0", "正在判定规则并调用模型...\n")

        def _job():
            cfg = self.cfg_loader.get()
            rules = RuleEngine(cfg)
            target = rules.match_header(target_name)
            lines = []
            if not target:
                lines.append(f"❌ 【{target_name}】未启用或未命中规则（请先在「好友与群规则」里打开启用开关）。")
            else:
                ok, reason = rules.should_reply(target, [msg])
                mode_zh = "仅 @我 才回" if target.mode == "mention_only" else "每条都回"
                lines.append(f"测试对象：[{('好友' if target.kind == 'friend' else '群聊')}] {target.name}  ({mode_zh})")
                lines.append(f"触发结果：{'✅ 触发回复' if ok else '⏭️ 忽略不回'} — {reason}")
                lines.append(f"生效人设：{target.prompt}\n")
                if ok:
                    reply, err = LLMClient().generate(
                        cfg.get("api") or {}, target.name, target.prompt, msg, is_group=(target.kind == "group")
                    )
                    if err:
                        lines.append(f"⚠️ 接口调用失败：{err}")
                    else:
                        lines.append("─" * 44)
                        lines.append(f"🤖 AI 模拟回复（未发送到微信）：\n\n{reply}")

            def _done():
                self.txt_sandbox.delete("1.0", "end")
                self.txt_sandbox.insert("1.0", "\n".join(lines))
                self.btn_sandbox_run.configure(state="normal", text="▶  运行测试")

            self.after(0, _done)

        threading.Thread(target=_job, daemon=True).start()

    def _on_close(self) -> None:
        if self.stop_event:
            self.stop_event.set()
        hwnd, _ = find_wechat_hwnd()
        if hwnd and is_window_offscreen(hwnd):
            if messagebox.askyesno("还原微信窗口", "微信当前处于离屏隐形状态，关闭工作台前要把微信还原到桌面吗？"):
                restore_window_onscreen(hwnd, STATE_PATH)
        self.destroy()


def main() -> None:
    import sys

    enable_dpi_awareness()
    if "--self-test" in sys.argv:
        import faulthandler

        trace_path = os.path.join(os.path.dirname(CONFIG_PATH), ".selftest_trace.log")
        tf = open(trace_path, "w", encoding="utf-8")
        faulthandler.enable(tf)

        def _t(msg: str) -> None:
            tf.write(msg + "\n")
            tf.flush()

        _t("1: creating WorkbenchApp")
        app = WorkbenchApp()
        _t("2: withdraw + update")
        app.withdraw()
        app.update_idletasks()
        _t("3: importing get_ocr_engine")
        from wx_vision import get_ocr_engine

        _t("4: init RapidOCR")
        engine = get_ocr_engine()
        assert engine is not None
        _t("5: destroying app")
        app.destroy()
        _t("6: DONE")
        tf.close()
        with open(os.path.join(os.path.dirname(CONFIG_PATH), ".selftest_ok"), "w", encoding="utf-8") as f:
            f.write("OK")
        return
    app = WorkbenchApp()
    app.mainloop()


if __name__ == "__main__":
    main()
