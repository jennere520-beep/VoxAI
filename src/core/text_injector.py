"""文本注入模块 - 将识别结果输入到当前焦点窗口"""
import ctypes
import logging
import time
import unicodedata
from dataclasses import dataclass
from ctypes import wintypes
from typing import Callable, Optional

import pyautogui
import pyperclip

from core.input_compatibility import (
    PUNCTUATION, InputTarget, detect_target, is_foreground,
    send_compatible, settle_target, wait_for_modifiers,
)
from core.win32_clipboard import (
    capture_snapshot, replace_with_text, restore_snapshot, sequence_number,
)

_logger = logging.getLogger("voice_input")


_GA_ROOT = 2


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


def _root_window(hwnd: int) -> int:
    try:
        return int(ctypes.windll.user32.GetAncestor(int(hwnd), _GA_ROOT) or hwnd)
    except Exception:
        return int(hwnd or 0)


def _focused_control_for_window(hwnd: int) -> int:
    """Return the focused child owned by the target top-level window."""
    if not hwnd:
        return 0
    try:
        user32 = ctypes.windll.user32
        thread_id = int(user32.GetWindowThreadProcessId(int(hwnd), None) or 0)
        if not thread_id:
            return 0
        info = _GuiThreadInfo()
        info.cbSize = ctypes.sizeof(_GuiThreadInfo)
        if not user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
            return 0
        focus = int(info.hwndFocus or 0)
        if (focus and user32.IsWindow(focus)
                and _root_window(focus) == _root_window(hwnd)):
            return focus
    except Exception:
        pass
    return 0


def _has_exact_focus(hwnd: int, focus_hwnd: int = 0) -> bool:
    if not is_foreground(hwnd):
        return False
    return not focus_hwnd or _focused_control_for_window(hwnd) == int(focus_hwnd)


_DICTATION_DENY = frozenset({
    "explorer.exe", "voxai.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
    "windowsterminal.exe", "conhost.exe", "openconsole.exe", "wt.exe",
    "regedit.exe", "taskmgr.exe", "mmc.exe", "consent.exe", "logonui.exe",
})


def focused_dictation_target():
    """Take a read-only snapshot of the explicitly focused external control."""
    if not hasattr(ctypes, "windll"):
        return None
    try:
        import os

        api = ctypes.windll.user32
        hwnd = int(api.GetForegroundWindow() or 0)
        if not hwnd:
            return None
        target = detect_target(hwnd)
        name = target.process_name.casefold()
        focus = _focused_control_for_window(hwnd)
        if (not name or name in _DICTATION_DENY or not target.pid
                or target.pid == os.getpid() or not focus or
                not _has_exact_focus(hwnd, focus)):
            return None
        klass = ctypes.create_unicode_buffer(128)
        api.GetClassNameW(focus, klass, len(klass))
        if klass.value.casefold() in {"consolewindowclass", "cascadia_hosting_window_class"}:
            return None
        if "edit" in klass.value.casefold() and api.GetWindowLongW(focus, -16) & 0x20:  # ES_PASSWORD
            return None
        return hwnd, focus, target.pid
    except (OSError, AttributeError, ValueError):
        return None


def _cursor_unit_count(text: str) -> int:
    """Approximate Windows/Qt left-arrow grapheme movement without dependencies."""
    count = 0
    join_next = False
    regional_run = 0
    for char in text:
        codepoint = ord(char)
        category = unicodedata.category(char)
        is_extend = (
            bool(unicodedata.combining(char))
            or category in {"Mn", "Mc", "Me"}
            or 0xFE00 <= codepoint <= 0xFE0F
            or 0xE0100 <= codepoint <= 0xE01EF
            or 0x1F3FB <= codepoint <= 0x1F3FF
        )
        if codepoint == 0x200D:
            join_next = True
            continue
        if is_extend:
            continue
        is_regional = 0x1F1E6 <= codepoint <= 0x1F1FF
        if join_next:
            join_next = False
        elif is_regional and regional_run % 2 == 1:
            pass
        else:
            count += 1
        regional_run = regional_run + 1 if is_regional else 0
    return count


