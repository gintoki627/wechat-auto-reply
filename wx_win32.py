# -*- coding: utf-8 -*-
"""Win32 窗口定位、PrintWindow 后台抓图、离屏隐藏/还原、无鼠标移动消息投递。"""

from __future__ import annotations

import ctypes
import json
import os
import time
from ctypes import wintypes
from typing import Optional, Tuple

import numpy as np
import psutil
import pyperclip
from PIL import Image, ImageGrab

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

# Win32 常量
SW_HIDE = 0
SW_RESTORE = 9
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
VK_CONTROL = 0x11
VK_V = 0x56
VK_RETURN = 0x0D
KEYEVENTF_KEYUP = 0x0002

WECHAT_PROCESS_NAMES = {"wechat.exe", "weixin.exe"}
OFFSCREEN_X = -3000
OFFSCREEN_Y = -3000


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


def enable_dpi_awareness() -> None:
    """启用 Per-Monitor V2 DPI 感知，确保高分屏坐标 1:1 对齐。"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_window_dpi_scale(hwnd: int) -> float:
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        if dpi and dpi > 0:
            return float(dpi) / 96.0
    except Exception:
        pass
    return 1.0


def _get_hwnd_process_name(hwnd: int) -> str:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    try:
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


def _get_effective_size(hwnd: int) -> Tuple[int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w >= 300 and h >= 200:
        return w, h
    wp = _WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
    if user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
        r = wp.rcNormalPosition
        return r.right - r.left, r.bottom - r.top
    return w, h


def find_wechat_hwnd() -> Tuple[Optional[int], Optional[int]]:
    """查找 PC 微信主窗口句柄，返回 (hwnd, version: 3|4)。"""
    candidates = []

    def _enum(hwnd, _lp):
        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        cls_name = cls_buf.value

        is_v4 = "Qt51514QWindowIcon" in cls_name
        is_v3 = "WeChatMainWndForPC" in cls_name
        if not (is_v4 or is_v3):
            return True

        proc = _get_hwnd_process_name(hwnd)
        if proc and proc not in WECHAT_PROCESS_NAMES:
            return True
        if not proc and not is_v3:
            return True

        title_buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title_buf, 256)
        title = title_buf.value

        w, h = _get_effective_size(hwnd)
        is_vis = bool(user32.IsWindowVisible(hwnd))
        is_iconic = bool(user32.IsIconic(hwnd))

        # 跳过微信 4.x 空壳代理窗口
        if title == "Weixin" and (not is_vis or w < 300 or h < 200):
            return True

        if w >= 300 and h >= 200:
            is_main_title = title in ("微信", "WeChat", "Weixin")
            candidates.append((is_main_title, is_vis, not is_iconic, w * h, hwnd, 4 if is_v4 else 3))
        return True

    user32.EnumWindows(WNDENUMPROC(_enum), 0)
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return candidates[0][4], candidates[0][5]


def is_window_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(hwnd))


def is_window_offscreen(hwnd: int) -> bool:
    left, top, _right, _bottom = get_window_rect(hwnd)
    return left <= -1500 or top <= -1500


def ensure_wechat_ready(hwnd: int, state_file: str, hide_offscreen: bool = False) -> str:
    """确保微信处于可抓图状态：若已最小化则自动拉起；可选直接离屏挂载。返回状态描述。"""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.12)
    if hide_offscreen:
        hide_window_offscreen(hwnd, state_file)
        return "已离屏锁定"
    if is_window_offscreen(hwnd):
        return "离屏挂载中"
    return "已锁定(前台/后台可见)"


def get_window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def grab_window_image(hwnd: int) -> Tuple[Optional[Image.Image], Tuple[int, int, int, int], float]:
    """通过 PrintWindow 后台静默抓取微信窗口图像（遮挡/离屏均可用）。"""
    try:
        left, top, right, bottom = get_window_rect(hwnd)
        w = right - left
        h = bottom - top
        if w <= 0 or h <= 0:
            return None, (left, top, right, bottom), 1.0

        scale = get_window_dpi_scale(hwnd)
        hwnd_dc = mfc_dc = save_bm = old_bm = None
        img: Optional[Image.Image] = None
        try:
            hwnd_dc = user32.GetWindowDC(hwnd)
            mfc_dc = gdi32.CreateCompatibleDC(hwnd_dc)
            save_bm = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
            old_bm = gdi32.SelectObject(mfc_dc, save_bm)

            ok = user32.PrintWindow(hwnd, mfc_dc, 2)  # PW_RENDERFULLCONTENT
            if not ok:
                ok = user32.PrintWindow(hwnd, mfc_dc, 0)

            if ok:
                bmi = _BITMAPINFOHEADER()
                bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.biWidth = w
                bmi.biHeight = -h
                bmi.biPlanes = 1
                bmi.biBitCount = 32
                bmi.biCompression = 0

                buf = ctypes.create_string_buffer(w * h * 4)
                gdi32.GetDIBits(mfc_dc, save_bm, 0, h, buf, ctypes.byref(bmi), 0)
                img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
        finally:
            if old_bm and mfc_dc:
                gdi32.SelectObject(mfc_dc, old_bm)
            if save_bm:
                gdi32.DeleteObject(save_bm)
            if mfc_dc:
                gdi32.DeleteDC(mfc_dc)
            if hwnd_dc:
                user32.ReleaseDC(hwnd, hwnd_dc)

        if img is not None and np.asarray(img).max() > 10:
            return img, (left, top, right, bottom), scale

        # 仅在窗口位于虚拟屏内时回退物理截屏
        vx = user32.GetSystemMetrics(76)
        vy = user32.GetSystemMetrics(77)
        vw = user32.GetSystemMetrics(78) or 1920
        vh = user32.GetSystemMetrics(79) or 1080
        if right > vx and left < (vx + vw) and bottom > vy and top < (vy + vh):
            fb = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")
            return fb, (left, top, right, bottom), scale
        return img, (left, top, right, bottom), scale
    except Exception:
        return None, (0, 0, 0, 0), 1.0


def hide_window_offscreen(hwnd: int, state_file: str) -> bool:
    """将微信窗口挪到虚拟离屏区域（后台保持渲染，不占桌面）。"""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.08)
    left, top, right, bottom = get_window_rect(hwnd)
    w, h = right - left, bottom - top
    if left > -1500 and top > -1500 and w >= 300 and h >= 200:
        try:
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"left": left, "top": top, "width": w, "height": h}, f)
        except Exception:
            pass
    return bool(
        user32.SetWindowPos(
            hwnd, 0, OFFSCREEN_X, OFFSCREEN_Y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        )
    )


def restore_window_onscreen(hwnd: int, state_file: str) -> bool:
    """将离屏微信窗口还原回屏幕可见位置。"""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.08)
    left, top = 160, 100
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved.get("left"), int) and saved["left"] > -1500:
                left = saved["left"]
            if isinstance(saved.get("top"), int) and saved["top"] > -1500:
                top = saved["top"]
        except Exception:
            pass
    ok = bool(user32.SetWindowPos(hwnd, 0, left, top, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_SHOWWINDOW))
    activate_window(hwnd)
    return ok


def post_click_client(hwnd: int, x: int, y: int) -> None:
    """向窗口客户区坐标投递点击消息（物理鼠标 0 移动）。"""
    lparam = (int(y) << 16) | (int(x) & 0xFFFF)
    user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lparam)
    time.sleep(0.01)
    user32.PostMessageW(hwnd, WM_LBUTTONDOWN, 1, lparam)
    time.sleep(0.02)
    user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam)
    time.sleep(0.03)


def activate_window(hwnd: int) -> bool:
    """瞬态提升焦点给目标窗口，用于执行安全粘贴与回车发送。"""
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.04)

        fore = user32.GetForegroundWindow()
        fore_tid = user32.GetWindowThreadProcessId(fore, None) if fore else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        my_tid = kernel32.GetCurrentThreadId()

        att_fore = att_my = False
        try:
            if fore_tid and fore_tid != target_tid:
                att_fore = bool(user32.AttachThreadInput(fore_tid, target_tid, True))
            if my_tid and my_tid != target_tid:
                att_my = bool(user32.AttachThreadInput(my_tid, target_tid, True))

            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW)
            user32.SetForegroundWindow(hwnd)
            user32.BringWindowToTop(hwnd)
            user32.SwitchToThisWindow(hwnd, True)
            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE)
        finally:
            if att_fore:
                user32.AttachThreadInput(fore_tid, target_tid, False)
            if att_my:
                user32.AttachThreadInput(my_tid, target_tid, False)

        time.sleep(0.03)
        return user32.GetForegroundWindow() == hwnd
    except Exception:
        return False


def restore_foreground(orig_hwnd: int, wechat_hwnd: int) -> None:
    if not orig_hwnd or orig_hwnd == wechat_hwnd or not user32.IsWindow(orig_hwnd):
        return
    try:
        user32.SetForegroundWindow(orig_hwnd)
        if user32.GetForegroundWindow() == orig_hwnd:
            return
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        my_tid = kernel32.GetCurrentThreadId()
        att = False
        try:
            if fg_tid and fg_tid != my_tid:
                att = bool(user32.AttachThreadInput(my_tid, fg_tid, True))
            user32.SetForegroundWindow(orig_hwnd)
        finally:
            if att:
                user32.AttachThreadInput(my_tid, fg_tid, False)
    except Exception:
        pass


def safe_clipboard_set(text: str, retries: int = 3) -> bool:
    for _ in range(retries):
        try:
            pyperclip.copy(text)
            return True
        except Exception:
            time.sleep(0.03)
    return False


def send_text_to_active_chat(hwnd: int, text: str, input_xy: Tuple[int, int]) -> bool:
    """剪贴板快照保护 + 瞬态切焦粘贴回车 + 还原原窗口焦点与原剪贴板。"""
    old_clip = None
    try:
        old_clip = pyperclip.paste()
    except Exception:
        pass

    orig_hwnd = user32.GetForegroundWindow()
    if not safe_clipboard_set(text):
        return False

    sent = False
    try:
        if not activate_window(hwnd):
            return False
        post_click_client(hwnd, input_xy[0], input_xy[1])
        time.sleep(0.03)
        if user32.GetForegroundWindow() != hwnd:
            return False

        # Ctrl+V
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_V, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.04)

        # Enter
        user32.keybd_event(VK_RETURN, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.04)
        sent = True
    finally:
        restore_foreground(orig_hwnd, hwnd)
        if old_clip:
            safe_clipboard_set(old_clip, retries=2)
    return sent
