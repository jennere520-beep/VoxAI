"""VoxAI 主题：柔和深空（夜晚）与柔光（白天）双模式

夜晚模式：卡片默认隐藏描边，鼠标悬停时浮现柔和线条；
白天模式：低饱和柔光配色。两套调色板均走"不刺眼"的低饱和路线。
"""
import sys
from pathlib import Path
import tkinter as tk
from typing import Optional

import customtkinter as ctk

# ─── 调色板 ─────────────────────────────────────
PALETTES = {
    "night": {
        "BG_DEEP": "#10132B",
        "BG_CARD": "#181D3D",
        "BG_CARD_LIGHT": "#20264E",
        "ACCENT_BLUE": "#7FB3E8",
        "ACCENT_INDIGO": "#7C86E8",
        "ACCENT_PURPLE": "#A07FE8",
        "ACCENT_PINK": "#E08AD8",
        "TEXT_MAIN": "#D9DCF0",
        "TEXT_MUTED": "#8A90B8",
        "DANGER": "#E06C7C",
        "SUCCESS": "#5CC8A0",
        "WARNING": "#E8B96A",
        "BORDER": "#3A4270",
    },
    "day": {
        "BG_DEEP": "#F2F4F8",
        "BG_CARD": "#FFFFFF",
        "BG_CARD_LIGHT": "#E8EBF4",
        "ACCENT_BLUE": "#6A9BD8",
        "ACCENT_INDIGO": "#6672C8",
        "ACCENT_PURPLE": "#8B6FD8",
        "ACCENT_PINK": "#C87FC8",
        "TEXT_MAIN": "#2A2E45",
        "TEXT_MUTED": "#6A7088",
        "DANGER": "#D06070",
        "SUCCESS": "#3DA888",
        "WARNING": "#D8A050",
        "BORDER": "#C9CEE0",
    },
}

_ACTIVE = "night"

# 悬浮球音律竖条与圆环渐变（两种模式通用，球体本身是深色的）
BAR_GRADIENT = ["#5AC8FA", "#6C7BFF", "#9D5CFF", "#D05CFF", "#FF5CE1"]
RIM_GRADIENT = ["#5AC8FA", "#6C7BFF", "#9D5CFF", "#FF5CE1"]

# 兼容旧引用（夜晚值；新代码请用 current()）
_p = PALETTES["night"]
BG_DEEP = _p["BG_DEEP"]
BG_CARD = _p["BG_CARD"]
BG_CARD_LIGHT = _p["BG_CARD_LIGHT"]
ACCENT_BLUE = _p["ACCENT_BLUE"]
ACCENT_INDIGO = _p["ACCENT_INDIGO"]
ACCENT_PURPLE = _p["ACCENT_PURPLE"]
ACCENT_PINK = _p["ACCENT_PINK"]
TEXT_MAIN = _p["TEXT_MAIN"]
TEXT_MUTED = _p["TEXT_MUTED"]
DANGER = _p["DANGER"]
SUCCESS = _p["SUCCESS"]
WARNING = _p["WARNING"]


def current(name: str) -> str:
    """取当前模式调色板颜色"""
    return PALETTES[_ACTIVE].get(name, PALETTES["night"].get(name, "#FFFFFF"))


def get_mode() -> str:
    return _ACTIVE


def resolve_mode(mode: str) -> str:
    """把 "system" 解析为实际的 night/day（读 Windows 个性化设置的浅色开关）"""
    if mode in PALETTES:
        return mode
    if mode == "system":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            winreg.CloseKey(key)
            return "day" if value == 1 else "night"
        except Exception:
            return "night"
    return "night"


def set_theme_mode(mode: str) -> None:
    """切换主题模式 night / day，并同步模块级常量"""
    global _ACTIVE
    global BG_DEEP, BG_CARD, BG_CARD_LIGHT, ACCENT_BLUE, ACCENT_INDIGO
    global ACCENT_PURPLE, ACCENT_PINK, TEXT_MAIN, TEXT_MUTED, DANGER, SUCCESS, WARNING
    if mode not in PALETTES:
        mode = "night"
    _ACTIVE = mode
    p = PALETTES[mode]
    BG_DEEP, BG_CARD, BG_CARD_LIGHT = p["BG_DEEP"], p["BG_CARD"], p["BG_CARD_LIGHT"]
    ACCENT_BLUE, ACCENT_INDIGO = p["ACCENT_BLUE"], p["ACCENT_INDIGO"]
    ACCENT_PURPLE, ACCENT_PINK = p["ACCENT_PURPLE"], p["ACCENT_PINK"]
    TEXT_MAIN, TEXT_MUTED = p["TEXT_MAIN"], p["TEXT_MUTED"]
    DANGER, SUCCESS, WARNING = p["DANGER"], p["SUCCESS"], p["WARNING"]
    ctk.set_appearance_mode("dark" if mode == "night" else "light")


