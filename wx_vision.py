# -*- coding: utf-8 -*-
"""视觉感知模块：自适应分割线、ROI 裁剪 OCR、顶栏提取、气泡解析、红点锚定与发送验收。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

_OCR_ENGINE = None

SYSTEM_TIME_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|(?:昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天])\s*\d{1,2}:\d{2}|"
    r"\d{4}年\d{1,2}月\d{1,2}日.*|\d{1,2}月\d{1,2}日.*)$"
)
VOICE_DURATION_RE = re.compile(r'^\s*(\d{1,2})\s*["”\'’″′]{1,2}\s*$')
HEADER_NOISE_SYMBOL_RE = re.compile(r"^[+＋⊕⊗×○◯●•·\-_—=<>|/\\()\[\]{}?？!！]+$")
HEADER_NOISE_WORDS = {
    "最小化", "最大化", "关闭", "设置", "聊天信息", "搜索", "表情",
    "发送", "文件", "截图", "语音聊天", "视频聊天", "…", "...", "口", "-", "x", "X",
}
BUILTIN_IGNORED_TEXTS = (
    "按住鼠标", "语音输入文字", "按住说话", "按Enter发送", "发送(S)",
    "查看更多消息", "以下为新消息", "置顶聊天", "重新编辑", "你撤回了一条消息",
    "对方撤回了一条消息", "转换中",
)


@dataclass
class Layout:
    sidebar_w: int
    chat_start_x: int
    titlebar_h: int
    header_h: int
    input_h: int
    width: int
    height: int

    def roi_header(self) -> Tuple[int, int, int, int]:
        y1 = max(0, self.titlebar_h + 2) if (0 < self.titlebar_h < self.header_h - 18) else 0
        x1 = min(self.width - 8, self.chat_start_x + 4)
        x2 = min(self.width, self.chat_start_x + int(0.80 * (self.width - self.chat_start_x)))
        y2 = min(self.height, self.header_h + 6)
        return (x1, y1, max(x1 + 10, x2), max(y1 + 10, y2))

    def roi_sidebar(self) -> Tuple[int, int, int, int]:
        x1 = max(0, self.sidebar_w - 4)
        x2 = min(self.width, self.chat_start_x + 4)
        y1 = max(0, self.header_h)
        y2 = max(y1 + 10, self.height - 8)
        return (x1, y1, max(x1 + 10, x2), y2)

    def roi_chat(self) -> Tuple[int, int, int, int]:
        x1 = min(self.width - 8, self.chat_start_x + 4)
        y1 = max(0, self.header_h + 4)
        y2 = max(y1 + 20, self.height - int(self.input_h * 0.72))
        return (x1, y1, self.width, y2)

    def input_click_point(self) -> Tuple[int, int]:
        x = int(self.chat_start_x + 0.40 * (self.width - self.chat_start_x))
        y = int(self.height - self.input_h * 0.55)
        return (x, y)


def get_ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _find_vertical_divider(
    arr: np.ndarray, x_min: int, x_max: int, y_min: int, y_max: int
) -> Optional[int]:
    """在指定垂直带内寻找颜色阶跃最均匀且显著的纵向分割线 X。"""
    H, W = arr.shape[:2]
    x1 = max(4, min(W - 5, x_min))
    x2 = max(x1 + 2, min(W - 4, x_max))
    y1 = max(0, min(H - 10, y_min))
    y2 = max(y1 + 10, min(H, y_max))
    if x2 - x1 < 4 or y2 - y1 < 30:
        return None

    strip = arr[y1:y2, x1 - 3 : x2 + 4].astype(np.float32)
    # 左右 3px 差值 + 连续性得分（对深色/浅色主题都敏感）
    left_side = strip[:, :-6, :]
    right_side = strip[:, 6:, :]
    center = strip[:, 3:-3, :]

    step_diff = np.mean(np.abs(right_side - left_side), axis=2)  # (h, w)
    line_diff = np.mean(np.abs(center - 0.5 * (left_side + right_side)), axis=2)
    combined = np.maximum(step_diff, line_diff * 1.4)

    # 统计每列有多少比例的行存在明显边界 (>= 4.5)
    continuity = np.mean(combined >= 4.5, axis=0)
    median_strength = np.median(combined, axis=0)
    score = continuity * (median_strength + 1.0)

    best_idx = int(np.argmax(score))
    if continuity[best_idx] < 0.65 or median_strength[best_idx] < 3.5:
        return None
    return x1 + best_idx


def _find_horizontal_dividers(
    arr: np.ndarray, x_min: int, x_max: int, y_min: int, y_max: int
) -> List[Tuple[int, float, float]]:
    """返回 [(y, score, continuity), ...] 按 y 升序排列的横向分割线候选。"""
    H, W = arr.shape[:2]
    x1 = max(0, min(W - 10, x_min))
    x2 = max(x1 + 10, min(W, x_max))
    y1 = max(4, min(H - 5, y_min))
    y2 = max(y1 + 2, min(H - 4, y_max))
    if y2 - y1 < 4 or x2 - x1 < 40:
        return []

    strip = arr[y1 - 2 : y2 + 3, x1:x2].astype(np.float32)
    above = strip[:-4, :, :]
    below = strip[4:, :, :]
    mid = strip[2:-2, :, :]

    step_diff = np.mean(np.abs(below - above), axis=2)
    line_diff = np.mean(np.abs(mid - 0.5 * (above + below)), axis=2)
    combined = np.maximum(step_diff, line_diff * 1.5)

    continuity = np.mean(combined >= 3.8, axis=1)
    median_strength = np.median(combined, axis=1)
    scores = continuity * (median_strength + 1.0)

    peaks: List[Tuple[int, float, float]] = []
    n = len(scores)
    for i in range(n):
        if continuity[i] < 0.65 or median_strength[i] < 2.8:
            continue
        lo, hi = max(0, i - 6), min(n, i + 7)
        if scores[i] >= np.max(scores[lo:hi]):
            y = y1 + i
            if not peaks or (y - peaks[-1][0]) >= 14:
                peaks.append((y, float(scores[i]), float(continuity[i])))
            elif scores[i] > peaks[-1][1]:
                peaks[-1] = (y, float(scores[i]), float(continuity[i]))
    return peaks


def compute_layout(img: Image.Image, scale: float = 1.0) -> Layout:
    """结合比例基线与视觉分割线投影，自适应微信 3.x / 4.x 与任意窗口尺寸。"""
    W, H = img.size
    s = max(1.0, float(scale or 1.0))

    sidebar_w = max(55, int(0.065 * W))
    chat_start_x = max(280, int(0.32 * W))
    titlebar_h = 0
    header_h = max(70, int(0.11 * H))
    input_h = min(240, max(140, int(0.20 * H)))

    arr = np.asarray(img)
    if arr.ndim == 3 and W >= 300 and H >= 200:
        # 1. 最左图标栏右边线 sidebar_w
        det_sb = _find_vertical_divider(
            arr,
            x_min=max(36, int(36 * s)),
            x_max=min(int(0.16 * W), int(140 * s)),
            y_min=int(0.15 * H),
            y_max=int(0.88 * H),
        )
        if det_sb is not None:
            sidebar_w = det_sb

        # 2. 会话列表与聊天区分界线 chat_start_x
        det_chat = _find_vertical_divider(
            arr,
            x_min=max(sidebar_w + int(120 * s), int(0.18 * W)),
            x_max=int(0.75 * W),
            y_min=int(0.15 * H),
            y_max=int(0.88 * H),
        )
        if det_chat is not None:
            chat_start_x = det_chat

        rx1 = min(W - 20, chat_start_x + 24)
        rx2 = max(rx1 + 20, W - 24)

        # 3. 顶栏分割线（兼容微信 4.x 顶部控制条 + 顶栏双横线）
        h_peaks = _find_horizontal_dividers(
            arr, rx1, rx2, y_min=int(24 * s), y_max=min(int(0.24 * H), int(150 * s))
        )
        valid_h = [p for p in h_peaks if 24 <= p[0] <= int(0.22 * H)]
        if len(valid_h) == 1:
            header_h = valid_h[0][0]
            titlebar_h = 0
        elif len(valid_h) >= 2:
            top_y = valid_h[0][0]
            lower = [p for p in valid_h[1:] if (p[0] - top_y) >= max(24, int(24 * s))]
            if lower and top_y <= int(52 * s):
                titlebar_h = top_y
                header_h = max(lower, key=lambda p: p[1])[0]
            else:
                header_h = max(valid_h, key=lambda p: p[1])[0]

        # 4. 聊天区与底部输入框分割线
        in_peaks = _find_horizontal_dividers(
            arr, rx1, rx2, y_min=max(header_h + 100, int(0.35 * H)), y_max=H - max(60, int(0.06 * H))
        )
        if in_peaks:
            best_in = max(in_peaks, key=lambda p: p[1])[0]
            cand_in_h = H - best_in
            if max(60, int(0.06 * H)) <= cand_in_h <= int(0.55 * H) and (header_h + cand_in_h) < H - 100:
                input_h = cand_in_h

    # 几何护栏
    if not (sidebar_w < chat_start_x - 80 and chat_start_x < W - 120 and (header_h + input_h) < H - 100):
        sidebar_w = max(55, int(0.065 * W))
        chat_start_x = max(280, int(0.32 * W))
        titlebar_h = 0
        header_h = max(70, int(0.11 * H))
        input_h = min(240, max(140, int(0.20 * H)))

    return Layout(
        sidebar_w=sidebar_w,
        chat_start_x=chat_start_x,
        titlebar_h=titlebar_h,
        header_h=header_h,
        input_h=input_h,
        width=W,
        height=H,
    )


def ocr_roi(img: Image.Image, box: Tuple[int, int, int, int]) -> List[Tuple[List[List[float]], str, float]]:
    """对局部 ROI 做 OCR，并将识别框坐标回投到整窗像素坐标系。"""
    x1, y1, x2, y2 = box
    if x2 <= x1 + 4 or y2 <= y1 + 4:
        return []
    crop = img.crop((x1, y1, x2, y2))
    engine = get_ocr_engine()
    res, _ = engine(np.asarray(crop))
    if not res:
        return []
    mapped = []
    for pts, text, score in res:
        shifted = [[float(p[0]) + x1, float(p[1]) + y1] for p in pts]
        mapped.append((shifted, str(text), float(score)))
    return mapped


def extract_chat_title(header_ocr: list, layout: Layout) -> str:
    """从顶栏 OCR 提取干净的联系人/群聊标题，过滤右侧按钮与 ? 等图标误识噪音。"""
    cands = []
    max_x = layout.chat_start_x + int(0.78 * (layout.width - layout.chat_start_x))
    for pts, txt, _sc in header_ocr:
        left = min(p[0] for p in pts)
        cx = (pts[0][0] + pts[1][0]) / 2.0
        cy = (pts[0][1] + pts[2][1]) / 2.0
        t = txt.strip()
        if not t:
            continue
        if not (left >= layout.chat_start_x + 2 and cx <= max_x and layout.titlebar_h <= cy <= layout.header_h):
            continue
        if HEADER_NOISE_SYMBOL_RE.fullmatch(t) or t in HEADER_NOISE_WORDS:
            continue
        cands.append((cx, t))
    cands.sort(key=lambda item: item[0])
    return " ".join(t for _, t in cands).strip()


def has_red_badge(arr: np.ndarray, pts: list, layout: Layout, scale: float = 1.0) -> bool:
    """检测会话文字左侧头像右上角是否存在微信亮红色未读圆点。"""
    s = max(1.0, float(scale or 1.0))
    left_x = min(p[0] for p in pts)
    top_y = min(p[1] for p in pts)

    x1 = max(layout.sidebar_w, int(round(left_x - 38.0 * s)))
    x2 = max(x1, int(round(left_x - 3.0 * s)))
    y1 = max(0, int(round(top_y - 18.0 * s)))
    y2 = min(layout.height, int(round(top_y + 8.0 * s)))
    patch = arr[y1:y2, x1:x2]
    if patch.size == 0:
        return False

    min_px = max(14, int(round(14.0 * s * s)))
    r = patch[:, :, 0].astype(int)
    g = patch[:, :, 1].astype(int)
    b = patch[:, :, 2].astype(int)
    mask = (r >= 200) & (g <= 110) & (b <= 110) & (r > g + 65)
    return int(np.sum(mask)) >= min_px


def parse_chat_bubbles(
    chat_ocr: list, img: Image.Image, layout: Layout
) -> List[Dict]:
    """区分左侧对方气泡与右侧我方绿底气泡，合并同一气泡多行文字。"""
    arr = np.asarray(img)
    W, H = img.size
    lines = []

    for pts, txt, _sc in chat_ocr:
        t = txt.strip()
        if not t:
            continue
        if any(bad in t for bad in BUILTIN_IGNORED_TEXTS):
            continue
        if SYSTEM_TIME_RE.match(t):
            continue
        if t in ("昨天", "前天", "今天", "刚刚", "发送") or "拍了拍" in t:
            continue
        m_vd = VOICE_DURATION_RE.match(t)
        if m_vd and 1 <= int(m_vd.group(1)) <= 60:
            continue

        cx = (pts[0][0] + pts[1][0]) / 2.0
        cy = (pts[0][1] + pts[2][1]) / 2.0
        if not (cx > layout.chat_start_x + 15 and (layout.header_h + 12) < cy < (H - int(layout.input_h * 0.72))):
            continue

        x1 = max(0, int(min(p[0] for p in pts) - 14))
        x2 = min(W, int(max(p[0] for p in pts) + 14))
        y1 = max(0, int(min(p[1] for p in pts) - 8))
        y2 = min(H, int(max(p[1] for p in pts) + 8))
        patch = arr[y1:y2, x1:x2]
        if patch.size == 0:
            continue
        r = patch[:, :, 0].astype(int)
        g = patch[:, :, 1].astype(int)
        b = patch[:, :, 2].astype(int)
        has_green = int(np.sum((g > r + 18) & (g > b + 18) & (g > 45))) > 15

        box_left = min(p[0] for p in pts)
        is_incoming = (not has_green) and (box_left < layout.chat_start_x + int(0.58 * (W - layout.chat_start_x)))
        lines.append((cy, box_left, is_incoming, t))

    lines.sort(key=lambda x: (round(x[0] / 14.0), x[1]))

    bubbles: List[Dict] = []
    for cy, _left, is_inc, text in lines:
        if bubbles and bubbles[-1]["is_incoming"] == is_inc and abs(cy - bubbles[-1]["last_y"]) < 38:
            bubbles[-1]["text"] += "\n" + text
            bubbles[-1]["last_y"] = cy
        else:
            bubbles.append({"is_incoming": is_inc, "first_y": cy, "last_y": cy, "text": text})
    return bubbles


def extract_pending_incoming(bubbles: List[Dict]) -> List[str]:
    """提取最后一条我方绿底气泡之后的全部对方未回复消息列表。"""
    if not bubbles:
        return []
    last_me = -1
    for i in range(len(bubbles) - 1, -1, -1):
        if not bubbles[i]["is_incoming"]:
            last_me = i
            break
    tail = bubbles[last_me + 1 :] if last_me >= 0 else bubbles
    return [b["text"].strip() for b in tail if b["is_incoming"] and b["text"].strip()]


def verify_green_bubble_spawned(
    img_pre: Optional[Image.Image], img_post: Optional[Image.Image], layout: Layout
) -> Optional[bool]:
    """对比发送前后右侧聊天区新增绿底像素。返回 True=成功, False=未发出去, None=画面无法判定。"""
    if img_pre is None or img_post is None:
        return None
    a1, a2 = np.asarray(img_pre), np.asarray(img_post)
    if a1.shape != a2.shape or a1.max() <= 10 or a2.max() <= 10:
        return None
    H, W = a2.shape[:2]
    y1 = max(0, layout.header_h + 8)
    y2 = min(H, max(y1 + 1, H - layout.input_h + 6))
    x1 = min(W - 1, max(0, int(layout.chat_start_x + 0.35 * (W - layout.chat_start_x))))
    x2 = min(W, max(x1 + 1, W - 10))

    def _green_mask(p):
        r, g, b = p[:, :, 0].astype(int), p[:, :, 1].astype(int), p[:, :, 2].astype(int)
        return (g > r + 18) & (g > b + 18) & (g > 45)

    m1 = _green_mask(a1[y1:y2, x1:x2])
    m2 = _green_mask(a2[y1:y2, x1:x2])
    spawned = m2 & (~m1)
    if int(np.sum(spawned)) >= 50 and int(np.sum(np.sum(spawned, axis=1) >= 8)) >= 4:
        return True
    # 兜底：底部 100px 绿底显著增加
    by1 = max(y1, y2 - 100)
    if int(np.sum(m2[by1 - y1 :])) - int(np.sum(m1[by1 - y1 :])) >= 40:
        return True
    return False