def _normalized_selection_text(text: str) -> str:
    return str(text).replace("\r\n", "\n").replace("\r", "\n").replace("\u2029", "\n")


@dataclass(frozen=True)
class InjectionReceipt:
    success: bool
    target_hwnd: int
    text: str
    timestamp: float
    generation: int
    keyboard_generation: int = 0
    focus_hwnd: int = 0



# ─── SendInput Unicode 逐字输入（粘贴失败时的退化路径） ─────

_ULONG_PTR = wintypes.WPARAM


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KeyBdInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [
        ("mi", _MouseInput),
        ("ki", _KeyBdInput),
        ("hi", _HardwareInput),
    ]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("ii", _InputUnion)]


_INPUT_KEYBOARD = 1
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_KEYUP = 0x0002
_VK_BACK = 0x08
_VK_RETURN = 0x0D
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_END = 0x23
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_VK_C = 0x43
_VK_V = 0x56


def _send_virtual_key_events(events: list[tuple[int, bool]]) -> bool:
    if not events:
        return True
    inputs = [
        _Input(_INPUT_KEYBOARD, _InputUnion(
            ki=_KeyBdInput(vk, 0, _KEYEVENTF_KEYUP if key_up else 0, 0, 0)))
        for vk, key_up in events
    ]
    array = (_Input * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(
        len(inputs), array, ctypes.sizeof(_Input))
    return sent == len(inputs)


def _tap_virtual_key(vk: int) -> bool:
    return _send_virtual_key_events([(vk, False), (vk, True)])


def _send_virtual_hotkey(modifier: int, key: int) -> bool:
    return _send_virtual_key_events([
        (modifier, False), (key, False), (key, True), (modifier, True)])


def _type_unicode(text: str, *, target_hwnd: int = 0,
                  compatible: bool = False, wechat: bool = False) -> bool:
    """用 SendInput 的 KEYEVENTF_UNICODE 逐字输入，支持中文等 Unicode 字符"""
    if compatible:
        return send_compatible(text, target_hwnd, wechat)
    events = []
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            # 换行用回车虚拟键，兼容性更好
            events.append(_Input(_INPUT_KEYBOARD, _InputUnion(
                ki=_KeyBdInput(_VK_RETURN, 0, 0, 0, 0))))
            events.append(_Input(_INPUT_KEYBOARD, _InputUnion(
                ki=_KeyBdInput(_VK_RETURN, 0, _KEYEVENTF_KEYUP, 0, 0))))
            continue
        encoded = ch.encode("utf-16-le", errors="surrogatepass")
        for offset in range(0, len(encoded), 2):
            code_unit = int.from_bytes(encoded[offset:offset + 2], "little")
            events.append(_Input(_INPUT_KEYBOARD, _InputUnion(
                ki=_KeyBdInput(0, code_unit, _KEYEVENTF_UNICODE, 0, 0))))
            events.append(_Input(_INPUT_KEYBOARD, _InputUnion(
                ki=_KeyBdInput(0, code_unit, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, 0))))

    if not events:
        return False

    arr = (_Input * len(events))(*events)
    sent = ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_Input))
    return sent == len(events)


def _activate_window(hwnd: int, focus_hwnd: int = 0) -> bool:
    """Restore the exact top-level window and its original focused control."""
    if not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = int(hwnd)
        focus_hwnd = int(focus_hwnd or 0)
        if not user32.IsWindow(hwnd):
            return False
        if (focus_hwnd and (not user32.IsWindow(focus_hwnd)
                or _root_window(focus_hwnd) != _root_window(hwnd))):
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE

        foreground = int(user32.GetForegroundWindow() or 0)
        current_thread = int(kernel32.GetCurrentThreadId())
        target_thread = int(user32.GetWindowThreadProcessId(hwnd, None) or 0)
        foreground_thread = int(
            user32.GetWindowThreadProcessId(foreground, None) or 0)
        attached = []
        for thread_id in (foreground_thread, target_thread):
            if thread_id and thread_id != current_thread and thread_id not in attached:
                if user32.AttachThreadInput(current_thread, thread_id, True):
                    attached.append(thread_id)
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetActiveWindow(hwnd)
            if focus_hwnd:
                user32.SetFocus(focus_hwnd)
        finally:
            for thread_id in reversed(attached):
                user32.AttachThreadInput(current_thread, thread_id, False)
        time.sleep(0.08)
        return _has_exact_focus(hwnd, focus_hwnd)
    except Exception:
        return False