def apply_theme() -> None:
    """应用全局主题（按当前 _ACTIVE 模式；不再强制 dark，否则白天模式启动会被压回深色）"""
    ctk.set_appearance_mode("dark" if _ACTIVE == "night" else "light")
    ctk.set_default_color_theme("dark-blue")


def get_asset_path(name: str) -> Path:
    """定位发行资产（图标等）：打包后读 _MEIPASS/assets，开发时读项目 release/assets"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = Path(sys._MEIPASS) / "assets" / name
        if p.exists():
            return p
    p = Path(__file__).resolve().parent.parent.parent / "release" / "assets" / name
    return p


WINDOWS_APP_ID = "VoxAI.Desktop"
# WM_SETICON does not own the HICON. Keep one set per DPI size alive until
# process exit, rather than recreating handles every time a window remaps.
_WINDOW_ICONS = {}


def set_windows_app_identity() -> bool:
    """Use the same desktop identity as the installer before creating any UI."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        name_size = wintypes.UINT()
        # MSIX has a manifest-controlled identity; leave it intact.
        if kernel.GetCurrentPackageFullName(ctypes.byref(name_size), None) != 15700:  # APPMODEL_ERROR_NO_PACKAGE
            return False
        set_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = (wintypes.LPCWSTR,)
        set_id.restype = ctypes.c_long
        return set_id(WINDOWS_APP_ID) == 0
    except (AttributeError, OSError):
        return False


def _set_native_icons(window, ico: Path) -> None:
    import ctypes as c
    from ctypes import wintypes as w

    user = c.windll.user32
    hwnd = int(window.wm_frame(), 16)
    if not hwnd:
        return
    load = user.LoadImageW
    load.argtypes = (w.HINSTANCE, w.LPCWSTR, w.UINT, c.c_int, c.c_int, w.UINT)
    load.restype = w.HANDLE
    send = user.SendMessageW
    send.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    send.restype = c.c_ssize_t
    try:
        dpi_for = user.GetDpiForWindow
        dpi_for.argtypes, dpi_for.restype = (w.HWND,), w.UINT
        dpi = dpi_for(hwnd) or 96
        for_dpi = user.GetSystemMetricsForDpi
        metric = lambda i: for_dpi(i, dpi)
    except AttributeError:
        metric = user.GetSystemMetrics
    for kind, x, y in ((0, 49, 50), (1, 11, 12)):  # ICON_SMALL / ICON_BIG
        width, height = metric(x), metric(y)
        if not (1 <= width <= 256 and 1 <= height <= 256):
            continue
        key = str(ico), width, height
        handle = _WINDOW_ICONS.get(key)
        if not handle:
            handle = load(None, key[0], 1, width, height, 0x0010)  # IMAGE_ICON / LR_LOADFROMFILE
            if handle:
                _WINDOW_ICONS[key] = handle
        if handle and send(hwnd, 0x007F, kind, 0) != handle:  # WM_GETICON
            send(hwnd, 0x0080, kind, handle)  # WM_SETICON


def set_window_icon(window, *, default: bool = False) -> None:
    """Give Tk one product icon for the window and, for roots, its dialogs."""
    try:
        ico = get_asset_path("app.ico")
        if ico.exists():
            if default and sys.platform == "win32":
                window.iconbitmap(default=str(ico))
            window.iconbitmap(str(ico))
            window._voxai_icon_applied = True
            if sys.platform == "win32":
                _set_native_icons(window, ico)
    except Exception:
        pass


def branded_root():
    """Attach the brand icon before first map, including for standard Tk dialogs."""
    set_windows_app_identity()
    root = ctk.CTk()
    if sys.platform == "win32":
        set_window_icon(root, default=True)

        def brand_dialog(event):
            window = event.widget
            if not isinstance(window, (tk.Tk, tk.Toplevel)):
                return
            if not getattr(window, "_voxai_icon_applied", False):
                set_window_icon(window)
            else:
                try:
                    _set_native_icons(window, get_asset_path("app.ico"))
                except (AttributeError, OSError, ValueError, tk.TclError):
                    pass

        # CTk installs its toolkit icon via a delayed callback. Bind the
        # actual top-level map once without interfering with widget maps.
        root.bind_all("<Map>", brand_dialog, add="+")
    else:
        set_window_icon(root)
    return root


def make_tool_window(window, no_activate: bool = False) -> None:
    """把窗口标记为工具窗口（WS_EX_TOOLWINDOW），不在任务栏显示图标。

    用于悬浮球/状态弹窗/HUD 这类无边框小窗。
    注意：必须用 wm_frame() 的外框句柄——winfo_id() 是内层控件句柄，
    设错窗口任务栏图标不会消失（生产事故坑，勿改回）。
    """
    try:
        import ctypes
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        WS_EX_NOACTIVATE = 0x08000000
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020

        hwnd = int(window.wm_frame(), 16)
        style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if no_activate:
            style |= WS_EX_NOACTIVATE
        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        # 触发样式重建，让任务栏按钮立即消失
        ctypes.windll.user32.SetWindowPos(
            hwnd, 0, 0, 0, 0, 0,
            SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED)
    except Exception:
        pass


