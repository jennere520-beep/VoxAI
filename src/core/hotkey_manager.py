"""全局热键管理模块 - 基于 pywin32 RegisterHotKey

为什么不用 keyboard 库：其低级键盘钩子（WH_KEYBOARD_LL）有回调超时限制，
长时间后台运行可能被系统静默摘除，导致热键莫名失效。
RegisterHotKey 是 Windows 官方全局热键机制，消息泵驱动，长期运行稳定。

泵线程异常死亡时句柄与注册由 Windows 自动回收，此处负责暴露健康状态，
由 app 的看门狗重建（生产事故教训：泵死了注册还占着，必须自愈）。

双通道热键：RegisterHotKey 为主，WH_KEYBOARD_LL 低级钩子为备用——
前台程序（音乐播放器/游戏/提权应用）抢在系统热键前截走按键时，
LL 钩子后装先调，能抢在普通应用钩子之前看到按键；两通道 250ms 去重。
"""
import ctypes
import logging
import threading
import time
from ctypes import wintypes
from typing import Callable, Dict, Optional, Tuple

import win32api
import win32con
import win32gui

_logger = logging.getLogger("voice_input")


class HotkeyManager:
    """RegisterHotKey 实现的全局热键"""

    WM_TASK = win32con.WM_USER + 100
    _CLASS_NAME = "AI_VOICE_INPUT_HOTKEY_WND"

    def __init__(self):
        self._callbacks: Dict[str, Callable[[], None]] = {}
        self._hotkeys: Dict[str, str] = {}
        self._ids: Dict[str, int] = {}      # name -> hotkey id
        self._names: Dict[int, str] = {}    # id -> name
        self._next_id = 1

        self._thread: Optional[threading.Thread] = None
        self._hwnd: Optional[int] = None
        self._ready = threading.Event()

        self._task_lock = threading.Lock()
        self._task_seq = 0
        self._tasks: Dict[int, Callable[[], None]] = {}

        # LL 备用通道状态
        self._ll_hook = None
        self._ll_hook_proc = None
        self._combo_map: Dict[Tuple[int, int], str] = {}   # (mods, vk) -> name
        self._last_hk_fire: Dict[str, float] = {}          # name -> 最近一次 WM_HOTKEY 到达时间（去重用）
        self._typing_activity_callback: Optional[Callable[[], None]] = None
        self._confirmation_key_callback: Optional[Callable[[], None]] = None
        self._last_typing_activity = 0.0
        self._last_confirmation_key = 0.0

    # ─── 热键解析 ─────────────────────────────────

    @staticmethod
    def _parse(hotkey: str) -> Tuple[int, int]:
        """把 'ctrl+alt+r' 解析成 (modifiers, vk)"""
        mods = 0
        key = None
        for part in hotkey.lower().split("+"):
            part = part.strip()
            if part in ("ctrl", "control"):
                mods |= win32con.MOD_CONTROL
            elif part == "alt":
                mods |= win32con.MOD_ALT
            elif part == "shift":
                mods |= win32con.MOD_SHIFT
            elif part in ("win", "meta", "super"):
                mods |= win32con.MOD_WIN
            elif part:
                key = part
        if not key:
            raise ValueError(f"无法解析热键: {hotkey}")
        return mods, HotkeyManager._vk_for(key)

    @staticmethod
    def _vk_for(key: str) -> int:
        if len(key) == 1:
            return win32api.VkKeyScan(key) & 0xFF
        fkeys = {f"f{i}": win32con.VK_F1 + i - 1 for i in range(1, 13)}
        special = {
            "space": win32con.VK_SPACE, "enter": win32con.VK_RETURN,
            "return": win32con.VK_RETURN, "tab": win32con.VK_TAB,
            "esc": win32con.VK_ESCAPE, "escape": win32con.VK_ESCAPE,
            "up": win32con.VK_UP, "down": win32con.VK_DOWN,
            "left": win32con.VK_LEFT, "right": win32con.VK_RIGHT,
            "backspace": win32con.VK_BACK, "delete": win32con.VK_DELETE,
            "home": win32con.VK_HOME, "end": win32con.VK_END,
            "pageup": win32con.VK_PRIOR, "pagedown": win32con.VK_NEXT,
        }
        if key in fkeys:
            return fkeys[key]
        if key in special:
            return special[key]
        raise ValueError(f"不支持的按键: {key}")

    # ─── 消息泵线程 ───────────────────────────────

    def _ensure_thread(self) -> bool:
        if self._thread and self._thread.is_alive() and self._hwnd:
            return True
        self._ready.clear()
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)
        return bool(self._hwnd)

    def _pump(self) -> None:
        try:
            wc = win32gui.WNDCLASS()
            wc.hInstance = win32api.GetModuleHandle(None)
            wc.lpszClassName = self._CLASS_NAME
            wc.lpfnWndProc = self._winproc
            try:
                class_atom = win32gui.RegisterClass(wc)
            except win32gui.error:
                class_atom = self._CLASS_NAME  # 同进程重复创建时类已存在
            self._hwnd = win32gui.CreateWindow(
                class_atom, "hotkey-pump", 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None
            )
        except Exception as e:
            _logger.warning(f"[HotkeyManager] 创建消息窗口失败: {e}")
            self._ready.set()
            return
        self._ready.set()
        self._install_ll_hook()  # LL 备用通道与泵同生共死（泵有消息循环，钩子才能工作）
        try:
            win32gui.PumpMessages()
        except Exception as e:
            # 泵死后窗口与热键注册由 Windows 回收，app 看门狗负责重建
            _logger.warning(f"[HotkeyManager] 消息泵异常退出: {e}")
        finally:
            self._uninstall_ll_hook()
            self._hwnd = None

    def _winproc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_HOTKEY:
            name = self._names.get(wparam)
            cb = self._callbacks.get(name) if name else None
            # 观测点：泵→回调段是否通畅（热键失效排查用）
            _logger.info(f"[HotkeyManager] 收到热键消息: {name}")
            # 去重时间戳：LL 备用通道据此判断本次按键 RegisterHotKey 已生效
            self._last_hk_fire[name] = time.monotonic()
            if cb:
                try:
                    cb()
                except Exception as e:
                    _logger.warning(f"[HotkeyManager] 热键回调异常 ({name}): {e}")
            return 0
        if msg == self.WM_TASK:
            with self._task_lock:
                task = self._tasks.pop(wparam, None)
            if task:
                task()
            return 0
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _run_in_pump(self, fn: Callable[[], None]) -> None:
        """RegisterHotKey 必须在泵线程调用；投递任务并等待完成"""
        if not self._ensure_thread():
            _logger.warning("[HotkeyManager] 消息泵不可用")
            return
        done = threading.Event()

        def wrapper():
            try:
                fn()
            finally:
                done.set()

        with self._task_lock:
            self._task_seq += 1
            token = self._task_seq
            self._tasks[token] = wrapper
        win32gui.PostMessage(self._hwnd, self.WM_TASK, token, 0)
        done.wait(timeout=5)

    # ─── LL 低级键盘钩子（备用通道）─────────────────
    # 场景：前台程序（播放器/游戏/提权应用）抢在 RegisterHotKey 之前截走按键，
    # WM_HOTKEY 永远不到达。LL 钩子后装先调，能抢在普通应用钩子之前看到按键。
    # 与 RegisterHotKey 双通道并存；命中即吞掉（语义与 RegisterHotKey 一致）。
    _WH_KEYBOARD_LL = 13
    _WM_KEYDOWN = 0x0100
    _WM_SYSKEYDOWN = 0x0104
    _LLKHF_INJECTED = 0x10
    _TYPING_NOTICE_INTERVAL = 0.08
    _TYPING_SPECIAL_KEYS = frozenset((
        win32con.VK_BACK, win32con.VK_TAB, win32con.VK_RETURN,
        win32con.VK_SPACE, win32con.VK_DELETE, 0xE5,  # VK_PROCESSKEY
    ))
    _MODIFIER_KEYS = frozenset((
        win32con.VK_SHIFT, win32con.VK_CONTROL, win32con.VK_MENU,
        win32con.VK_LSHIFT, win32con.VK_RSHIFT,
        win32con.VK_LCONTROL, win32con.VK_RCONTROL,
        win32con.VK_LMENU, win32con.VK_RMENU,
        win32con.VK_LWIN, win32con.VK_RWIN,
    ))

    def set_typing_activity_callback(
        self, callback: Optional[Callable[[], None]]
    ) -> None:
        """设置全局文字输入活动通知；只通知活动，不暴露或保存具体按键。"""
        self._typing_activity_callback = callback

    def set_confirmation_key_callback(
        self, callback: Optional[Callable[[], None]]
    ) -> None:
        """Notify that an unmodified physical Enter key was pressed.

        No virtual-key value or typed content leaves this class.  The caller
        decides whether a confirmation bubble is currently eligible.
        """
        self._confirmation_key_callback = callback

    @staticmethod
    def _is_confirmation_key(vk: int, *, ctrl: bool = False,
                             alt: bool = False, shift: bool = False,
                             win: bool = False) -> bool:
        """Only a plain Enter (including numpad Enter) may confirm a bubble."""
        return (int(vk) == win32con.VK_RETURN
                and not (ctrl or alt or shift or win))

    @classmethod
    def _is_typing_key(cls, vk: int) -> bool:
        """文字、数字、常用标点和编辑键；不包含方向键、功能键与修饰键。"""
        return (
            0x30 <= vk <= 0x5A
            or win32con.VK_NUMPAD0 <= vk <= win32con.VK_NUMPAD9
            or 0xBA <= vk <= 0xC0
            or 0xDB <= vk <= 0xDE
            or vk in cls._TYPING_SPECIAL_KEYS
        )

    class _KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_void_p)]

    def _install_ll_hook(self) -> None:
        try:
            u32 = ctypes.windll.user32
            u32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                           ctypes.c_size_t, ctypes.c_void_p]
            u32.CallNextHookEx.restype = ctypes.c_long
            u32.GetAsyncKeyState.restype = ctypes.c_short
            self._ll_hook_proc = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_int, ctypes.c_size_t,
                ctypes.POINTER(self._KBDLLHOOKSTRUCT))(self._ll_keyboard_proc)
            # LL 钩子在安装线程上下文执行，hMod 传 NULL（传模块句柄反而装不上）
            self._ll_hook = u32.SetWindowsHookExW(
                self._WH_KEYBOARD_LL, self._ll_hook_proc, None, 0)
            if not self._ll_hook:
                _logger.warning(f"[HotkeyManager] LL 钩子安装失败: err={ctypes.GetLastError()}")
        except Exception as e:
            _logger.warning(f"[HotkeyManager] LL 钩子安装异常: {e}")

    def _uninstall_ll_hook(self) -> None:
        if self._ll_hook:
            try:
                ctypes.windll.user32.UnhookWindowsHookEx(self._ll_hook)
            except Exception:
                pass
            self._ll_hook = None

    def _ll_keyboard_proc(self, ncode, wparam, pdata):
        """LL 回调：必须极速返回（超时会拖累全系统输入并被系统摘除）"""
        try:
            if ncode == 0 and wparam in (self._WM_KEYDOWN, self._WM_SYSKEYDOWN):
                vk = pdata.contents.vkCode
                u32 = ctypes.windll.user32
                mods = 0
                ctrl = bool(u32.GetAsyncKeyState(win32con.VK_CONTROL) & 0x8000)
                alt = bool(u32.GetAsyncKeyState(win32con.VK_MENU) & 0x8000)
                shift = bool(u32.GetAsyncKeyState(win32con.VK_SHIFT) & 0x8000)
                win = bool((u32.GetAsyncKeyState(win32con.VK_LWIN) & 0x8000) or
                           (u32.GetAsyncKeyState(win32con.VK_RWIN) & 0x8000))
                if ctrl:
                    mods |= win32con.MOD_CONTROL
                if alt:
                    mods |= win32con.MOD_ALT
                if shift:
                    mods |= win32con.MOD_SHIFT
                if win:
                    mods |= win32con.MOD_WIN

                flags = pdata.contents.flags
                callback = self._typing_activity_callback
                now = time.monotonic()
                if (callback and not flags & self._LLKHF_INJECTED
                        and not (ctrl or alt or win) and self._is_typing_key(vk)
                        and now - self._last_typing_activity >= self._TYPING_NOTICE_INTERVAL):
                    self._last_typing_activity = now
                    try:
                        callback()
                    except Exception:
                        pass

                name = self._combo_map.get((mods, vk))
                if name:
                    self._schedule_ll_fire(name)
                    return 1  # 命中即吞掉，行为与 RegisterHotKey 一致

                confirm = self._confirmation_key_callback
                if (confirm and not flags & self._LLKHF_INJECTED
                        and self._is_confirmation_key(
                            vk, ctrl=ctrl, alt=alt, shift=shift, win=win)
                        and now - self._last_confirmation_key >= 0.12):
                    self._last_confirmation_key = now
                    try:
                        confirm()
                    except Exception:
                        pass
        except Exception:
            pass
        return ctypes.windll.user32.CallNextHookEx(None, ncode, wparam, pdata)

    def _schedule_ll_fire(self, name: str) -> None:
        """LL 通道触发：250ms 后判定——若 WM_HOTKEY 已先到（RegisterHotKey 生效），
        跳过避免双触发；只有 RegisterHotKey 被前台抢走时才真正执行"""
        cb = self._callbacks.get(name)
        if not cb:
            return

        def deferred():
            if time.monotonic() - self._last_hk_fire.get(name, 0.0) > 0.3:
                _logger.info(f"[HotkeyManager] LL 备用通道触发: {name}")
                try:
                    cb()
                except Exception as e:
                    _logger.warning(f"[HotkeyManager] LL 回调异常 ({name}): {e}")

        timer = threading.Timer(0.25, deferred)
        timer.daemon = True
        timer.start()

    # ─── 注册/注销 ────────────────────────────────

    def register_all(self, bindings: Dict[str, Tuple[str, Callable[[], None]]]) -> bool:
        """整体重建热键。bindings: {name: (hotkey_str, callback)}

        失败明细写入 self.last_failures（{name: 错误信息}），供冲突提示。
        """
        results: Dict[str, bool] = {}
        self.last_failures: Dict[str, str] = {}

        def do_register():
            for hid in list(self._ids.values()):
                try:
                    win32gui.UnregisterHotKey(self._hwnd, hid)
                except Exception:
                    pass
            self._ids.clear()
            self._names.clear()
            self._callbacks.clear()
            self._hotkeys.clear()
            self._combo_map.clear()

            for name, (hotkey, cb) in bindings.items():
                try:
                    mods, vk = self._parse(hotkey)
                    hid = self._next_id
                    self._next_id += 1
                    # MOD_NOREPEAT：按住不重复触发
                    win32gui.RegisterHotKey(
                        self._hwnd, hid, mods | win32con.MOD_NOREPEAT, vk
                    )
                    self._ids[name] = hid
                    self._names[hid] = name
                    self._callbacks[name] = cb
                    self._hotkeys[name] = hotkey
                    self._combo_map[(mods, vk)] = name
                    results[name] = True
                except Exception as e:
                    # 1409 = 组合已被其他程序注册（占用冲突）
                    _logger.warning(f"[HotkeyManager] 注册热键失败 ({name}={hotkey}): {e}")
                    results[name] = False
                    self.last_failures[name] = str(e)
                    # 注册失败也要保留回调与组合映射：LL 备用通道仍能投递该热键
                    self._callbacks[name] = cb
                    self._combo_map[(mods, vk)] = name

        self._run_in_pump(do_register)
        return bool(results) and all(results.values())

    # ─── 健康检测与冲突探测 ────────────────────────

    def is_healthy(self) -> bool:
        """热键泵是否存活（app 看门狗用）"""
        return bool(self._hwnd) and bool(self._thread and self._thread.is_alive())

    def ping(self, timeout: float = 3.0) -> bool:
        """探活：泵线程是否真实在处理消息。

        卡死形态：线程活着、注册还持有，但消息泵不再调度（WM_HOTKEY 与
        LL 回调全部静默）。liveness 检查看不出，必须真发一个任务验证。
        """
        if not self._hwnd:
            return False
        done = threading.Event()
        with self._task_lock:
            self._task_seq += 1
            token = self._task_seq
            self._tasks[token] = done.set
        try:
            win32gui.PostMessage(self._hwnd, self.WM_TASK, token, 0)
        except Exception:
            return False
        return done.wait(timeout=timeout)

    def probe(self, hotkey: str) -> bool:
        """探测组合键当前是否可注册（注册→立即注销）。格式错误/被占用返回 False"""
        available = {"ok": False}

        def do_probe():
            try:
                mods, vk = self._parse(hotkey)
                hid = self._next_id
                self._next_id += 1
                win32gui.RegisterHotKey(
                    self._hwnd, hid, mods | win32con.MOD_NOREPEAT, vk
                )
                win32gui.UnregisterHotKey(self._hwnd, hid)
                available["ok"] = True
            except Exception:
                available["ok"] = False

        self._run_in_pump(do_probe)
        return available["ok"]

    def unregister(self, name: Optional[str] = None) -> None:
        """注销热键；不传 name 则全部注销"""

        def do_unregister():
            if name is None:
                targets = list(self._ids.items())
            else:
                targets = [(name, self._ids.get(name))] if name in self._ids else []
            for n, hid in targets:
                if hid is not None:
                    try:
                        win32gui.UnregisterHotKey(self._hwnd, hid)
                    except Exception:
                        pass
                    self._names.pop(hid, None)
                self._ids.pop(n, None)
                self._callbacks.pop(n, None)
                self._hotkeys.pop(n, None)

        self._run_in_pump(do_unregister)

    def registered_hotkey(self, name: str = "record") -> Optional[str]:
        return self._hotkeys.get(name)

    def shutdown(self) -> None:
        """停止消息泵（应用退出时调用）"""
        self.unregister()
        if self._hwnd:
            try:
                win32gui.PostMessage(self._hwnd, win32con.WM_DESTROY, 0, 0)
            except Exception:
                pass
