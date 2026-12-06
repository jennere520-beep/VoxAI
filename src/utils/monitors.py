"""多显示器工具：按点取所在显示器的工作区（虚拟屏幕坐标系）

tkinter 的 winfo_screenwidth/height 只返回主屏尺寸，多屏时不能用于
副屏窗口的边界判断；这里用 pywin32 的 MonitorFromPoint + GetMonitorInfo
取任意点所在显示器的工作区（已排除任务栏占用）。

【重要：本应用存在两套坐标单位，不要试图"统一"】
- 悬浮球/StatusPopup：tk 逻辑坐标（高 DPI 下 = 物理 ÷ scale）→ 用 workarea_logical
- HUD：物理像素 → 用 workarea_at
两者分别经实测校准（气泡跨屏跟随 / HUD 居中 -1px），合并会顾此失彼。
"""
from typing import Tuple

MONITOR_DEFAULTTONEAREST = 2


def workarea_at(x: int, y: int,
                fallback: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    """返回 (x,y) 所在显示器的工作区 (left, top, right, bottom)；异常时返回 fallback"""
    try:
        import win32api
        hmon = win32api.MonitorFromPoint((int(x), int(y)), MONITOR_DEFAULTTONEAREST)
        info = win32api.GetMonitorInfo(hmon)
        left, top, right, bottom = info["Work"]
        return left, top, right, bottom
    except Exception:
        return fallback


def tk_dpi_scale(window) -> float:
    """tk 逻辑坐标 → 物理像素的缩放因子（系统 DPI 感知下全局一致）"""
    try:
        return float(window.winfo_fpixels("1i")) / 96.0
    except Exception:
        return 1.0


def workarea_logical(window, x: float, y: float) -> Tuple[int, int, int, int]:
    """输入 Tk 逻辑坐标，返回该点所在显示器的逻辑工作区。"""
    s = tk_dpi_scale(window) or 1.0
    fallback_phys = (
        0, 0,
        round(window.winfo_screenwidth() * s),
        round(window.winfo_screenheight() * s),
    )
    left, top, right, bottom = workarea_at(
        round(x * s), round(y * s), fallback_phys)
    return (round(left / s), round(top / s),
            round(right / s), round(bottom / s))


def workarea_for_window(window) -> Tuple[int, int, int, int]:
    """按窗口真实 Win32 矩形把工作区映射回该窗口的 Tk 坐标系。"""
    try:
        import win32api
        import win32gui
        hwnd = int(window.winfo_id())
        p_left, p_top, p_right, p_bottom = win32gui.GetWindowRect(hwnd)
        hmon = win32api.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        m_left, m_top, m_right, m_bottom = win32api.GetMonitorInfo(hmon)["Work"]
        window.update_idletasks()
        t_left, t_top = window.winfo_x(), window.winfo_y()
        t_width = max(1, window.winfo_width())
        t_height = max(1, window.winfo_height())
        sx = max(0.25, (p_right - p_left) / t_width)
        sy = max(0.25, (p_bottom - p_top) / t_height)
        return (
            round(t_left + (m_left - p_left) / sx),
            round(t_top + (m_top - p_top) / sy),
            round(t_left + (m_right - p_left) / sx),
            round(t_top + (m_bottom - p_top) / sy),
        )
    except Exception:
        x = window.winfo_x() + window.winfo_width() / 2
        y = window.winfo_y() + window.winfo_height() / 2
        return workarea_logical(window, x, y)


def all_workareas() -> list:
    """全部当前显示器的工作区列表 [(l,t,r,b), ...]；失败返回空"""
    try:
        import win32api
        out = []
        for hmon, _hdev, _rect in win32api.EnumDisplayMonitors():
            info = win32api.GetMonitorInfo(hmon)
            out.append(tuple(info["Work"]))
        return out
    except Exception:
        return []


def primary_workarea() -> Tuple[int, int, int, int] | None:
    """Return the actual Windows primary-monitor workarea when available."""
    try:
        import win32api
        fallback = None
        for hmon, _hdev, _rect in win32api.EnumDisplayMonitors():
            info = win32api.GetMonitorInfo(hmon)
            work = tuple(info["Work"])
            fallback = fallback or work
            if int(info.get("Flags", 0)) & 1:  # MONITORINFOF_PRIMARY
                return work
        return fallback
    except Exception:
        return None


def clamp_rect_visible(x: int, y: int, w: int, h: int) -> Tuple[int, int]:
    """窗口矩形钳制到当前显示器集合内。

    显示器断开/排列变化后，旧坐标可能落在所有屏外（窗口"消失"）：
    与任一工作区无交集时拉回主屏；有交集时把越界部分收进最近的工作区。"""
    areas = all_workareas()
    if not areas:
        return x, y
    best = None
    for (l, t, r, b) in areas:
        ix = max(0, min(x + w, r) - max(x, l))
        iy = max(0, min(y + h, b) - max(y, t))
        area = ix * iy
        if best is None or area > best[0]:
            best = (area, (l, t, r, b))
    if best is None or best[0] <= 0:
        l, t, r, b = primary_workarea() or areas[0]
        return l + 60, t + 60
    l, t, r, b = best[1]
    nx = min(max(l, x), max(l, r - w))
    ny = min(max(t, y), max(t, b - h))
    return nx, ny


def center_child(child, parent, width: int, height: int) -> None:
    """把新窗口自然地居中到父窗口并钳制在父窗口所在显示器工作区。"""
    try:
        parent.update_idletasks()
        left, top, right, bottom = workarea_for_window(parent)
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        pw, ph = max(1, parent.winfo_width()), max(1, parent.winfo_height())
        x = px + (pw - width) // 2
        y = py + (ph - height) // 2
        x = min(max(left, x), max(left, right - width))
        y = min(max(top, y), max(top, bottom - height))
        child.transient(parent)
        child.geometry(f"{width}x{height}+{x}+{y}")
        # 父窗可能位于已断开的屏幕：位置落在所有当前显示器之外时拉回可见区
        cx, cy = clamp_rect_visible(x, y, width, height)
        if (cx, cy) != (x, y):
            child.geometry(f"+{cx}+{cy}")
        child.after_idle(child.focus_force)
    except Exception:
        child.geometry(f"{width}x{height}")
