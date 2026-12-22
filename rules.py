# -*- coding: utf-8 -*-
"""规则引擎：好友/群严格匹配、@我 触发判定、独立人设解析（不串台）、去重与冷却。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

GROUP_KEYWORDS_RE = re.compile(r"群聊|交流群|互助群|通知群|工作群|家族群|同乡群|部门群")
GROUP_COUNT_RE = re.compile(r"\s*[\(（]\s*\d+\s*[\)）]\s*$")
TYPING_SUFFIX_RE = re.compile(r"(?:\s*[·•]\s*输入中[.…]*|\s+(?:对方)?正在输入[.…]*)$")
UNREAD_PREFIX_RE = re.compile(r"^\d{1,2}(?=[^\d])")


@dataclass
class MatchedTarget:
    name: str
    kind: str  # "friend" | "group"
    prompt: str
    mode: str  # "all" | "mention_only"
    extra_triggers: List[str]


def normalize_name(text: str) -> str:
    t = str(text or "").strip().lower()
    t = re.sub(r"\s+", "", t)
    t = t.replace("0", "o").replace("1", "l").replace("i", "l")
    return re.sub(r"[\^_\~\-\.\,\'\"\`\*\#\@\!\:\;\|\/\\?？]", "", t)


def strip_group_suffix(text: str) -> str:
    t = TYPING_SUFFIX_RE.sub("", str(text or "").strip()).strip()
    return GROUP_COUNT_RE.sub("", t).strip()


def looks_like_group(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    if GROUP_KEYWORDS_RE.search(t):
        return True
    if GROUP_COUNT_RE.search(t):
        return True
    first = re.split(r"\s+", t, maxsplit=1)[0]
    if GROUP_COUNT_RE.search(first):
        return True
    return False


class ConfigLoader:
    """带文件修改时间检测的热加载配置器（永远只读，绝不覆盖用户的 config.json）。"""

    def __init__(self, path: str):
        self.path = path
        self._mtime: float = -1.0
        self._data: Dict[str, Any] = {}

    def get(self) -> Dict[str, Any]:
        try:
            mtime = os.path.getmtime(self.path)
            if mtime != self._mtime:
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self._data = loaded
                    self._mtime = mtime
        except Exception:
            pass
        return self._data


class RuleEngine:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg

    def _blacklist(self) -> List[str]:
        return [b.strip() for b in (self.cfg.get("blacklist") or []) if isinstance(b, str) and b.strip()]

    def is_blacklisted(self, text: str) -> bool:
        t = str(text or "").strip()
        if not t:
            return True
        return any(b in t for b in self._blacklist())

    def _resolve_prompt(self, item_cfg: Dict[str, Any]) -> str:
        """独立人设解析：专属 prompt 非空时完全覆盖默认 prompt，彻底杜绝人设串台！"""
        custom = str(item_cfg.get("prompt") or "").strip()
        if custom:
            return custom
        return str(self.cfg.get("default_prompt") or "").strip()

    def match_header(self, title: str) -> Optional[MatchedTarget]:
        """根据右栏顶栏标题精确匹配已启用的好友或群规则。"""
        raw = str(title or "").strip()
        if not raw or self.is_blacklisted(raw):
            return None

        # 1. 先查已启用群聊（自动剥离末尾 (人数) 括号）
        base_group = normalize_name(strip_group_suffix(raw))
        groups = self.cfg.get("groups") or {}
        if isinstance(groups, dict):
            for gname, gcfg in groups.items():
                if not isinstance(gname, str) or not isinstance(gcfg, dict):
                    continue
                if not gcfg.get("enabled", True):
                    continue
                if base_group and base_group == normalize_name(strip_group_suffix(gname)):
                    mode = str(gcfg.get("mode") or "mention_only").strip().lower()
                    if mode not in ("all", "mention_only"):
                        mode = "mention_only"
                    triggers = [
                        str(x).strip()
                        for x in (gcfg.get("extra_triggers") or [])
                        if isinstance(x, str) and x.strip()
                    ]
                    return MatchedTarget(
                        name=gname.strip(),
                        kind="group",
                        prompt=self._resolve_prompt(gcfg),
                        mode=mode,
                        extra_triggers=triggers,
                    )

        # 未命中的群聊一律硬拦截，防止误入好友规则
        if looks_like_group(raw):
            return None

        # 2. 再查已启用好友（严格全等，兼容 "... / …" 长名截断）
        clean_title = TYPING_SUFFIX_RE.sub("", raw).strip()
        has_ellipsis = bool(re.search(r"(?:\.{2,}|…+)$", clean_title))
        stem = re.sub(r"(?:\.{2,}|…+)$", "", clean_title).strip() if has_ellipsis else clean_title
        norm_title = normalize_name(clean_title)
        norm_stem = normalize_name(stem)

        friends = self.cfg.get("friends") or {}
        if isinstance(friends, dict):
            for fname, fcfg in friends.items():
                if not isinstance(fname, str) or not isinstance(fcfg, dict):
                    continue
                if not fcfg.get("enabled", True):
                    continue
                norm_f = normalize_name(fname)
                if not norm_f:
                    continue
                if norm_title == norm_f:
                    return MatchedTarget(
                        name=fname.strip(),
                        kind="friend",
                        prompt=self._resolve_prompt(fcfg),
                        mode="all",
                        extra_triggers=[],
                    )
                if has_ellipsis and len(norm_stem) >= 3 and norm_f.startswith(norm_stem) and len(norm_f) > len(norm_stem):
                    return MatchedTarget(
                        name=fname.strip(),
                        kind="friend",
                        prompt=self._resolve_prompt(fcfg),
                        mode="all",
                        extra_triggers=[],
                    )
        return None

    def match_sidebar_item(self, text: str) -> Optional[MatchedTarget]:
        """根据左栏会话项文字匹配白名单好友或群（兼容行首未读数、消息预览）。"""
        raw = str(text or "").strip()
        if not raw or self.is_blacklisted(raw):
            return None

        variants = [raw]
        stripped = UNREAD_PREFIX_RE.sub("", raw).strip()
        if stripped and stripped != raw:
            variants.append(stripped)

        # 提取所有启用的群与好友候选
        candidates: List[Tuple[str, str, Dict[str, Any]]] = []
        for gname, gcfg in (self.cfg.get("groups") or {}).items():
            if isinstance(gname, str) and isinstance(gcfg, dict) and gcfg.get("enabled", True):
                candidates.append((gname.strip(), "group", gcfg))
        for fname, fcfg in (self.cfg.get("friends") or {}).items():
            if isinstance(fname, str) and isinstance(fcfg, dict) and fcfg.get("enabled", True):
                candidates.append((fname.strip(), "friend", fcfg))

        for var in variants:
            head_token = re.split(r"\s+", var, maxsplit=1)[0]
            norm_var = normalize_name(var)
            norm_head = normalize_name(strip_group_suffix(head_token))

            for cname, kind, item_cfg in candidates:
                norm_c = normalize_name(strip_group_suffix(cname) if kind == "group" else cname)
                if not norm_c:
                    continue
                if kind == "friend" and looks_like_group(head_token):
                    continue

                matched = False
                if norm_var == norm_c or norm_head == norm_c:
                    matched = True
                elif len(norm_c) >= 2 and norm_var.startswith(norm_c):
                    # 防止短名越配长名（如 "张三" 误配 "张三丰"）：要求紧随空白或非中英数字字符
                    m = re.match(re.escape(cname), var, re.IGNORECASE)
                    if m:
                        tail = var[m.end() :]
                        if not tail or not re.match(r"[0-9A-Za-z\u4e00-\u9fff_\-\.]", tail[0]):
                            matched = True
                if matched:
                    mode = str(item_cfg.get("mode") or ("mention_only" if kind == "group" else "all")).lower()
                    triggers = [
                        str(x).strip()
                        for x in (item_cfg.get("extra_triggers") or [])
                        if isinstance(x, str) and x.strip()
                    ]
                    return MatchedTarget(
                        name=cname,
                        kind=kind,
                        prompt=self._resolve_prompt(item_cfg),
                        mode=mode if mode in ("all", "mention_only") else "mention_only",
                        extra_triggers=triggers,
                    )
        return None

    def should_reply(self, target: MatchedTarget, incoming_messages: List[str]) -> Tuple[bool, str]:
        """判断当前未读消息列表是否满足触发条件。返回 (should_reply, reason)。"""
        if not incoming_messages:
            return False, "无待回复消息"
        if target.kind == "friend" or target.mode == "all":
            return True, "全量回复模式"

        # 群聊 mention_only（@我才回）
        my_names = [
            str(n).strip()
            for n in ((self.cfg.get("bot") or {}).get("my_names") or [])
            if isinstance(n, str) and n.strip()
        ]
        joined = "\n".join(incoming_messages)

        # 1. 匹配 @我的名字（兼容半角 @ / 全角 ＠、中间空格或 \u2005 微信特殊空格）
        for name in my_names:
            pattern = re.compile(r"[@＠][\s\u2005]*" + re.escape(name), re.IGNORECASE)
            if pattern.search(joined):
                return True, f"命中 @{name}"

        # 2. 匹配用户自定义额外触发词（如特定外号或 "@所有人"）
        for kw in target.extra_triggers:
            if kw.lower() in joined.lower():
                return True, f"命中触发词「{kw}」"

        return False, "群聊未 @我，已忽略"


class ReplyGuard:
    """消息指纹去重与冷却控制，防止重复回复或刷屏。"""

    def __init__(self) -> None:
        self._last_fp: Dict[str, str] = {}
        self._last_reply_ts: Dict[str, float] = {}

    @staticmethod
    def fingerprint(target_name: str, messages: List[str]) -> str:
        raw = f"{target_name}||" + "\n".join(m.strip() for m in messages if m.strip())
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def is_duplicate(self, target_name: str, messages: List[str]) -> bool:
        fp = self.fingerprint(target_name, messages)
        return self._last_fp.get(target_name) == fp

    def in_cooldown(self, target_name: str, cooldown_seconds: float) -> bool:
        last_ts = self._last_reply_ts.get(target_name, 0.0)
        return (time.time() - last_ts) < max(0.0, float(cooldown_seconds))

    def mark_seen(self, target_name: str, messages: List[str], replied: bool = False) -> None:
        self._last_fp[target_name] = self.fingerprint(target_name, messages)
        if replied:
            self._last_reply_ts[target_name] = time.time()
