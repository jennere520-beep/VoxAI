"""HUD 抬头显示 - 屏幕指定位置的大胶囊状态提示（丝滑胀缩动画）

规则：
- 与悬浮窗严格互斥：悬浮窗可见时 HUD 绝不出现；隐藏后才允许显示
- 录音类状态为粘性消息，录音期间常驻；结束/结果类消息定时自动消失
- 出现/内容变更/消失全部走 easeOutCubic 顺滑胀缩动画，动画期间保持居中对位
- 消失有保底：动画中途夭折也会强制隐藏（HUD 粘住不消失的生产事故修复）
"""
import logging
import math
import re
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Optional

import customtkinter as ctk

from ui import theme
from ui.anim import DUR_APPEAR, DUR_DISMISS, DUR_MORPH, animate_size_alpha
from utils.monitors import workarea_at
from utils.text_layout import wrap_text

_logger = logging.getLogger("voice_input")


class HUD:
    """位置可配的大胶囊 HUD"""

    DURATION_MS = 3500
    ERROR_DURATION_MS = 5000
    MARGIN = 24
    MAX_WIDTH_RATIO = 0.80
    MAX_HEIGHT_RATIO = 0.10
    # Kept as a compatibility alias for older checks and extension code.
    MAX_TOTAL_HEIGHT_RATIO = MAX_HEIGHT_RATIO
    BASE_HEIGHT_MULTIPLIER = 3.0
    DEFAULT_FONT_SIZE = 14
    DEFAULT_BASE_HEIGHT_RATIO = 0.075
    CHROME_HEIGHT_PX = 19
    MIN_WIDTH_PX = 320
    WIDTH_CHROME_PX = 64
    COMPACT_LINE_CHARS = 28
    WIDTH_GROWTH_PER_CHAR = 0.12
    DEFAULT_ACTION_FOOTPRINT = 33

    # 可选显示位置
    POSITIONS = {
        "top_center": "顶部居中",
        "bottom_center": "底部居中",
        "bottom_left": "左下角",
        "bottom_right": "右下角",
        "top_right": "右上角",
        "top_left": "左上角",
    }

    def __init__(self, master: ctk.CTk):
        self._master = master
        self._window: Optional[ctk.CTkToplevel] = None
        self._label: Optional[tk.Label] = None
        self._dot: Optional[tk.Canvas] = None
        self._pill: Optional[ctk.CTkFrame] = None
        self._timer: Optional[str] = None
        self._anim_cancel = None
        self._last_text = ""
        self._enabled = True
        self._sticky = False
        self._visible_target = False  # 保底隐藏判据：notify 置 True，dismiss 置 False
        self._position = "top_center"
        self._cur_w = 0
        self._cur_h = 0
        self._action_footprint = 0
        self._last_kind = "info"
        self._font_size = self.DEFAULT_FONT_SIZE
        self._base_height_ratio = self.DEFAULT_BASE_HEIGHT_RATIO
        self._max_width_ratio = self.MAX_WIDTH_RATIO
        self._max_height_ratio = self.MAX_HEIGHT_RATIO
        self._opacity = 0.85
        self._monitor_font_size = self.DEFAULT_FONT_SIZE
        self._mon_scale_percent = 100
        # FeedbackPresenter reads these bounds when placing confirmation
        # actions.  They must describe the same monitor as the HUD itself;
        # otherwise its primary-screen fallback clamps secondary-screen
        # buttons back onto the main display.
        self._mon_l = self._mon_t = 0
        self._mon_r = self._mon_b = 0

    # ─── 公共接口 ─────────────────────────────────

    def set_position(self, position: str) -> None:
        """设置 HUD 显示位置（见 POSITIONS）"""
        if position in self.POSITIONS:
            self._position = position

    def set_enabled(self, enabled: bool) -> None:
        """悬浮窗可见时禁用并立即撤下 HUD"""
        self._enabled = enabled
        if not enabled:
            self.dismiss()

    def set_opacity(self, opacity: float) -> None:
        """Apply the shared popup opacity to every HUD animation frame."""
        try:
            self._opacity = max(0.30, min(1.0, float(opacity)))
        except (TypeError, ValueError):
            self._opacity = 0.85
        if self._window is not None and self._visible_target:
            try:
                self._window.attributes("-alpha", self._opacity)
            except Exception:
                pass

    def set_layout_options(self, font_size=DEFAULT_FONT_SIZE,
                           base_height_ratio=DEFAULT_BASE_HEIGHT_RATIO,
                           max_width_ratio=MAX_WIDTH_RATIO,
                           max_height_ratio=MAX_HEIGHT_RATIO) -> None:
        """Apply user-tunable HUD layout limits.

        Ratios are relative to the *current HUD monitor workarea*, not the
        primary screen.  Ten percent remains a hard height ceiling; the base
        height is only a comfortable starting point and longer text grows
        towards that ceiling as required.
        """
        try:
            self._font_size = max(11, min(45, int(round(float(font_size)))))
        except (TypeError, ValueError):
            self._font_size = self.DEFAULT_FONT_SIZE
        try:
            self._base_height_ratio = max(
                0.035, min(0.095, float(base_height_ratio)))
        except (TypeError, ValueError):
            self._base_height_ratio = self.DEFAULT_BASE_HEIGHT_RATIO
        try:
            self._max_width_ratio = max(
                0.30, min(0.90, float(max_width_ratio)))
        except (TypeError, ValueError):
            self._max_width_ratio = type(self).MAX_WIDTH_RATIO
        try:
            self._max_height_ratio = max(
                0.04, min(0.10, float(max_height_ratio)))
        except (TypeError, ValueError):
            self._max_height_ratio = type(self).MAX_HEIGHT_RATIO
        # Compatibility attributes are kept in sync for the action bar and
        # extensions that still read the historical public names.
        self.MAX_WIDTH_RATIO = self._max_width_ratio
        self.MAX_HEIGHT_RATIO = self._max_height_ratio
        self.MAX_TOTAL_HEIGHT_RATIO = self._max_height_ratio
        if self._visible_target and self._last_text:
            self._show(self._last_text, self._last_kind)

    def notify(self, text: str, kind: str = "info", sticky: bool = False,
               duration_ms: Optional[int] = None,
               action_footprint_px: int = 0) -> None:
        if not self._enabled or not text:
            return
        if text == self._last_text and self._sticky and sticky:
            return
        self._last_text = text
        self._last_kind = kind
        self._sticky = sticky
        self._action_footprint = max(0, int(action_footprint_px))
        self._visible_target = True
        # 先上保险再展示：非粘性消息先挂消失定时器，避免 _show 异常导致永驻
        self._cancel_timer()
        self._ensure_window()  # 定时器依赖窗口句柄，先确保窗口存在
        if not sticky:
            duration = duration_ms or (
                self.ERROR_DURATION_MS if kind == "error" else self.DURATION_MS)
            self._timer = self._window.after(duration, self.dismiss)
        self._show(text, kind)

    def show_feedback(self, event, remaining_ms: Optional[int] = None) -> None:
        kind = {"error": "error", "busy": "busy", "recording": "busy",
                "success": "ok", "correction_done": "ok",
                "correction": "warn"}.get(event.kind, "info")
        self.notify(event.text, kind, sticky=event.sticky,
                    duration_ms=remaining_ms or event.duration_ms,
                    action_footprint_px=(
                        self.DEFAULT_ACTION_FOOTPRINT if event.actions else 0))

    def set_action_footprint(self, height_px: int) -> None:
        """Remember the action-bar height without squeezing or flashing the HUD.

        The HUD itself owns the ten-percent height limit.  Confirmation
        actions remain attached below it on the same monitor, but must not
        collapse the text card back into the former narrow strip.
        """
        height_px = max(0, int(height_px))
        self._action_footprint = height_px

    def _janitor(self) -> None:
        """每 0.5s 自检：处于"应隐藏"状态但窗口仍可见 → 强制隐藏（最终兜底，打日志）
        收尸范围是 HUD 创建过的全部窗口（防僵尸副本——定格真凶）。"""
        try:
            if (not self._visible_target
                    and time.monotonic() - getattr(self, "_last_force_hide", 0.0) > 2.0):
                strays = [w for w in getattr(self, "_all_windows", [self._window] if self._window else [])
                          if w is not None]
                visible_strays = []
                for w in strays:
                    try:
                        if w.winfo_viewable():
                            visible_strays.append(w)
                    except Exception:
                        pass
                if visible_strays:
                    _logger.warning(f"[HUD] 自检：{len(visible_strays)} 个窗口应隐藏但仍可见，强制收尸")
                    self._last_force_hide = time.monotonic()
                    for w in visible_strays:
                        self._force_hide(w)
        except Exception:
            pass
        try:
            self._master.after(500, self._janitor)
        except Exception:
            pass

    def dismiss(self) -> None:
        """顺滑缩小渐出后撤下（保底：动画夭折也会强制隐藏；决策路径写日志）"""
        _logger.info("[HUD] dismiss 执行")
        self._last_text = ""
        self._sticky = False
        self._visible_target = False
        self._cancel_timer()
        self._cancel_anim()
        if self._window is None:
            _logger.warning("[HUD] dismiss: 窗口不存在，直接返回")
            return
        if not self._window.winfo_viewable():
            _logger.info("[HUD] dismiss: winfo_viewable=False，直接返回（定格疑点）")
            return
        self._force_hide()

    def _dismiss_safety(self) -> None:
        """dismiss 保底：只有仍处于"应隐藏"状态时才强制撤下（新消息已重置该标记）"""
        if not self._visible_target:
            self._force_hide()

    def _force_hide(self, window=None) -> None:
        """Synchronize Tk withdrawn state and the Win32 layered-window state."""
        w = window or self._window
        if w is None:
            return
        try:
            w.withdraw()
            if w is self._window:
                self._cur_w = 0
        except Exception:
            pass
        try:
            import win32con
            import win32gui
            hwnd = int(w.wm_frame(), 16)
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        except Exception:
            pass

    def _show_window(self) -> None:
        """Restore both Tk and Win32 states without stealing typing focus."""
        if self._window is None:
            return
        try:
            self._window.deiconify()
        except Exception:
            pass
        try:
            import win32con
            import win32gui
            hwnd = int(self._window.wm_frame(), 16)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
        except Exception:
            pass
    # ─── 内部 ─────────────────────────────────────

    def _cancel_timer(self) -> None:
        if self._timer and self._window:
            try:
                self._window.after_cancel(self._timer)
            except Exception:
                pass
        self._timer = None

    def _cancel_anim(self) -> None:
        if self._anim_cancel:
            try:
                self._anim_cancel()
            except Exception:
                pass
            self._anim_cancel = None

    @staticmethod
    def _kind_color(kind: str) -> str:
        return {
            "info": theme.current("ACCENT_INDIGO"),
            "busy": theme.current("ACCENT_PURPLE"),
            "ok": theme.current("SUCCESS"),
            "warn": theme.current("WARNING"),
            "error": theme.current("DANGER"),
        }.get(kind, theme.current("ACCENT_INDIGO"))

    def _ensure_window(self) -> None:
        """首次显示时创建 HUD 窗口。

        防重入（定格真凶）：CTkToplevel 构造期间会泵事件，紧随的第二条
        状态消息会重入本函数再造一个窗口（僵尸副本）。先占位再建内容。
        """
        if self._window is not None or getattr(self, "_creating", False):
            return
        self._creating = True
        try:
            w = ctk.CTkToplevel(self._master)
            self._window = w          # 立即占位：重入调用见此直接返回
            # 与悬浮球/气泡同一约定：脱离 CTk 缩放跟踪，全程物理像素自管理
            try:
                ctk.ScalingTracker.remove_window(None, w)
                ctk.ScalingTracker.window_dpi_scaling_dict.pop(w, None)
            except Exception:
                pass
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            w.attributes("-alpha", 0.0)
            w.configure(fg_color="#101010")
            try:
                w.wm_attributes("-transparentcolor", "#101010")
            except Exception:
                w.configure(fg_color=theme.current("BG_CARD"))

            pill = ctk.CTkFrame(w, fg_color=theme.current("BG_CARD"), corner_radius=22,
                                border_width=1, border_color=theme.current("ACCENT_PURPLE"))
            pill.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

            row = ctk.CTkFrame(pill, fg_color="transparent")
            row.pack(fill=tk.BOTH, expand=True)
            self._dot = tk.Canvas(row, width=12, height=12, highlightthickness=0,
                                  bg=theme.current("BG_CARD"), bd=0)
            self._dot.pack(side=tk.LEFT, padx=(12, 4))

            # CTkLabel keeps a fixed internal canvas height (28 by default).
            # A multiline Tk label grows with its rendered lines, keeping the
            # requested HUD frame and the real glyph area in sync.
            self._text_font = tkfont.Font(
                row, family="Microsoft YaHei UI",
                size=-self._font_size, weight="bold")
            self._label = tk.Label(
                row, text="", font=self._text_font,
                fg=theme.current("TEXT_MAIN"), bg=theme.current("BG_CARD"),
                justify=tk.CENTER, anchor=tk.CENTER,
                highlightthickness=0, bd=0, padx=0, pady=0)
            self._label.pack(
                side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 28))

            # 律动波条带：文字下方，间距锁（与气泡同款圆点波）
            self._wave = tk.Canvas(pill, height=6, highlightthickness=0, bd=0,
                                   bg=theme.current("BG_CARD"))
            self._wave.pack(fill=tk.X, padx=10, pady=(1, 3))
            self._wave_dots = [
                self._wave.create_oval(0, 0, 0, 0, fill=theme.BAR_GRADIENT[i], outline="")
                for i in range(5)
            ]

            self._pill = pill
            # 工具窗口：不在任务栏显示图标
            theme.make_tool_window(w)
            # 僵尸窗口台账：HUD 创建过的窗口统一登记，看门人一并收尸
            if not hasattr(self, "_all_windows"):
                self._all_windows = []
            self._all_windows.append(w)
            try:
                _logger.info(f"[HUD] 创建窗口 hwnd={int(w.wm_frame(), 16)} (共{len(self._all_windows)}个)")
            except Exception:
                pass
            # 自检看门人：任何路径漏掉的"应隐藏仍可见"都被它兜住
            self._master.after(500, self._janitor)
            # 律动波动画循环
            self._animate_wave()
        finally:
            self._creating = False

    def _anchor_point_physical(self):
        """HUD 定位锚点（物理像素）：前台窗口中心（用户注意力所在屏），取不到用光标

        跟着鼠标走会导致 HUD 出现在错误屏幕（用户看着 A 屏输入，鼠标却停在 B 屏）。
        前台窗口才是用户正在交互、即将接收输入的地方。
        """
        try:
            import win32gui
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                l, t, r, b = win32gui.GetWindowRect(hwnd)
                cx, cy = (l + r) // 2, (t + b) // 2
                if -30000 < cx < 30000 and -30000 < cy < 30000:
                    return cx, cy
        except Exception:
            pass
        try:
            import win32gui
            return win32gui.GetCursorPos()
        except Exception:
            return 0, 0

    def _workarea_rect(self):
        """前台窗口所在显示器的工作区（物理坐标；与 _compute_xy 共用同一锚点逻辑）"""
        w = self._window
        mx, my = self._anchor_point_physical()
        rect = workarea_at(
            mx, my, (0, 0, w.winfo_screenwidth(), w.winfo_screenheight()))
        self._mon_l, self._mon_t, self._mon_r, self._mon_b = rect
        self._mon_scale_percent = self._monitor_scale_percent(mx, my)
        return rect

    @staticmethod
    def _monitor_scale_percent(x: int, y: int) -> int:
        """Read Windows' selected scale for the monitor under ``(x, y)``."""
        try:
            import ctypes
            import win32api
            factor = ctypes.c_int()
            monitor = win32api.MonitorFromPoint((int(x), int(y)), 2)
            if ctypes.windll.shcore.GetScaleFactorForMonitor(
                    int(monitor), ctypes.byref(factor)) == 0:
                return max(50, min(400, int(factor.value)))
        except Exception:
            pass
        return 100

    @staticmethod
    def _font_size_for_monitor(base_size: int, work_w: int, work_h: int,
                               scale_percent: int) -> int:
        """Small resolution-aware correction around the user's base size.

        Windows scaling is included when estimating effective/native screen
        resolution, but correction is deliberately capped at +/-10% so moving
        the HUD between monitors never causes a dramatic font-size jump.
        """
        scale = max(0.5, min(4.0, float(scale_percent) / 100.0))
        effective_area = max(1.0, work_w * scale * work_h * scale)
        factor = math.sqrt(effective_area / (1920.0 * 1080.0))
        factor = max(0.90, min(1.10, factor))
        return max(11, min(45, int(round(base_size * factor))))

    def _fit_line_max(self, max_w: int) -> int:
        """按标签真实渲染字体的字宽，反推单行字数上限使胶囊 ≤ max_w（超宽保险）"""
        try:
            f = getattr(self, "_text_font", None) or tkfont.Font(
                font=self._label.cget("font"))
            char_w = max(int(f.measure("两")), 1)
        except Exception:
            char_w = 28  # 兜底：14 号粗体高缩放下的经验字宽
        inner = max_w - 6 - (12 + 12 + 4 + 12)  # 窗口边距 + 圆点区 + 文字左右边距
        return max(4, inner // char_w)

    @classmethod
    def _adaptive_line_limit(cls, text_length: int, hard_limit: int) -> tuple[int, int]:
        """Return wrap limit and a monotonic visual-width target.

        A short status stays on one line.  Once it grows, the line width also
        grows gradually instead of immediately stretching to eighty percent
        of the screen.  This lets medium prompts form a compact two/three-line
        card while genuinely long content expands in both dimensions.
        """
        hard_limit = max(4, int(hard_limit))
        text_length = max(0, int(text_length))
        if text_length <= cls.COMPACT_LINE_CHARS:
            return hard_limit, min(hard_limit, max(1, text_length))
        width_chars = cls.COMPACT_LINE_CHARS + math.ceil(
            (text_length - cls.COMPACT_LINE_CHARS)
            * cls.WIDTH_GROWTH_PER_CHAR)
        width_chars = min(hard_limit, max(cls.COMPACT_LINE_CHARS, width_chars))
        return width_chars, width_chars

    def _width_for_chars(self, char_count: int) -> int:
        """Physical-pixel width for a Chinese-width character target."""
        try:
            char_w = max(1, int(self._text_font.measure("两")))
        except Exception:
            char_w = 16
        return self.WIDTH_CHROME_PX + char_w * max(1, int(char_count))

    def _base_card_height(self, work_h: int) -> int:
        """Comfortable starting height; ten percent is only the upper bound."""
        return max(40, int(round(work_h * self._base_height_ratio)))

    def _compute_xy(self, width: int, height: int):
        """按配置位置计算坐标（多显示器：取前台窗口所在显示器的工作区，严格居中）

        统一物理坐标计算，最后换算一次到 tk 逻辑坐标，杜绝坐标系混用。
        """
        m = self.MARGIN
        # 本应用的 tk 几何坐标就是物理像素（DPI 感知），全程物理坐标，不做换算
        left, top, right, bottom = self._workarea_rect()
        sw, sh = right - left, bottom - top
        pos = self._position
        if pos == "top_center":
            return left + (sw - width) // 2, top + m
        if pos == "bottom_center":
            return left + (sw - width) // 2, bottom - height - m
        if pos == "bottom_left":
            return left + m, bottom - height - m
        if pos == "bottom_right":
            return right - width - m, bottom - height - m
        if pos == "top_right":
            return right - width - m, top + m
        if pos == "top_left":
            return left + m, top + m
        return left + (sw - width) // 2, top + m

    def _place(self, w: int, h: int, alpha: float) -> None:
        """按当前帧尺寸落位（wm_geometry 避免 CTk 二次缩放；居中类位置每帧重算）"""
        try:
            x, y = self._compute_xy(w, h)
            self._window.wm_geometry(f"{w}x{h}+{x}+{y}")
            self._cur_w, self._cur_h = w, h
        except Exception as e:
            # 观测点：动画夭折的异常源（HUD 粘住排查用）
            _logger.warning(f"[HUD] 落位异常: {e}")
        try:
            self._window.attributes("-alpha", alpha * self._opacity)
        except Exception:
            pass

    def _measure(self) -> tuple:
        """渲染后读取胶囊实际尺寸"""
        self._window.update_idletasks()
        return self._pill.winfo_reqwidth() + 6, self._pill.winfo_reqheight() + 6

    def _show(self, text: str, kind: str) -> None:
        # 建造中的重入调用：推迟到建造完成后再显示本条内容
        if getattr(self, "_creating", False):
            try:
                self._master.after(50, lambda: self._show(text, kind))
            except Exception:
                pass
            return
        self._ensure_window()
        if self._pill is None or self._label is None:
            return  # 兜底：理论上到不了这里
        # Physical-pixel monitor bounds keep the ten/eighty-percent contract
        # stable across mixed-DPI screens.  Action buttons are attached below
        # the HUD but no longer consume the card's own height allowance.
        wa_left, wa_top, wa_right, wa_bottom = self._workarea_rect()
        work_w, work_h = wa_right - wa_left, wa_bottom - wa_top
        max_w = max(160, int(work_w * self._max_width_ratio))
        max_h = max(40, int(work_h * self._max_height_ratio))

        # The user setting is an exact physical-pixel size.  Resolution still
        # controls width/height ratios, but must not silently offset a one-step
        # font adjustment by an automatic +/-10% correction.
        monitor_font_size = self._font_size
        if monitor_font_size != self._monitor_font_size:
            self._monitor_font_size = monitor_font_size
            self._text_font.configure(size=-monitor_font_size)

        normalized_length = len(re.sub(r"\s+", " ", (text or "").strip()))
        hard_line_max = max(4, self._fit_line_max(max_w))
        line_max, target_width_chars = self._adaptive_line_limit(
            normalized_length, hard_line_max)
        lines = wrap_text(text, line_max=line_max)
        self._label.configure(text="\n".join(lines))
        self._dot.delete("all")
        self._dot.create_oval(1, 1, 11, 11, fill=self._kind_color(kind), outline="")

        self._cancel_anim()
        try:
            line_height = max(1, int(self._text_font.metrics("linespace")))
        except Exception:
            line_height = 20
        natural_height = (
            self.CHROME_HEIGHT_PX + len(lines) * line_height)
        if natural_height > max_h:
            max_lines = max(
                1,
                max(0, max_h - self.CHROME_HEIGHT_PX) // line_height)
            lines = wrap_text(text, line_max=line_max, max_lines=max_lines)
            self._label.configure(text="\n".join(lines))
            natural_height = (
                self.CHROME_HEIGHT_PX + len(lines) * line_height)

        # Keep short and three-line messages inside the same comfortable card:
        # lines retain their native compact spacing and the complete text block
        # is centred by the expanding row/label.  More lines grow naturally up
        # to the monitor's ten-percent height ceiling.
        try:
            rendered_width = max(
                self._text_font.measure(line) for line in lines)
        except Exception:
            rendered_width = 16 * max((len(line) for line in lines), default=1)
        width = min(max_w, max(
            self.MIN_WIDTH_PX,
            self.WIDTH_CHROME_PX + rendered_width,
            self._width_for_chars(target_width_chars)))
        height = min(
            max_h,
            max(natural_height, self._base_card_height(work_h)))
        self._place(width, height, 1.0)
        self._show_window()
    def restyle(self) -> None:
        """主题切换时重着色（不销毁窗口）"""
        if self._window is None:
            return
        try:
            self._pill.configure(fg_color=theme.current("BG_CARD"),
                                 border_color=theme.current("ACCENT_PURPLE"))
            self._dot.configure(bg=theme.current("BG_CARD"))
            self._label.configure(
                fg=theme.current("TEXT_MAIN"), bg=theme.current("BG_CARD"))
            if hasattr(self, "_wave"):
                self._wave.configure(bg=theme.current("BG_CARD"))
        except Exception:
            pass

    def set_rms_callback(self, callback) -> None:
        """设置音量源（录音时律动波随 RMS 跳动）"""
        self._rms = callback

    def _animate_wave(self) -> None:
        """律动波：5 个圆点随音量脉动（文字下方间距锁内，与气泡同款）"""
        try:
            if (self._window is not None and self._window.winfo_viewable()
                    and getattr(self, "_rms", None)):
                rms = min(self._rms() / 3000.0, 1.0)
                w = self._wave.winfo_width() or 120
                cx = w // 2
                for i, dot in enumerate(self._wave_dots):
                    factor = 1.0 - abs(i - 2) * 0.22
                    r = 1.0 + 3.0 * rms * factor       # 半径 1~4px
                    x = cx - 12 + i * 6                # 跨距约 24px
                    self._wave.coords(dot, x - r, 3 - r, x + r, 3 + r)
        except Exception:
            pass
        try:
            self._master.after(80, self._animate_wave)
        except Exception:
            pass

    def destroy(self) -> None:
        _logger.info(f"[HUD] destroy（台账 {len(getattr(self, '_all_windows', []))} 个窗口）")
        self._cancel_timer()
        self._cancel_anim()
        if self._window:
            self._window.destroy()
            self._window = None
