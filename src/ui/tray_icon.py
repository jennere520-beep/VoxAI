"""系统托盘图标模块 - Windows 平台"""
import ctypes
from ctypes import wintypes
import os
import tempfile
import threading
from typing import Callable, Optional

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw

from ui.theme import get_asset_path
from utils.i18n import t


class _NotifyIconIdentifier(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hwnd", wintypes.HWND),
                ("uid", wintypes.UINT), ("guid", ctypes.c_byte * 16)]


class TrayIcon:
    """Windows 系统托盘图标"""

    WM_TRAY = win32con.WM_USER + 20

    def __init__(self,
                 title: str = "VoxAI",
                 on_show: Optional[Callable[[], None]] = None,
                 on_toggle_record: Optional[Callable[[], None]] = None,
                 on_settings: Optional[Callable[[], None]] = None,
                 on_exit: Optional[Callable[[], None]] = None,
                 on_admin_restart: Optional[Callable[[], None]] = None):
        self.title = title
        self.on_show = on_show
        self.on_toggle_record = on_toggle_record
        self.on_settings = on_settings
        self.on_exit = on_exit
        self.on_admin_restart = on_admin_restart

        self._hwnd = None
        self._icon = None
        self._temp_ico: Optional[str] = None
        self._visible = False
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._taskbar_created = 0

    def is_available(self) -> bool:
        """An old successful NIM_ADD is not proof the shell still has our icon."""
        hwnd = self._hwnd
        if not (self._running and self._visible and hwnd):
            return False
        try:
            query = ctypes.windll.shell32.Shell_NotifyIconGetRect
            query.argtypes = (ctypes.POINTER(_NotifyIconIdentifier), ctypes.POINTER(wintypes.RECT))
            query.restype = ctypes.c_long
            identity = _NotifyIconIdentifier()
            identity.cbSize, identity.hwnd = ctypes.sizeof(identity), hwnd
            rect = wintypes.RECT()
            return query(ctypes.byref(identity), ctypes.byref(rect)) == 0
        except (AttributeError, OSError, ValueError):
            return False

    # ─── 图标生成 ─────────────────────────────────

    @staticmethod
    def _create_icon_image() -> Image.Image:
        """加载球体图标；找不到资产时回退手绘麦克风"""
        orb = get_asset_path("orb.png")
        if orb.exists():
            try:
                return Image.open(orb).convert("RGBA").resize((64, 64), Image.LANCZOS)
            except Exception:
                pass
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # 圆形背景
        draw.ellipse([2, 2, 62, 62], fill=(52, 152, 219, 255), outline=(41, 128, 185, 255), width=2)
        # 麦克风柄
        draw.rounded_rectangle([26, 18, 38, 42], radius=4, fill=(255, 255, 255, 255))
        # 麦克风底座
        draw.arc([20, 32, 44, 52], start=0, end=180, fill=(255, 255, 255, 255), width=3)
        draw.line([(32, 52), (32, 58)], fill=(255, 255, 255, 255), width=3)
        draw.line([(24, 58), (40, 58)], fill=(255, 255, 255, 255), width=3)
        return img

    # ─── 消息循环 ─────────────────────────────────

    def _winproc(self, hwnd, msg, wparam, lparam):
        if self._taskbar_created and msg == self._taskbar_created:
            # Windows also sends this on some DPI changes. Re-register by the
            # same HWND/id, keeping popup actions and icon ownership intact.
            self._visible = False
            self._add_icon()
            return 0
        if msg == self.WM_TRAY:
            if lparam == win32con.WM_LBUTTONUP:
                if self.on_show:
                    self.on_show()
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_menu()
        elif msg == win32con.WM_COMMAND:
            cmd = win32api.LOWORD(wparam)
            self._on_menu_command(cmd)
        elif msg == win32con.WM_DESTROY:
            self._destroy_icon()
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, 1000, t("tray.show"))
        win32gui.AppendMenu(menu, win32con.MF_STRING, 1001, t("tray.toggle"))
        win32gui.AppendMenu(menu, win32con.MF_STRING, 1002, t("tray.settings"))
        win32gui.AppendMenu(menu, win32con.MF_STRING, 1004, t("tray.admin_restart"))
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, 1003, t("tray.exit"))

        pos = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(self._hwnd)
        win32gui.TrackPopupMenu(menu, win32con.TPM_LEFTALIGN, pos[0], pos[1], 0, self._hwnd, None)
        win32gui.PostMessage(self._hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

    def _on_menu_command(self, cmd: int):
        if cmd == 1000:
            if self.on_show:
                self.on_show()
        elif cmd == 1001:
            if self.on_toggle_record:
                self.on_toggle_record()
        elif cmd == 1002:
            if self.on_settings:
                self.on_settings()
        elif cmd == 1004:
            if self.on_admin_restart:
                self.on_admin_restart()
        elif cmd == 1003:
            if self.on_exit:
                self.on_exit()

    # ─── 生命周期 ─────────────────────────────────

    def start(self):
        if self._running or (self._thread is not None and self._thread.is_alive()):
            return
        self._running = True
        self._thread = threading.Thread(target=self._message_loop, daemon=True)
        self._thread.start()

    def _message_loop(self):
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "AI_VOICE_INPUT_TRAY"
        wc.lpfnWndProc = self._winproc
        class_atom = None
        try:
            self._taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
            class_atom = win32gui.RegisterClass(wc)
            self._hwnd = win32gui.CreateWindow(
                class_atom, self.title, 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
            self._add_icon()
            if self._running:
                win32gui.PumpMessages()
        except win32gui.error:
            # A failed notification area never prevents standard minimizing.
            pass
        finally:
            self._running = False
            hwnd = self._hwnd
            self._destroy_icon()
            if hwnd and win32gui.IsWindow(hwnd):
                win32gui.DestroyWindow(hwnd)
            self._hwnd = None
            if class_atom is not None:
                win32gui.UnregisterClass(class_atom, wc.hInstance)

    def _add_icon(self):
        if not self._hwnd or not self._running:
            return
        try:
            if not self._icon:
                # Use the exact multiresolution icon that is in the EXE and
                # on the installer shortcuts. Retain the fallback if missing.
                try:
                    self._icon = win32gui.LoadImage(
                        0, str(get_asset_path("app.ico")), win32con.IMAGE_ICON, 0, 0,
                        win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
                except (win32gui.error, OSError):
                    fd, path = tempfile.mkstemp(prefix="voxai-tray-", suffix=".ico")
                    os.close(fd)
                    self._temp_ico = path
                    try:
                        self._create_icon_image().save(path, format="ICO", sizes=[(64, 64)])
                        self._icon = win32gui.LoadImage(
                            0, path, win32con.IMAGE_ICON, 0, 0,
                            win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
                    finally:
                        self._unlink_temporary_icon()
            nid = (self._hwnd, 0, win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
                   self.WM_TRAY, self._icon, self.title)
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
            self._visible = True
        except (win32gui.error, OSError):
            self._visible = False

    def _destroy_icon(self):
        if self._hwnd and self._visible:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 0))
            except win32gui.error:
                pass  # Explorer may already have deleted the icon.
        self._visible = False
        if self._icon:
            icon, self._icon = self._icon, None
            try:
                win32gui.DestroyIcon(icon)
            except win32gui.error:
                pass
        self._unlink_temporary_icon()

    def _unlink_temporary_icon(self):
        if self._temp_ico:
            try:
                os.remove(self._temp_ico)
            except OSError:
                return
            else:
                self._temp_ico = None

    def stop(self):
        self._running = False
        hwnd = self._hwnd
        if hwnd and win32gui.IsWindow(hwnd):
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