def apply_titlebar_mode(window, mode: Optional[str] = None) -> None:
    """让原生标题栏跟随应用主题（Win10 1809+ 的 DWM 深色标题栏属性）。

    主窗口/设置/记忆等对话框都是原生标题栏，不随应用调色板变化，
    需要用 DwmSetWindowAttribute 显式指定深/浅。失败静默（维持系统默认）。
    """
    try:
        import ctypes
        dark = 1 if (mode or _ACTIVE) == "night" else 0
        window.update_idletasks()
        # 必须用 wm_frame() 的外框句柄，与 make_tool_window 同理
        hwnd = int(window.wm_frame(), 16)
        value = ctypes.c_int(dark)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))  # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE
    except Exception:
        pass


# ─── 控件着色 ───────────────────────────────────

def style_button(btn: ctk.CTkButton, primary: bool = True) -> None:
    if primary:
        btn.configure(fg_color=current("ACCENT_INDIGO"), hover_color=current("ACCENT_PURPLE"),
                      text_color="white", corner_radius=8)
    else:
        btn.configure(fg_color=current("BG_CARD_LIGHT"), hover_color=current("ACCENT_PURPLE"),
                      text_color=current("TEXT_MAIN"), border_width=1,
                      border_color=current("BORDER"), corner_radius=8)


def style_frame(frame: ctk.CTkFrame, hover_border: bool = True) -> None:
    """卡片：夜晚模式默认隐线，悬停浮现柔和线条；白天模式常显淡线"""
    if get_mode() == "night" and hover_border:
        frame.configure(fg_color=current("BG_CARD"), border_width=1,
                        border_color=current("BG_CARD"), corner_radius=10)

        def _enter(_e, f=frame):
            f.configure(border_color=current("BORDER"))

        def _leave(_e, f=frame):
            f.configure(border_color=current("BG_CARD"))

        frame.bind("<Enter>", _enter)
        frame.bind("<Leave>", _leave)
    else:
        frame.configure(fg_color=current("BG_CARD"), border_width=1,
                        border_color=current("BORDER"), corner_radius=10)


def style_label(label: ctk.CTkLabel, muted: bool = False) -> None:
    label.configure(text_color=current("TEXT_MUTED") if muted else current("TEXT_MAIN"))


def style_textbox(box: ctk.CTkTextbox) -> None:
    box.configure(fg_color=current("BG_DEEP"), text_color=current("TEXT_MAIN"),
                  border_color=current("BORDER"), border_width=1)


def style_entry(entry: ctk.CTkEntry) -> None:
    entry.configure(fg_color=current("BG_DEEP"), text_color=current("TEXT_MAIN"),
                    border_color=current("BORDER"))


def style_combo(combo: ctk.CTkComboBox) -> None:
    combo.configure(fg_color=current("BG_DEEP"), text_color=current("TEXT_MAIN"),
                    border_color=current("BORDER"),
                    button_color=current("BG_CARD_LIGHT"),
                    button_hover_color=current("ACCENT_PURPLE"),
                    dropdown_fg_color=current("BG_CARD"),
                    dropdown_text_color=current("TEXT_MAIN"),
                    dropdown_hover_color=current("ACCENT_PURPLE"))


def style_checkbox(cb: ctk.CTkCheckBox) -> None:
    cb.configure(text_color=current("TEXT_MAIN"), fg_color=current("ACCENT_INDIGO"),
                 hover_color=current("ACCENT_PURPLE"), border_color=current("TEXT_MUTED"))


def restyle(root) -> None:
    """递归给整棵控件树应用当前主题（跳过 transparent 容器）"""
    try:
        root.configure(fg_color=current("BG_DEEP"))
    except Exception:
        pass

    def walk(w) -> None:
        for child in w.winfo_children():
            cls = child.__class__.__name__
            try:
                if cls == "CTkFrame":
                    if child.cget("fg_color") != "transparent":
                        style_frame(child)
                elif cls == "CTkScrollableFrame":
                    child.configure(fg_color=current("BG_CARD"))
                elif cls == "CTkButton":
                    style_button(child, primary=False)
                elif cls == "CTkLabel":
                    style_label(child)
                elif cls == "CTkTextbox":
                    style_textbox(child)
                elif cls == "CTkEntry":
                    style_entry(child)
                elif cls == "CTkComboBox":
                    style_combo(child)
                elif cls == "CTkCheckBox":
                    style_checkbox(child)
            except Exception:
                pass
            walk(child)

    walk(root)
