"""Target-aware, paced Unicode input for custom desktop editors."""
from __future__ import annotations

import ctypes
import os
import time
from dataclasses import dataclass
from ctypes import wintypes
from typing import Optional

INPUT_KEYBOARD = 1
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP = 0x0002
VK_RETURN = 0x0D
VK_SHIFT = 0x10
MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WM_NULL = 0x0000
SMTO_BLOCK = 0x0001
SMTO_ABORTIFHUNG = 0x0002

# Generic compatible mode remains reasonably fast. WeChat uses the stricter
# profile below because its Qt rich editor consumes VK_PACKET asynchronously.
CHAR_DELAY_S = 0.004
PUNCTUATION_DELAY_S = 0.010
WECHAT_CHAR_DELAY_S = 0.018
WECHAT_PUNCTUATION_DELAY_S = 0.080
WECHAT_KEY_HOLD_S = 0.0
WECHAT_CHUNK_SIZE = 12
WECHAT_CHUNK_DELAY_S = 0.060
WECHAT_FINAL_SETTLE_S = 0.120
PUNCTUATION = frozenset('，。！？；：、,.!?;:"\'“”‘’（）()【】[]《》<>—…·/\\|@#$%^&*+-=_~')
ULONG_PTR = wintypes.WPARAM


class MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class KeyBdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class InputUnion(ctypes.Union):
    _fields_ = [
        ("mi", MouseInput), ("ki", KeyBdInput), ("hi", HardwareInput),
    ]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("ii", InputUnion)]


@dataclass(frozen=True)
class InputTarget:
    hwnd: int
    pid: int = 0
    process_name: str = ""
    window_class: str = ""

    @property
    def is_wechat(self) -> bool:
        return self.process_name.casefold() in {
            "weixin.exe", "wechat.exe", "wechatappex.exe",
        }


def detect_target(hwnd: int) -> InputTarget:
    """Read target metadata only. The editor content is never inspected."""
    if not hwnd:
        return InputTarget(0)
    pid = wintypes.DWORD()
    name = ""
    class_name = ""
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        buffer = ctypes.create_unicode_buffer(256)
        if user32.GetClassNameW(hwnd, buffer, len(buffer)):
            class_name = buffer.value
    except Exception:
        pass
    handle = None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if kernel32.QueryFullProcessImageNameW(
                    handle, 0, buffer, ctypes.byref(size)):
                name = os.path.basename(buffer.value)
    except Exception:
        pass
    finally:
        if handle:
            try:
                ctypes.windll.kernel32.CloseHandle(handle)
            except Exception:
                pass
    return InputTarget(int(hwnd), int(pid.value), name, class_name)


def wait_for_modifiers(timeout_s: float = 0.45) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_s)
    user32 = ctypes.windll.user32
    while any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in MODIFIER_VKS):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def is_foreground(hwnd: int) -> bool:
    if not hwnd:
        return True
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0) == int(hwnd)
    except Exception:
        return False


def settle_target(hwnd: int, timeout_ms: int = 80) -> bool:
    """Best-effort UI-thread barrier after a WeChat chunk or undo operation."""
    if not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        user32.SendMessageTimeoutW.restype = wintypes.LPARAM
        result = ctypes.c_size_t()
        return bool(user32.SendMessageTimeoutW(
            hwnd, WM_NULL, 0, 0, SMTO_BLOCK | SMTO_ABORTIFHUNG,
            max(1, int(timeout_ms)), ctypes.byref(result)))
    except Exception:
        return False


def _send(events) -> bool:
    if not events:
        return False
    array = (Input * len(events))(*events)
    return ctypes.windll.user32.SendInput(
        len(events), array, ctypes.sizeof(Input)) == len(events)


def _unicode_events(character: str):
    events = []
    encoded = character.encode("utf-16-le", errors="surrogatepass")
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset:offset + 2], "little")
        events.extend((
            Input(INPUT_KEYBOARD, InputUnion(
                ki=KeyBdInput(0, unit, KEYEVENTF_UNICODE, 0, 0))),
            Input(INPUT_KEYBOARD, InputUnion(
                ki=KeyBdInput(
                    0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))),
        ))
    return events


