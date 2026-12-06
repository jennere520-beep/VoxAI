"""磨砂玻璃状态弹窗 - 胶囊形（两边半圆），贴悬浮球并与其垂直居中对齐

行为规则：
- 外观：体育场形胶囊（两端半圆），与抬头显示同款圆润风格
- 常驻消息（录音中、busy 中间状态）不自动消失，直到被新状态顶掉；终态消息定时淡出
- 宽度按状态文字长度自适应，与悬浮球保持固定间隙，绝不遮挡球体
- 始终与球垂直中心对齐（同一水平线）
- 不透明度可在设置中调节（Acrylic 失败时退化为半透明纯色）
"""
import ctypes
import logging
import time
import tkinter as tk
import tkinter.font as tkfont
from ctypes import wintypes
from typing import Callable, Optional, Tuple

import customtkinter as ctk

from ui import theme
from ui.anim import DUR_APPEAR, DUR_DISMISS, DUR_MORPH, animate_size_alpha
from ui.theme import BAR_GRADIENT
from utils.monitors import workarea_for_window, workarea_logical
from utils.text_layout import wrap_text

_logger = logging.getLogger("voice_input")


class _AccentPolicy(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int),
                ("AccentFlags", ctypes.c_int),
                ("GradientColor", wintypes.DWORD),
                ("AnimationId", ctypes.c_int)]


class _WindowCompositionAttributeData(ctypes.Structure):
    _fields_ = [("Attribute", wintypes.DWORD),
                ("Data", ctypes.POINTER(_AccentPolicy)),
                ("SizeOfData", ctypes.c_size_t)]


def enable_acrylic(hwnd: int, abgr_color: int = 0xD02B1B0E, *, enabled=True) -> bool:
    """给窗口启用 Acrylic 磨砂；返回是否成功。颜色为 AABBGGRR。"""
    try:
        policy = _AccentPolicy(4, 2, abgr_color, 0) if enabled else _AccentPolicy(0, 0, 0, 0)
        data = _WindowCompositionAttributeData(19, ctypes.pointer(policy), ctypes.sizeof(policy))
        ok = ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data))
        return bool(ok)
    except Exception:
        return False


