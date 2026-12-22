# -*- coding: utf-8 -*-
"""wxauto 精简定制版主入口：按规则自动回复指定好友与指定群（支持 @我 才回）。"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from datetime import datetime
from typing import Callable, Optional

import numpy as np

from llm_client import LLMClient
from rules import ConfigLoader, MatchedTarget, ReplyGuard, RuleEngine
from wx_vision import (
    compute_layout,
    extract_chat_title,
    extract_pending_incoming,
    has_red_badge,
    ocr_roi,
    parse_chat_bubbles,
    verify_green_bubble_spawned,
)
from wx_win32 import (
    enable_dpi_awareness,
    ensure_wechat_ready,
    find_wechat_hwnd,
    grab_window_image,
    hide_window_offscreen,
    is_window_minimized,
    is_window_offscreen,
    post_click_client,
    restore_window_onscreen,
    send_text_to_active_chat,
)

BASE_DIR = (
    os.path.dirname(os.path.abspath(sys.executable))
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
STATE_PATH = os.path.join(BASE_DIR, ".window_state.json")
LOG_PATH = os.path.join(BASE_DIR, "wxauto.log")


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def cmd_inspect(cfg_loader: ConfigLoader) -> int:
    """只读诊断当前微信画面：输出布局、顶栏识别、命中规则、未读气泡和左栏红点。"""
    cfg = cfg_loader.get()
    rules = RuleEngine(cfg)
    hwnd, ver = find_wechat_hwnd()
    if not hwnd:
        print("未找到 PC 微信主窗口，请先登录微信。")
        return 1
    print(f"找到微信窗口: HWND={hwnd} (版本推断: v{ver}), 最小化={is_window_minimized(hwnd)}")
    if is_window_minimized(hwnd):
        print("微信当前处于最小化状态，无法后台抓图。请先还原或执行 --hide 离屏挂载。")
        return 0

    img, rect, scale = grab_window_image(hwnd)
    if img is None:
        print("抓图失败。")
        return 1

    layout = compute_layout(img, scale=scale)
    print(
        f"窗口尺寸: {img.size}, DPI缩放: {scale:.2f}, "
        f"布局: sidebar_w={layout.sidebar_w}, chat_start_x={layout.chat_start_x}, "
        f"titlebar_h={layout.titlebar_h}, header_h={layout.header_h}, input_h={layout.input_h}"
    )

    res_hdr = ocr_roi(img, layout.roi_header())
    title = extract_chat_title(res_hdr, layout)
    target = rules.match_header(title)
    print(f"顶栏识别: {title!r}")
    if target:
        print(f"命中规则: [{target.kind}] {target.name} (mode={target.mode}, prompt={target.prompt[:32]}...)")
    else:
        print("命中规则: 无（不在启用白名单中，将被安全忽略）")

    res_chat = ocr_roi(img, layout.roi_chat())
    bubbles = parse_chat_bubbles(res_chat, img, layout)
    pending = extract_pending_incoming(bubbles)
    print(f"最新气泡 ({len(bubbles)} 条, 展示末尾 5 条):")
    for b in bubbles[-5:]:
        side = "对方" if b["is_incoming"] else "我方"
        print(f"  [{side}] {b['text'].replace(chr(10), ' / ')}")
    print(f"待回复对方消息 ({len(pending)} 条): {pending}")
    if target and pending:
        ok, reason = rules.should_reply(target, pending)
        print(f"触发判定: {ok} ({reason})")

    res_sb = ocr_roi(img, layout.roi_sidebar())
    arr = np.asarray(img)
    badges = []
    for pts, txt, _sc in res_sb:
        m = rules.match_sidebar_item(txt)
        if m and has_red_badge(arr, pts, layout, scale=scale):
            badges.append(f"{m.name}({m.kind})")
    print(f"左栏白名单未读红点: {badges or '无'}")
    return 0


def cmd_test(cfg_loader: ConfigLoader, target_name: str, message: str) -> int:
    """离线测试某个好友或群的规则匹配、@我判定和 AI 回复，不操作微信。"""
    cfg = cfg_loader.get()
    rules = RuleEngine(cfg)
    llm = LLMClient()

    target = rules.match_header(target_name)
    if not target:
        print(f"目标【{target_name}】未命中 config.json 中任何已启用的好友或群规则。")
        return 1

    ok, reason = rules.should_reply(target, [message])
    print(f"命中目标: [{target.kind}] {target.name} | mode={target.mode}")
    print(f"触发判定: {ok} ({reason})")
    print(f"生效人设: {target.prompt}")
    if not ok:
        return 0

    reply, err = llm.generate(cfg.get("api") or {}, target.name, target.prompt, message, is_group=(target.kind == "group"))
    if err:
        print(f"调用失败: {err}")
        return 1
    print(f"AI 模拟回复: {reply}")
    return 0


def run_loop(
    cfg_loader: ConfigLoader,
    cli_dry_run: bool = False,
    stop_event: Optional[threading.Event] = None,
    log_fn: Optional[Callable[[str], None]] = None,
    status_fn: Optional[Callable[[str], None]] = None,
) -> None:
    emit = log_fn or log

    def _sleep(seconds: float) -> bool:
        """可中断等待，返回 True 表示收到停止信号。"""
        if stop_event is None:
            time.sleep(seconds)
            return False
        return stop_event.wait(timeout=max(0.0, seconds))

    llm = LLMClient()
    guard = ReplyGuard()
    minimized_logged = False
    last_switch_ts = 0.0
    locked_once = False

    emit("====================================================")
    emit("wxauto 精简定制版已启动（修改 config.json 自动热生效）")
    if cli_dry_run:
        emit("⚠️ 当前处于模拟模式：仅打印 AI 回复，不向微信发送。")
    emit("====================================================")

    while not (stop_event and stop_event.is_set()):
        cfg = cfg_loader.get()
        bot_cfg = cfg.get("bot") or {}
        interval = max(0.5, float(bot_cfg.get("check_interval_seconds", 1.0)))
        settle_s = max(0.1, float(bot_cfg.get("settle_seconds", 0.35)))
        cooldown_s = max(0.0, float(bot_cfg.get("cooldown_seconds", 3.0)))
        max_turns = int(bot_cfg.get("max_history_turns", 6))
        auto_switch = bool(bot_cfg.get("auto_switch_red_badge", True))
        auto_lock = bool(bot_cfg.get("auto_lock_wechat_on_start", True))
        auto_hide = bool(bot_cfg.get("auto_hide_on_start", False))
        dry_run = cli_dry_run or bool(bot_cfg.get("dry_run", False))
        prefix = str(bot_cfg.get("reply_prefix") or "")

        hwnd, ver = find_wechat_hwnd()
        if not hwnd:
            if status_fn:
                status_fn("未检测到 PC 微信窗口")
            if _sleep(2.0):
                break
            continue

        if not locked_once and (auto_lock or auto_hide):
            locked_once = True
            st = ensure_wechat_ready(hwnd, STATE_PATH, hide_offscreen=auto_hide)
            emit(f"🔒 已自动锁定微信主窗口 (HWND={hwnd}, v{ver}) -> {st}")

        if is_window_minimized(hwnd):
            if status_fn:
                status_fn(f"HWND={hwnd} (已最小化·暂停中)")
            if not minimized_logged:
                emit("⏸️ 检测到微信已最小化，暂停监听（可点「离屏隐藏微信」或还原微信窗口）")
                minimized_logged = True
            if _sleep(1.5):
                break
            continue
        elif minimized_logged:
            emit("▶️ 微信窗口已恢复，继续监听")
            minimized_logged = False

        if status_fn:
            mode_txt = "离屏隐形中" if is_window_offscreen(hwnd) else "后台/桌面可见"
            status_fn(f"已锁定 HWND={hwnd} (v{ver} · {mode_txt})")

        img, _rect, scale = grab_window_image(hwnd)
        if img is None:
            if _sleep(interval):
                break
            continue

        layout = compute_layout(img, scale=scale)
        rules = RuleEngine(cfg)

        # 1. 检查当前打开的聊天窗口
        res_hdr = ocr_roi(img, layout.roi_header())
        title = extract_chat_title(res_hdr, layout)
        active_target: Optional[MatchedTarget] = rules.match_header(title)

        handled_current = False
        if active_target:
            res_chat = ocr_roi(img, layout.roi_chat())
            bubbles = parse_chat_bubbles(res_chat, img, layout)
            pending = extract_pending_incoming(bubbles)

            if pending and not guard.is_duplicate(active_target.name, pending):
                ok, reason = rules.should_reply(active_target, pending)
                if not ok:
                    emit(f"⏭️ [{active_target.name}] {reason}")
                    guard.mark_seen(active_target.name, pending, replied=False)
                elif guard.in_cooldown(active_target.name, cooldown_s):
                    pass
                else:
                    # 沉降复核：避免对方连发半截或刚切窗导致误发
                    if _sleep(settle_s):
                        break
                    img2, _, scale2 = grab_window_image(hwnd)
                    if img2 is None:
                        if _sleep(interval):
                            break
                        continue
                    layout2 = compute_layout(img2, scale=scale2)
                    title2 = extract_chat_title(ocr_roi(img2, layout2.roi_header()), layout2)
                    target2 = rules.match_header(title2)
                    if not target2 or target2.name != active_target.name:
                        emit(f"🛑 沉降期窗口已切换为【{title2}】，取消对【{active_target.name}】的回复")
                        if _sleep(interval):
                            break
                        continue

                    bubbles2 = parse_chat_bubbles(ocr_roi(img2, layout2.roi_chat()), img2, layout2)
                    pending2 = extract_pending_incoming(bubbles2)
                    if not pending2 or guard.is_duplicate(active_target.name, pending2):
                        if _sleep(interval):
                            break
                        continue
                    ok2, reason2 = rules.should_reply(active_target, pending2)
                    if not ok2:
                        guard.mark_seen(active_target.name, pending2, replied=False)
                        if _sleep(interval):
                            break
                        continue

                    combined = "\n".join(pending2)
                    preview = combined.replace("\n", " | ")[:80]
                    emit(f"📩 收到【{active_target.name}】({reason2}): {preview}")

                    reply, err = llm.generate(
                        cfg.get("api") or {},
                        active_target.name,
                        active_target.prompt,
                        combined,
                        is_group=(active_target.kind == "group"),
                    )
                    if err or not reply:
                        emit(f"⚠️ 生成回复失败【{active_target.name}】: {err}")
                        if _sleep(interval):
                            break
                        continue

                    final_reply = f"{prefix}{reply}" if prefix else reply
                    if dry_run:
                        emit(f"🧪 [模拟模式·未发送] 回复【{active_target.name}】: {final_reply}")
                        guard.mark_seen(active_target.name, pending2, replied=True)
                        handled_current = True
                    else:
                        # 发送前最终顶栏核验（防串发红线）
                        img_pre, _, scale_pre = grab_window_image(hwnd)
                        if img_pre is None:
                            if _sleep(interval):
                                break
                            continue
                        layout_pre = compute_layout(img_pre, scale=scale_pre)
                        title_pre = extract_chat_title(ocr_roi(img_pre, layout_pre.roi_header()), layout_pre)
                        chk = rules.match_header(title_pre)
                        if not chk or chk.name != active_target.name:
                            emit(f"🚫 发前核验失败（顶栏={title_pre!r}），取消发送防串发")
                            if _sleep(interval):
                                break
                            continue

                        emit(f"📤 回复【{active_target.name}】: {final_reply}")
                        sent = send_text_to_active_chat(hwnd, final_reply, layout_pre.input_click_point())
                        if sent:
                            if _sleep(0.35):
                                break
                            img_post, _, _ = grab_window_image(hwnd)
                            verdict = verify_green_bubble_spawned(img_pre, img_post, layout_pre)
                            if verdict is True:
                                emit(f"✅ 发送成功【{active_target.name}】")
                            elif verdict is None:
                                emit(f"⚠️ 已投递【{active_target.name}】（画面无法复验，已记防重）")
                            else:
                                emit(f"⚠️ 未检测到新绿气泡【{active_target.name}】，已记防重避免刷屏")
                            guard.mark_seen(active_target.name, pending2, replied=True)
                            llm.record_turn(active_target.name, combined, final_reply, max_turns=max_turns)
                            handled_current = True
                        else:
                            emit(f"❌ 投递失败【{active_target.name}】（窗口焦点切换受阻）")

        # 2. 若当前窗口无待发消息，自动巡检左栏白名单红点并静默切入
        if auto_switch and not handled_current and (time.time() - last_switch_ts) >= 2.5:
            res_sb = ocr_roi(img, layout.roi_sidebar())
            arr = np.asarray(img)
            for pts, txt, _sc in res_sb:
                cand = rules.match_sidebar_item(txt)
                if not cand:
                    continue
                if active_target and cand.name == active_target.name:
                    continue
                if has_red_badge(arr, pts, layout, scale=scale):
                    cy = int((pts[0][1] + pts[2][1]) / 2.0)
                    cx = int(layout.sidebar_w + 0.45 * (layout.chat_start_x - layout.sidebar_w))
                    emit(f"🔔 发现【{cand.name}】未读红点，后台切入...")
                    post_click_client(hwnd, cx, cy)
                    last_switch_ts = time.time()
                    if _sleep(0.35):
                        break
                    break

        if _sleep(interval):
            break

    emit("⏹️ 监听已停止。")


def main() -> int:
    enable_dpi_awareness()
    parser = argparse.ArgumentParser(description="wxauto 精简定制版微信 AI 自动回复")
    parser.add_argument("--dry-run", action="store_true", help="模拟运行：识别并生成回复，但不发送到微信")
    parser.add_argument("--inspect", action="store_true", help="诊断当前微信窗口识别状态并退出")
    parser.add_argument("--test", nargs=2, metavar=("TARGET", "MESSAGE"), help="离线测试指定好友/群的规则与回复")
    parser.add_argument("--hide", action="store_true", help="将微信窗口隐藏到虚拟离屏区域")
    parser.add_argument("--show", action="store_true", help="将离屏微信窗口还原到桌面")
    args = parser.parse_args()

    if args.hide or args.show:
        hwnd, _ = find_wechat_hwnd()
        if not hwnd:
            print("未找到 PC 微信窗口。")
            return 1
        if args.hide:
            hide_window_offscreen(hwnd, STATE_PATH)
            print("已将微信窗口隐藏至虚拟离屏区域（可继续后台自动回复）。")
        else:
            restore_window_onscreen(hwnd, STATE_PATH)
            print("已将微信窗口还原到桌面。")
        return 0

    if not os.path.exists(CONFIG_PATH):
        print(f"未找到配置文件: {CONFIG_PATH}，请先从 config.example.json 复制一份。")
        return 1

    loader = ConfigLoader(CONFIG_PATH)
    if args.inspect:
        return cmd_inspect(loader)
    if args.test:
        return cmd_test(loader, args.test[0], args.test[1])

    try:
        run_loop(loader, cli_dry_run=args.dry_run)
    except KeyboardInterrupt:
        log("已手动停止监听。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