def _newline_events(wechat: bool):
    events = []
    if wechat:
        events.append(Input(INPUT_KEYBOARD, InputUnion(
            ki=KeyBdInput(VK_SHIFT, 0, 0, 0, 0))))
    events.extend((
        Input(INPUT_KEYBOARD, InputUnion(
            ki=KeyBdInput(VK_RETURN, 0, 0, 0, 0))),
        Input(INPUT_KEYBOARD, InputUnion(
            ki=KeyBdInput(VK_RETURN, 0, KEYEVENTF_KEYUP, 0, 0))),
    ))
    if wechat:
        events.append(Input(INPUT_KEYBOARD, InputUnion(
            ki=KeyBdInput(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0, 0))))
    return events


def _send_unicode_scalar(character: str, key_hold_s: float = 0.0) -> bool:
    """Atomically send each UTF-16 unit as a fresh down/up pair.

    WeChat consumes ``VK_PACKET`` asynchronously. Splitting key-down and
    key-up across two SendInput calls lets punctuation key-up messages race the
    next character in long Qt edit controls. A fresh two-event batch keeps the
    unit indivisible while supplementary characters still use two units.
    """
    events = _unicode_events(character)
    for offset in range(0, len(events), 2):
        if not _send(events[offset:offset + 2]):
            return False
        if key_hold_s > 0:
            time.sleep(key_hold_s)
    return True


def send_compatible(text: str, target_hwnd: int, wechat: bool = False,
                    char_delay_s: Optional[float] = None,
                    punctuation_delay_s: Optional[float] = None) -> bool:
    """Send text conservatively and stop immediately if focus changes.

    WeChat gets a strict profile: separate down/up calls, longer punctuation
    settling, a UI-thread barrier every 12 characters, and a final drain.
    """
    if not text or not wait_for_modifiers():
        return False
    characters = [character for character in text if character != "\r"]
    if not characters:
        return False
    char_delay = (WECHAT_CHAR_DELAY_S if wechat else CHAR_DELAY_S)
    punctuation_delay = (
        WECHAT_PUNCTUATION_DELAY_S if wechat else PUNCTUATION_DELAY_S)
    if char_delay_s is not None:
        char_delay = max(0.0, float(char_delay_s))
    if punctuation_delay_s is not None:
        punctuation_delay = max(0.0, float(punctuation_delay_s))
    key_hold = WECHAT_KEY_HOLD_S if wechat else 0.0

    emitted = False
    for index, character in enumerate(characters):
        if not is_foreground(target_hwnd):
            return False
        if character == "\n":
            success = _send(_newline_events(wechat))
        elif wechat:
            success = _send_unicode_scalar(character, key_hold)
        else:
            success = _send(_unicode_events(character))
        if not success:
            return False
        emitted = True

        boundary = bool(
            wechat and (character in PUNCTUATION
                        or (index + 1) % WECHAT_CHUNK_SIZE == 0))
        if wechat:
            # Give Qt time to consume this complete packet before the barrier.
            # An immediate WM_NULL can overtake queued keyboard messages.
            delay = punctuation_delay if character in PUNCTUATION else char_delay
            if boundary and character not in PUNCTUATION:
                delay += WECHAT_CHUNK_DELAY_S
            if delay > 0:
                time.sleep(delay)
            timeout_ms = 180 if character in PUNCTUATION else 100
            if not settle_target(target_hwnd, timeout_ms=timeout_ms):
                return False
        elif index + 1 < len(characters):
            delay = punctuation_delay if character in PUNCTUATION else char_delay
            if delay > 0:
                time.sleep(delay)

    if wechat:
        settle_target(target_hwnd, timeout_ms=200)
        if WECHAT_FINAL_SETTLE_S > 0:
            time.sleep(WECHAT_FINAL_SETTLE_S)
    return emitted and is_foreground(target_hwnd)