class StatusPopup:
    """悬浮球旁边的胶囊形磨砂状态弹窗"""

    BASE_WIDTH = 200
    HEIGHT = 44
    MAX_WIDTH_RATIO = 0.80
    MARGIN = 14
    FADE_MS = 2200
    TRANSPARENT_COLOR = "#101010"

    LINE_MAX = 20         # 单行上限字数
    TEXT_MAX = 2000       # 提醒/确认正文完整保留；只防异常超长模型输出
    TOP_PAD = 14
    BARS_HEIGHT = 16
    BOTTOM_PAD = 14
    TEXT_DOT_GAP = 8      # 文字区与律动圆点区的最小间距（距离约束锁）

    def __init__(self,
                 master: ctk.CTk,
                 anchor: Callable[[], Tuple[int, int, int, int]],
                 rms: Callable[[], float],
                 anchor_window: Optional[Callable[[], object]] = None):
        """anchor: 返回悬浮球实时矩形 (x, y, w, h) 的回调，防高分屏坐标错位"""
        self._anchor = anchor
        self._rms = rms
        self._visible = False
        self._anchor_window = anchor_window
        self._fade_job: Optional[str] = None
        self._opacity = 0.85
        self._height = self.HEIGHT
        self._font_size = 14
        self._base_height_ratio = 0.075
        self._max_width_ratio = 0.80
        self._max_height_ratio = 0.10
        self._font = tkfont.Font(
            family="Microsoft YaHei", size=-self._font_size, weight="bold")
        # 行高按字体实际度量取，不写死：不同 DPI/缩放下像素行高会变，写死会裁掉首行
        self._line_height = self._font.metrics("linespace") + 4

        self._window = ctk.CTkToplevel(master)
        self._window.title("VoxAI · 桌宠气泡")
        # 脱离 CTk 缩放跟踪：气泡落位全程按物理像素计算（与悬浮球同一套约定），
        # 跨屏时 ScalingTracker 重设 geometry 会导致尺寸/锚点分裂（压宠物脸的根因）
        try:
            ctk.ScalingTracker.remove_window(None, self._window)
            ctk.ScalingTracker.window_dpi_scaling_dict.pop(self._window, None)
        except Exception:
            pass
        self._window.overrideredirect(True)
        self._window.attributes("-topmost", True)
        self._window.wm_geometry(f"{self.BASE_WIDTH}x{self.HEIGHT}+0+0")
        self._window.withdraw()

        # 先尝试 Acrylic（背景透明才能看到磨砂）
        self._window.configure(fg_color=self.TRANSPARENT_COLOR)
        self._window.update_idletasks()
        hwnd = self._window.winfo_id()
        self._acrylic = enable_acrylic(hwnd)
        try:
            self._window.wm_attributes("-transparentcolor", self.TRANSPARENT_COLOR)
        except Exception:
            self._window.configure(fg_color=theme.current("BG_CARD"))
        if not self._acrylic:
            self._window.attributes("-alpha", self._opacity)
        # 工具窗口：不在任务栏显示图标
        theme.make_tool_window(self._window)
        self._side = "left"
        self._edge_x = 0
        self._cur_w = self.BASE_WIDTH
        self._cur_h = self.HEIGHT
        self._anim_cancel = None
        self._last_lines: list = []

        # 全部内容用 Canvas 绘制（胶囊外形 + 文字 + 音量条）
        self._canvas = tk.Canvas(
            self._window, highlightthickness=0, bd=0,
            bg=self.TRANSPARENT_COLOR,
        )
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self._pill_items = []
        self._text_item = None
        # 律动圆点（5 个，随音量脉动；压在文字下层、收在胶囊内）
        self._bars = [
            self._canvas.create_oval(0, 0, 0, 0, fill=BAR_GRADIENT[i], outline="")
            for i in range(5)
        ]

        self._window.bind("<Button-3>", self._on_right_click)
        self._raw_text = ""
        self._interactive = None
        self._interactive_close = None
        self._animate()

    # ─── 公共接口 ─────────────────────────────────

    def set_opacity(self, value: float) -> None:
        """设置不透明度 0.3-1.0（非 Acrylic 时生效）"""
        self._opacity = max(0.3, min(1.0, value))
        if not self._acrylic and not self.interactive:
            try:
                self._window.attributes("-alpha", self._opacity)
            except Exception:
                pass

    def show_status(self, text: str, fade_ms: Optional[int] = None,
                    sticky: Optional[bool] = None,
                    min_width: Optional[int] = None) -> None:
        """Show plain status text. Business feedback uses ``show_feedback``."""
        if self.interactive:
            return
        # sticky 显式指定时按调用方语义：busy 类中间状态常驻，等新状态顶掉；
        # 未指定时保留旧启发式：录音进行类消息常驻，其余消息定时淡出
        if sticky is None:
            sticky = ("请说话" in text) or text.startswith("正在录音")
        self._raw_text = text
        self._feedback_min_width = max(self.BASE_WIDTH, int(min_width or self.BASE_WIDTH))
        self._show(text)
        if self._fade_job:
            try:
                self._window.after_cancel(self._fade_job)
            except Exception:
                pass
            self._fade_job = None
        if not sticky:
            self._fade_job = self._window.after(fade_ms or self.FADE_MS, self.hide)

    def show_feedback(self, event, remaining_ms: Optional[int] = None) -> None:
        action_width = self.BASE_WIDTH
        if event.actions:
            try:
                dpi_scale = ctk.ScalingTracker.get_window_dpi_scaling(self._window)
            except Exception:
                dpi_scale = 1.0
            action_width = int(round(292 * max(1.0, min(3.0, dpi_scale))))
        self.show_status(event.text, fade_ms=remaining_ms or event.duration_ms,
                         sticky=event.sticky, min_width=action_width)

    def dismiss(self) -> None:
        if not self.interactive:
            self.hide()

    def _on_right_click(self, _event) -> None:
        """右键关闭。复制只由显式按钮处理，尊重剪贴板开关。"""
        if getattr(self, "_interactive_close", None):
            self._interactive_close()
        else:
            self.hide()

    @property
    def interactive(self) -> bool:
        return getattr(self, "_interactive", None) is not None

    @property
    def content_host(self):
        return self._window

    def mount_controls(self, frame, close) -> None:
        """Use the same native pet bubble rather than creating a second window."""
        if self._fade_job:
            self._window.after_cancel(self._fade_job)
            self._fade_job = None
        self._cancel_anim()
        self._canvas.pack_forget()
        self._interactive, self._interactive_close = frame, close
        if self._acrylic:
            enable_acrylic(self._window.winfo_id(), enabled=False)
        self._window.attributes("-alpha", 1.0)
        frame.pack(fill=tk.BOTH, expand=True)

    def size_controls(self, width, height) -> None:
        if not self.interactive:
            return
        self._compute_placement(1, 1)
        width = min(width, max(1, int((self._mon_r - self._mon_l) * self._max_width_ratio)))
        height = min(height, max(1, self._mon_b - self._mon_t - 2 * self.MARGIN))
        if self._visible and (width, height) == (self._cur_w, self._cur_h):
            return
        self._height = height
        self._side, self._edge_x, py = self._compute_placement(width, height)
        self._last_anchor = self._anchor()
        self._place(width, height, py, self._side, self._edge_x, 1.0)
        if not self._visible:
            self._show_window()
            self._visible = True

    def unmount_controls(self, frame) -> None:
        if self._interactive is not frame:
            return
        self._interactive = self._interactive_close = None
        frame.destroy()
        self._canvas.pack(fill=tk.BOTH, expand=True)
        self.hide()
        if self._acrylic:
            enable_acrylic(self._window.winfo_id())
        else:
            self._window.attributes("-alpha", self._opacity)

    def hide(self) -> None:
        """立即隐藏并复用窗口，避免逐帧 geometry/Alpha 触发桌面合成卡顿。"""
        self._visible = False
        if self._fade_job:
            try:
                self._window.after_cancel(self._fade_job)
            except Exception:
                pass
            self._fade_job = None
        self._cancel_anim()
        if not self._window.winfo_viewable():
            return
        self._force_hide()

    def set_layout_options(self, font_size=14, base_height_ratio=0.075,
                           max_width_ratio=0.80,
                           max_height_ratio=0.10) -> None:
        """Apply the shared prompt layout settings to the pet-side bubble."""
        try:
            self._font_size = max(11, min(45, int(round(float(font_size)))))
        except (TypeError, ValueError):
            self._font_size = 14
        try:
            self._base_height_ratio = max(
                0.035, min(0.095, float(base_height_ratio)))
        except (TypeError, ValueError):
            self._base_height_ratio = 0.075
        try:
            self._max_width_ratio = max(
                0.30, min(0.90, float(max_width_ratio)))
        except (TypeError, ValueError):
            self._max_width_ratio = 0.80
        self.MAX_WIDTH_RATIO = self._max_width_ratio
        try:
            self._max_height_ratio = max(
                0.04, min(0.10, float(max_height_ratio)))
        except (TypeError, ValueError):
            self._max_height_ratio = 0.10
        self._font.configure(size=-self._font_size)
        self._line_height = self._font.metrics("linespace") + 4
        if self._visible and self._raw_text and not self.interactive:
            self._show(self._raw_text)

    def _hide_safety(self) -> None:
        """hide 保底：只有仍处于"应隐藏"状态时才强制撤下（新消息会重新置 _visible）"""
        if not self._visible:
            self._force_hide()

    def _force_hide(self) -> None:
        """Synchronize Tk withdrawn state and the Win32 layered-window state."""
        try:
            self._window.withdraw()
            if not self._acrylic:
                self._window.attributes("-alpha", self._opacity)
        except Exception:
            pass
        try:
            import win32con
            import win32gui
            hwnd = int(self._window.wm_frame(), 16)
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        except Exception:
            pass

    def _show_window(self) -> None:
        """Passive feedback stays nonactivating; an explicit choice can take keys."""
        try:
            self._window.deiconify()
        except Exception:
            pass
        try:
            import win32con
            import win32gui
            hwnd = int(self._window.wm_frame(), 16)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW if self.interactive else win32con.SW_SHOWNOACTIVATE)
        except Exception:
            pass
    def _cancel_anim(self) -> None:
        if self._anim_cancel:
            try:
                self._anim_cancel()
            except Exception:
                pass
            self._anim_cancel = None

    def is_visible(self) -> bool:
        return self._visible

    def restyle(self) -> None:
        """主题切换时重着色（不销毁窗口）"""
        if self._visible and not self.interactive:
            self._draw_pill()

    # ─── 内部 ─────────────────────────────────────

    def _wrap_text(self, text: str) -> list:
        """多行排版：算法见 utils.text_layout.wrap_text（与 HUD 公共）"""
        # 桌宠旁气泡承载提醒和确认正文，不能像状态摘要一样固定截成
        # 八行并补省略号。屏幕安全边界在 _show 中通过加宽和增高处理。
        return wrap_text(text, self.LINE_MAX, self.TEXT_MAX)

    def _rounded_rect(self, x0: float, y0: float, x1: float, y1: float,
                      r: float, fill: str) -> None:
        """圆角矩形（与 HUD 同款：固定小圆角，任何高度都全宽，文字永远不触边）"""
        r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
        c = self._canvas
        add = self._pill_items.append
        add(c.create_arc(x0, y0, x0 + 2 * r, y0 + 2 * r, start=90, extent=90,
                         style=tk.PIESLICE, fill=fill, outline=""))
        add(c.create_arc(x1 - 2 * r, y0, x1, y0 + 2 * r, start=0, extent=90,
                         style=tk.PIESLICE, fill=fill, outline=""))
        add(c.create_arc(x0, y1 - 2 * r, x0 + 2 * r, y1, start=180, extent=90,
                         style=tk.PIESLICE, fill=fill, outline=""))
        add(c.create_arc(x1 - 2 * r, y1 - 2 * r, x1, y1, start=270, extent=90,
                         style=tk.PIESLICE, fill=fill, outline=""))
        add(c.create_rectangle(x0 + r, y0, x1 - r, y1, fill=fill, outline=""))
        add(c.create_rectangle(x0, y0 + r, x1, y1 - r, fill=fill, outline=""))

    def _draw_pill(self, lines: Optional[list] = None, *,
                   width: Optional[int] = None,
                   height: Optional[int] = None) -> None:
        """Draw strictly inside the explicit target geometry.

        ``wm_geometry`` is asynchronous, so querying ``winfo_width`` here can
        return the previous bubble width and leave text outside its background.
        """
        lines = list(lines if lines is not None else self._last_lines)
        for item in self._pill_items:
            self._canvas.delete(item)
        self._pill_items.clear()

        w = max(1, int(width if width is not None else self._cur_w))
        h = max(1, int(height if height is not None else self._cur_h))
        fill = theme.current("BG_CARD")
        border = theme.current("BORDER")

        # 描边层（外圈）与填充层（内圈）
        self._rounded_rect(1, 1, w - 1, h - 1, 24, border)
        self._rounded_rect(2, 2, w - 2, h - 2, 23, fill)

        # 律动圆点：压在文字下、胶囊填充上（否则被不透明底色整个盖住）
        for dot in self._bars:
            self._canvas.tag_raise(dot, self._pill_items[-1])

        # 文字块：上半区垂直居中，行距按字体实测，水平居中
        text_h = len(lines) * self._line_height
        ty = self.TOP_PAD + text_h // 2
        self._pill_items.append(self._canvas.create_text(
            w // 2, ty, text="\n".join(lines), justify=tk.CENTER,
            font=self._font,
            fill=theme.current("TEXT_MAIN"),
            width=max(1, w - 32),
        ))
        # 律动圆点带顶 = 文字底 + 间距锁（距离约束锁，供 _animate 使用）
        self._dots_top = min(self.TOP_PAD + text_h + self.TEXT_DOT_GAP,
                             h - self.BOTTOM_PAD - self.BARS_HEIGHT)

    def _measure(self, lines: list) -> int:
        """按最长行定宽（左右各加两个字符宽度；宽度不设上限，仅保留最小宽）"""
        w = max((self._font.measure(line) for line in lines), default=0) \
            + 64 + self._font.measure("两") * 2
        return max(self.BASE_WIDTH, getattr(self, "_feedback_min_width", self.BASE_WIDTH), w)

    def _show(self, text: str) -> None:
        lines = self._wrap_text(text)
        width = self._measure(lines)

        x, y, bw, bh = self._anchor()
        # 高度 = 文字区 + 间距锁 + 圆点区 + 底边距（单行/多行统一，三者结构不重叠）
        natural_height = self.TOP_PAD + len(lines) * self._line_height \
            + self.TEXT_DOT_GAP + self.BARS_HEIGHT + self.BOTTOM_PAD
        self._side, self._edge_x, py = self._compute_placement(
            width, natural_height)
        work_width = max(1, self._mon_r - self._mon_l)
        work_height = max(1, self._mon_b - self._mon_t)
        max_width = max(
            self.BASE_WIDTH,
            min(work_width - self.MARGIN * 2,
                int(round(work_width * self._max_width_ratio))))
        # 先尽量用允许的最大宽度减少行数。旧实现始终每行 20 字、最多
        # 8 行，并再按 10% 高度二次截断；22 号字体时常只剩一行省略号。
        # 现在提醒正文不丢字：宽度先扩展，仍需多行时气泡按正文增高。
        try:
            char_width = max(1, int(self._font.measure("两")))
        except Exception:
            char_width = max(1, self._font_size)
        width_chrome = 64 + char_width * 2
        full_line_max = max(
            self.LINE_MAX, (max_width - width_chrome) // char_width)
        lines = wrap_text(text, full_line_max, self.TEXT_MAX)
        width = min(max_width, self._measure(lines))
        natural_height = self.TOP_PAD + len(lines) * self._line_height \
            + self.TEXT_DOT_GAP + self.BARS_HEIGHT + self.BOTTOM_PAD
        base_height = max(
            self.HEIGHT, int(round(work_height * self._base_height_ratio)))
        # 用户配置的最大高度仍是普通状态提示的首选上限；提醒正文一旦
        # 超过它，就以“内容完整”为优先向下生长，但绝不越出当前工作区。
        preferred_max_height = max(
            self.HEIGHT, int(round(work_height * self._max_height_ratio)))
        screen_safe_height = max(
            self.HEIGHT, work_height - self.MARGIN * 2)
        height = min(
            screen_safe_height,
            max(natural_height, min(base_height, preferred_max_height)))
        self._height = height
        self._side, self._edge_x, py = self._compute_placement(width, height)
        self._last_anchor = self._anchor()

        self._cancel_anim()
        # 一次性完成排版和定位；高频状态变化不再创建多个桌面合成帧。
        self._place(width, height, py, self._side, self._edge_x, 1.0, lines)
        self._show_window()
        self._last_lines = lines
        self._visible = True

    def _compute_placement(self, width: int, height: int):
        """按球当前位置计算 (side, edge_x, py)，并刷新显示器工作区边界（跟随与首次摆放共用）

        注意单位：悬浮球 anchor 是 tk 逻辑坐标（物理 ÷2），显示器接口是物理像素，
        必须用 workarea_logical 做双向换算（与 HUD 的物理路径是两套单位，勿合并）。"""
        x, y, bw, bh = self._anchor()
        gap = 8
        anchor_window = None
        if self._anchor_window:
            try:
                anchor_window = self._anchor_window()
            except Exception:
                pass
        mon_l, mon_t, mon_r, mon_b = (workarea_for_window(anchor_window) if anchor_window
            else workarea_logical(self._window, x + bw / 2, y + bh / 2))
        self._mon_l, self._mon_t, self._mon_r, self._mon_b = mon_l, mon_t, mon_r, mon_b
        _logger.info(f"[StatusPopup] 摆放计算: anchor=({x},{y},{bw},{bh}) "
                     f"mon=({mon_l},{mon_t},{mon_r},{mon_b}) w={width}")

        # 优先球左侧（锚定右边缘），其次球右侧（锚定左边缘），绝不与球重叠
        if x - width - gap >= mon_l:
            side, edge_x = "left", x - gap
        elif x + bw + gap + width <= mon_r:
            side, edge_x = "right", x + bw + gap
        else:
            side, edge_x = "left", max(mon_l + width, x - gap)

        # 与球垂直中心对齐，且不超出工作区上下沿
        py = min(max(mon_t, y + (bh - height) // 2), max(mon_t, mon_b - height))
        _logger.info(f"[StatusPopup] 摆放结果: side={side} edge_x={edge_x} py={py}")
        return side, edge_x, py

    FOLLOW_THRESHOLD = 4  # px，球移动超过此值才重新落位

    def _follow_anchor(self) -> None:
        """可见期间持续跟随球位置（含跨屏移动）：球动了就重新落位"""
        try:
            pos = self._anchor()
        except Exception:
            return
        last = getattr(self, "_last_anchor", None)
        if last is None:
            self._last_anchor = pos
            return
        x, y, _bw, _bh = pos
        if any(abs(a - b) > self.FOLLOW_THRESHOLD
               for a, b in zip(pos, last)):
            _logger.info(f"[StatusPopup] 跟随重锚定: {last} -> {pos}")
            self._last_anchor = pos
            self._reposition()

    def _reposition(self) -> None:
        """球移动后重新落位（保持当前内容，不播动画）"""
        if not self._window.winfo_viewable():
            return
        side, edge_x, py = self._compute_placement(self._cur_w, self._height)
        self._side = side
        self._edge_x = edge_x
        self._place(self._cur_w, self._height, py, side, edge_x, 1.0,
                    None if self.interactive else self._last_lines)

    def _place(self, w: int, h: int, py: int, side: str, edge_x: int,
               alpha: float, lines: list = None) -> None:
        """按锚定边摆放窗口并重绘胶囊（wm_geometry 避免 CTk 二次缩放）"""
        px = edge_x - w if side == "left" else edge_x
        # 多显示器：钳制到所在显示器工作区（副屏可为负坐标，不能再钳到 0）
        mon_l = getattr(self, "_mon_l", 0)
        mon_t = getattr(self, "_mon_t", 0)
        mon_r = getattr(self, "_mon_r", mon_l + w)
        mon_b = getattr(self, "_mon_b", mon_t + h)
        px = min(max(mon_l, px), max(mon_l, mon_r - w))
        py = min(max(mon_t, py), max(mon_t, mon_b - h))
        self._window.wm_geometry(f"{w}x{h}+{px}+{py}")
        self._cur_w, self._cur_h = w, h
        if not self._acrylic and not self.interactive:
            try:
                self._window.attributes("-alpha", alpha * self._opacity)
            except Exception:
                pass
        if lines is not None:
            self._canvas.configure(width=w, height=h)
            self._draw_pill(lines, width=w, height=h)

    def _animate(self) -> None:
        try:
            if self._visible:
                # 持续跟随球位置（含跨屏移动）
                self._follow_anchor()
                rms = min(self._rms() / 3000.0, 1.0)
                w = getattr(self, "_cur_w", self.BASE_WIDTH)
                h = getattr(self, "_cur_h", self.HEIGHT)
                cx = w // 2
                # 律动圆点带：文字底 + 间距锁，钳制在胶囊内（距离约束锁）
                band_cy = getattr(self, "_dots_top",
                                  self.TOP_PAD) + self.BARS_HEIGHT // 2
                for i, dot in enumerate(() if self.interactive else self._bars):
                    factor = 1.0 - abs(i - 2) * 0.22
                    r = 1.0 + 4.0 * rms * factor       # 半径 1~5px
                    x = cx - 16 + i * 8                # 跨距约 32px（原约 96px 的减半）
                    x = max(6 + r, min(w - 6 - r, x))
                    yy = max(6 + r, min(h - self.BOTTOM_PAD - r, band_cy))
                    self._canvas.coords(dot, x - r, yy - r, x + r, yy + r)
            # 看门人：应隐藏但仍可见（含 withdraw 偶发失效）→ 停到屏幕外强制隐藏
            if not self._visible and self._window.winfo_viewable():
                now = time.monotonic()
                if now - getattr(self, "_last_force_hide", 0.0) > 2.0:
                    _logger.warning("[StatusPopup] 自检：应隐藏但仍可见，强制隐藏")
                    self._last_force_hide = now
                    self._force_hide()
        except Exception:
            pass
        # 可见时 80ms 驱动音量条；隐藏时降频空转
        self._window.after(80 if self._visible else 300, self._animate)

    def destroy(self) -> None:
        self._window.destroy()
