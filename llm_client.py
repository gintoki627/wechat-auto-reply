# -*- coding: utf-8 -*-
"""OpenAI 兼容大模型客户端：支持重试、超时、独立上下文记忆与输出清洗。"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Tuple

import requests


def clean_reply_text(text: str) -> str:
    if not text:
        return ""
    # 剥离思考模型的 <think>...</think>
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<think>.*$", "", text, flags=re.DOTALL | re.IGNORECASE)
    # 剥离常见 Markdown 符号
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = text.strip()
    if len(text) >= 2 and ((text[0] == '"' and text[-1] == '"') or (text[0] == "“" and text[-1] == "”")):
        text = text[1:-1].strip()
    return text


class LLMClient:
    def __init__(self) -> None:
        self._history: Dict[str, List[Dict[str, str]]] = {}

    def clear_history(self, target_name: str) -> None:
        self._history.pop(target_name, None)

    def record_turn(self, target_name: str, user_msg: str, reply: str, max_turns: int = 6) -> None:
        hist = self._history.setdefault(target_name, [])
        hist.append({"role": "user", "content": user_msg})
        hist.append({"role": "assistant", "content": reply})
        max_items = max(2, int(max_turns) * 2)
        if len(hist) > max_items:
            self._history[target_name] = hist[-max_items:]

    def generate(
        self,
        api_cfg: Dict[str, Any],
        target_name: str,
        system_prompt: str,
        user_content: str,
        is_group: bool = False,
    ) -> Tuple[str, str]:
        """调用 OpenAI 兼容接口生成回复，返回 (reply_text, error_msg)。"""
        base_url = str(api_cfg.get("base_url") or "").strip().rstrip("/")
        api_key = str(api_cfg.get("api_key") or "").strip()
        model = str(api_cfg.get("model") or "").strip()
        temperature = float(api_cfg.get("temperature", 0.7))
        timeout = float(api_cfg.get("timeout_seconds", 20))
        max_retries = max(0, int(api_cfg.get("max_retries", 2)))

        if not base_url or not api_key or not model:
            return "", "config.json 中 api.base_url / api_key / model 未配置完整"

        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        scene_hint = (
            f"当前在微信群【{target_name}】中，收到以下新消息，请直接输出你要发到群里的回复："
            if is_group
            else f"当前在和微信好友【{target_name}】私聊，对方发来以下消息，请直接输出回复："
        )
        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(self._history.get(target_name, []))
        messages.append({"role": "user", "content": f"{scene_hint}\n{user_content}"})

        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }

        last_err = ""
        for attempt in range(max_retries + 1):
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
                if resp.status_code == 200:
                    data = resp.json()
                    raw = data["choices"][0]["message"]["content"]
                    cleaned = clean_reply_text(raw)
                    if cleaned:
                        return cleaned, ""
                    last_err = "模型返回了空内容"
                else:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:180]}"
                    if resp.status_code in (401, 403, 404):
                        break  # 认证或模型名错误无需重试
            except Exception as e:
                last_err = f"请求异常: {e}"

            if attempt < max_retries:
                time.sleep(1.5 * (attempt + 1))

        return "", last_err