class TextInjector:
    """把文本输入到当前活动编辑框"""

    def __init__(self, status_callback: Optional[Callable[[str], None]] = None,
                 config_getter: Optional[Callable[[str, object], object]] = None):
        self.status_callback = status_callback or (lambda msg: None)
        self._config_getter = config_getter or (
            lambda _key, default=None: default)
        self._injection_generation = 0
        self.last_receipt: Optional[InjectionReceipt] = None

    def inject(self, text: str, copy_to_clipboard: bool = False,
               _target_hwnd: int = 0, **legacy) -> bool:
        """Inject text using a target-specific strategy."""
        if not text:
            return False
        if "restore_clipboard" in legacy:
            copy_to_clipboard = not bool(legacy["restore_clipboard"])
        target_hwnd = int(_target_hwnd or 0)
        if not target_hwnd:
            try:
                target_hwnd = int(
                    ctypes.windll.user32.GetForegroundWindow() or 0)
            except Exception:
                target_hwnd = 0
        target = detect_target(target_hwnd)
        mode = str(self._config_getter(
            "input_compatibility_mode", "auto") or "auto").lower()
        if mode not in {"auto", "fast", "compatible"}:
            mode = "auto"
        compatible = mode == "compatible" or (
            mode == "auto" and target.is_wechat)
        # WeChat always uses the strict direct path. The legacy switch is
        # intentionally ignored because it can restore punctuation corruption.
        wechat_reliable = target.is_wechat
        if copy_to_clipboard:
            strategy = "clipboard"
        elif wechat_reliable:
            strategy = "wechat_transactional_paste"
        elif compatible and target.is_wechat:
            strategy = "wechat_compatible"
        elif compatible:
            strategy = "compatible"
        else:
            strategy = "fast"

        started = time.monotonic()
        if wechat_reliable and not copy_to_clipboard:
            success = self._wechat_safe_input(text, target.hwnd)
            self._log_attempt(target, strategy, text, success, started)
            return success
        if not copy_to_clipboard:
            success = False
            try:
                if compatible:
                    success = _type_unicode(
                        text, target_hwnd=target.hwnd, compatible=True,
                        wechat=target.is_wechat)
                else:
                    success = _type_unicode(text)
                if success:
                    hint = self._message(
                        "（微信兼容模式）", " (WeChat compatible)") if (
                            target.is_wechat and compatible) else ""
                    self.status_callback(self._message(
                        f"输入完成{hint}：{len(text)} 个字符",
                        f"Input complete{hint}: {len(text)} characters"))
            except Exception as exc:
                self.status_callback(self._message(f"直接输入失败：{exc}", f"Direct input failed: {exc}"))
            self._log_attempt(target, strategy, text, success, started)
            return success
        success = self._paste(text, keep_result=True)
        self._log_attempt(target, strategy, text, success, started)
        return success

    def _message(self, zh: str, en: str) -> str:
        """Return a runtime message in the language selected in Settings."""
        lang = str(self._config_getter("ui_lang", "zh_CN") or "zh_CN")
        return en if lang == "en_US" else zh

    @staticmethod
    def _log_attempt(target: InputTarget, strategy: str, text: str,
                     success: bool, started: float) -> None:
        """Log metadata only, never the recognized text."""
        _logger.info(
            "[TextInjector] target=%s pid=%s class=%s strategy=%s "
            "chars=%s punctuation=%s success=%s elapsed_ms=%.1f",
            target.process_name or "unknown", target.pid,
            target.window_class or "unknown", strategy, len(text),
            sum(ch in PUNCTUATION for ch in text), success,
            (time.monotonic() - started) * 1000.0)

    def inject_with_receipt(self, text: str, copy_to_clipboard: bool = False,
                            keyboard_generation: int = 0,
                            target_hwnd: Optional[int] = None) -> InjectionReceipt:
        """Inject and capture the exact top-level and focused destination."""
        try:
            target = (int(target_hwnd) if target_hwnd is not None else
                      int(ctypes.windll.user32.GetForegroundWindow()))
        except Exception:
            target = 0
        focus_before = _focused_control_for_window(target)
        success = self.inject(
            text, copy_to_clipboard=copy_to_clipboard, _target_hwnd=target)
        focus_after = (_focused_control_for_window(target)
                       if success and is_foreground(target) else 0)
        self._injection_generation += 1
        receipt = InjectionReceipt(
            success=success, target_hwnd=target, text=text,
            timestamp=time.monotonic(), generation=self._injection_generation,
            keyboard_generation=int(keyboard_generation),
            focus_hwnd=int(focus_after or focus_before),
        )
        self.last_receipt = receipt
        return receipt

    def can_replace(self, receipt: Optional[InjectionReceipt], *, timeout_s: float,
                    current_generation: int, keyboard_generation: int) -> bool:
        if not receipt or not receipt.success or not receipt.target_hwnd:
            return False
        if time.monotonic() - receipt.timestamp > max(1.0, timeout_s):
            return False
        if receipt.generation != current_generation:
            return False
        if receipt.keyboard_generation != keyboard_generation:
            return False
        try:
            user32 = ctypes.windll.user32
            if not user32.IsWindow(receipt.target_hwnd):
                return False
            if receipt.focus_hwnd and (
                    not user32.IsWindow(receipt.focus_hwnd)
                    or _root_window(receipt.focus_hwnd)
                    != _root_window(receipt.target_hwnd)):
                return False
            return True
        except Exception:
            return False

    @staticmethod
    def _collapse_selection(receipt: InjectionReceipt) -> None:
        """Collapse a tentative selection back to its right/end edge."""
        try:
            if _activate_window(receipt.target_hwnd, receipt.focus_hwnd):
                _tap_virtual_key(_VK_RIGHT)
        except Exception:
            pass

    @staticmethod
    def _select_previous_text(receipt: InjectionReceipt) -> bool:
        """Select exactly the prior VoxAI text immediately before the caret."""
        units = _cursor_unit_count(receipt.text)
        if units <= 0 or not _activate_window(
                receipt.target_hwnd, receipt.focus_hwnd):
            return False
        # The correction dialog necessarily owns focus while the user edits.
        # Restore the recorded editor and move its caret to the end ourselves;
        # the user must never have to click the old textbox before saving.
        if not _send_virtual_hotkey(_VK_CONTROL, _VK_END):
            return False
        time.sleep(0.06)
        if not _has_exact_focus(receipt.target_hwnd, receipt.focus_hwnd):
            return False
        shift_down = False
        try:
            if not _send_virtual_key_events([(_VK_SHIFT, False)]):
                return False
            shift_down = True
            remaining = units
            while remaining:
                if not _has_exact_focus(
                        receipt.target_hwnd, receipt.focus_hwnd):
                    return False
                chunk = min(80, remaining)
                events = []
                for _index in range(chunk):
                    events.extend(((_VK_LEFT, False), (_VK_LEFT, True)))
                if not _send_virtual_key_events(events):
                    return False
                remaining -= chunk
                if remaining:
                    time.sleep(0.004)
            return _has_exact_focus(
                receipt.target_hwnd, receipt.focus_hwnd)
        finally:
            if shift_down:
                _send_virtual_key_events([(_VK_SHIFT, True)])

    def _delete_receipt_text(self, receipt: InjectionReceipt) -> bool:
        """Delete only the recorded VoxAI tail, without relying on text selection."""
        units = _cursor_unit_count(receipt.text)
        if units <= 0 or not _activate_window(
                receipt.target_hwnd, receipt.focus_hwnd):
            return False
        if not _send_virtual_hotkey(_VK_CONTROL, _VK_END):
            return False
        time.sleep(0.08)
        if not _has_exact_focus(receipt.target_hwnd, receipt.focus_hwnd):
            return False

        target = detect_target(receipt.target_hwnd)
        remaining = units
        while remaining:
            if not _has_exact_focus(receipt.target_hwnd, receipt.focus_hwnd):
                return False
            # Avoid leaving a large Backspace burst queued before replacement.
            chunk = min(16 if target.is_wechat else 64, remaining)
            events = []
            for _index in range(chunk):
                events.extend(((_VK_BACK, False), (_VK_BACK, True)))
            if not _send_virtual_key_events(events):
                return False
            remaining -= chunk
            if target.is_wechat:
                time.sleep(0.025)
                if not settle_target(receipt.target_hwnd, timeout_ms=120):
                    return False
            elif remaining:
                time.sleep(0.006)

        if target.is_wechat:
            time.sleep(0.20)
            if not settle_target(receipt.target_hwnd, timeout_ms=200):
                return False
        else:
            time.sleep(0.08)
        if not _has_exact_focus(receipt.target_hwnd, receipt.focus_hwnd):
            return False
        self.status_callback(self._message(
            f"已删除本次旧语音文字：{units} 个字符",
            f"Previous voice input removed: {units} characters"))
        return True
    def replace_receipt(self, receipt: InjectionReceipt, text: str,
                        copy_to_clipboard: bool = False,
                        keyboard_generation: int = 0) -> InjectionReceipt:
        """Delete the entire prior voice output, then inject the complete correction."""
        if not text or not self._delete_receipt_text(receipt):
            self.last_receipt = receipt
            return InjectionReceipt(
                False, receipt.target_hwnd, text, time.monotonic(),
                receipt.generation, keyboard_generation, receipt.focus_hwnd)

        success = self.inject(
            text, copy_to_clipboard=bool(copy_to_clipboard),
            _target_hwnd=receipt.target_hwnd)
        if not success:
            # Best-effort rollback prevents a failed second injection from
            # silently leaving the user's textbox empty. Invalidate the old
            # receipt so a retry can never delete an unrelated preceding range.
            rolled_back = self.inject(
                receipt.text, copy_to_clipboard=bool(copy_to_clipboard),
                _target_hwnd=receipt.target_hwnd)
            self._injection_generation += 1
            failed = InjectionReceipt(
                False, receipt.target_hwnd,
                receipt.text if rolled_back else "", time.monotonic(),
                self._injection_generation, keyboard_generation,
                receipt.focus_hwnd)
            self.last_receipt = failed
            self.status_callback(self._message(
                "修正文字重新输入失败，已恢复原文字"
                if rolled_back else "旧文字已删除，但修正文字重新输入失败",
                "Corrected re-input failed; original text was restored"
                if rolled_back else
                "Corrected re-input failed after old text was deleted"))
            return failed

        self._injection_generation += 1
        focus = (_focused_control_for_window(receipt.target_hwnd)
                 or receipt.focus_hwnd)
        replacement = InjectionReceipt(
            True, receipt.target_hwnd, text, time.monotonic(),
            self._injection_generation, keyboard_generation, focus)
        self.last_receipt = replacement
        self.status_callback(self._message(
            f"完整修正文字已重新输入：{len(text)} 个字符",
            f"Complete corrected text re-entered: {len(text)} characters"))
        return replacement
    def _paste(self, text: str, keep_result: bool,
               target_hwnd: int = 0) -> bool:
        if not keep_result:
            return self._wechat_safe_input(text, target_hwnd)
        try:
            pyperclip.copy(text)
            time.sleep(0.05)
            pyautogui.hotkey("ctrl", "v")
            self.status_callback(self._message(f"输入完成：{len(text)} 个字符", f"Input complete: {len(text)} characters"))
            return True
        except Exception as exc:
            self.status_callback(self._message(f"粘贴失败，正在改用直接输入：{exc}", f"Paste failed; using direct input: {exc}"))
            return self._fallback_unicode(text)

    def paste_dictation(self, text, target, cancelled=lambda: False):
        """Reuse the WeChat-safe clipboard transaction with an exact focus guard."""
        if not text or any(ord(ch) < 32 or ch in "\x7f\u0085\u2028\u2029" for ch in text) or not target:
            return False
        guard = lambda: not cancelled() and focused_dictation_target() == target
        if not guard() or not wait_for_modifiers():
            return False
        return self._wechat_safe_input(text, target[0], guard=guard, announce=False)

    def _wechat_safe_input(self, text: str, target_hwnd: int, *, guard=None, announce=True) -> bool:
        """Paste one complete WeChat transaction, then restore the clipboard.

        This deliberately avoids COM/OLE. The sequence guard preserves
        anything the user copies while the transaction is in progress.
        """
        snapshot = None
        injected_sequence = 0
        try:
            if (guard is not None and not guard()) or (target_hwnd and not is_foreground(target_hwnd)):
                return False
            snapshot = capture_snapshot()
            if not snapshot.restorable:
                self.status_callback(self._message(
                    "当前剪贴板格式无法安全暂存，微信整段输入已取消",
                    "The current clipboard cannot be safely preserved; WeChat input was cancelled"))
                return False
            injected_sequence = replace_with_text(text)
            time.sleep(0.08)
            if (guard is not None and not guard()) or (target_hwnd and not is_foreground(target_hwnd)):
                return False
            if not _send_virtual_hotkey(_VK_CONTROL, _VK_V):
                return False
            time.sleep(0.35)
            settle_target(target_hwnd, timeout_ms=250)
            success = bool(not target_hwnd or is_foreground(target_hwnd))
            if success and announce:
                self.status_callback(self._message(
                    f"微信整段输入完成：{len(text)} 个字符",
                    f"WeChat complete-text input finished: {len(text)} characters"))
            return success
        except Exception as exc:
            self.status_callback(self._message(
                f"微信整段输入失败：{exc}",
                f"WeChat complete-text input failed: {exc}"))
            return False
        finally:
            if snapshot is not None and injected_sequence:
                try:
                    if sequence_number() == injected_sequence:
                        if not restore_snapshot(snapshot, injected_sequence):
                            _logger.warning("[TextInjector] Win32 clipboard restore failed")
                    else:
                        _logger.info(
                            "[TextInjector] clipboard changed by user; keep the newer content")
                except Exception as exc:
                    _logger.warning(
                        "[TextInjector] Win32 clipboard restore exception: %s", exc)

    def _fallback_unicode(self, text: str, *, target_hwnd: int = 0,
                          wechat: Optional[bool] = None) -> bool:
        try:
            hwnd = int(target_hwnd or
                       ctypes.windll.user32.GetForegroundWindow() or 0)
        except Exception:
            hwnd = int(target_hwnd or 0)
        target = detect_target(hwnd)
        is_wechat_target = target.is_wechat if wechat is None else bool(wechat)
        mode = str(self._config_getter(
            "input_compatibility_mode", "auto") or "auto").lower()
        compatible = mode == "compatible" or (
            mode == "auto" and is_wechat_target)
        try:
            success = (_type_unicode(
                text, target_hwnd=hwnd, compatible=True,
                wechat=is_wechat_target) if compatible else _type_unicode(text))
            if not success:
                self.status_callback(self._message("直接输入未完成", "Direct input was incomplete"))
            return success
        except Exception as exc:
            self.status_callback(self._message(f"输入失败：{exc}", f"Input failed: {exc}"))
            return False
