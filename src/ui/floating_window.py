"""悬浮窗模块 - 深空玻璃球桌宠

视觉：PIL 预渲染"玻璃球+外发光环"底图（超采样锐化边缘），蓝→紫→粉渐变沿圆周分布；
球顶动物耳朵（猫/熊/兔可切换）+ 双天线；线条表情脸带眨眼、视线跟随、呼吸浮动；
180 秒无交互进入睡眠（Zzz），鼠标靠近或按压唤醒；识别/输入事件触发短暂情绪反应。

交互约定：
- 单击：切换持续录音
- 长按（>=280ms）：按住说话，松开结束并识别
- 按下即快速移动：锚点拖拽（纯 Win32 物理坐标，跨 DPI 顺滑不横跳，松手即停）
- 右键：菜单（暂停/锁定/重置位置/隐藏）
"""
import math
import logging
import queue
import random
import threading
import time
import tkinter as tk
from typing import Callable, Dict, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFilter, ImageTk

from ui import theme
from ui.pet_v2.model import EXPRESSIONS as _V2_EXPRESSIONS
from ui.pet_v2.model import THEMES as _V2_THEMES
from ui.theme import RIM_GRADIENT, get_asset_path
from utils.i18n import t
from utils.monitors import tk_dpi_scale

_logger = logging.getLogger("voice_input")

# V2 宠物模型与表情（pet_v2 内核，源自《动态头像宠物 V2》移植）
_V2_THEME_IDS = tuple(th.id for th in _V2_THEMES)
_V2_EXPR_IDS = tuple(e.id for e in _V2_EXPRESSIONS)
# app 情绪反应 kind → V2 表情（robot 模式则用自带矢量表情库 REACTION_EXPR）
_V2_REACTION_MAP = {
    "celebrate": "tsundere",   # F4 成功：傲娇得意
    "celebrate_ask": "goofy",  # F7 指令成功：搞怪
    "thinking": "confused",    # 识别/AI 处理中：疑惑思考
    "sad": "unhappy",          # 失败：不开心
    "empty": "depressed",      # 没听清（软失败）：沮丧
    "angry": "angry",          # 连续失败：愤怒
    "sulking": "sulking",      # 任务被取消：生闷气
    "love": "tsundere",
}
# 空闲客串轮换池（睡觉不参与客串，它专属于睡眠状态）
_V2_GUEST_POOL = tuple(e for e in _V2_EXPR_IDS if e != "sleep")
_V2_NEAR_POOL = ("goofy", "smile", "tsundere")


def _hex_rgb(h: str) -> Tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _lerp(c1, c2, t: float):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def _palette_at(colors, t: float):
    """沿圆周 0-1 取渐变颜色（colors 为 4 个锚点色）"""
    t = t % 1.0
    seg = t * len(colors)
    i = int(seg) % len(colors)
    j = (i + 1) % len(colors)
    return _lerp(colors[i], colors[j], seg - int(seg))


def _prepare_colorkey(image: Image.Image, cutoff: int = 88) -> Image.Image:
    """生成色键安全帧：无半透明像素，透明区 RGB 固定为窗口色键。"""
    source = image.convert("RGBA")
    alpha = source.getchannel("A").point(lambda value: 255 if value >= cutoff else 0)
    clean = Image.new("RGBA", source.size, (1, 1, 1, 0))
    clean.paste(source, (0, 0), alpha)
    clean.putalpha(alpha)
    return clean





def _render_ball(size: int, rim_palette) -> Image.Image:
    """Render the robot ball; defined here so all drawing remains in one function."""
    supersample = 4
    render_size = size * supersample
    cx = cy = render_size // 2
    radius = int(render_size * 0.32)

    glow = Image.new("RGBA", (render_size, render_size), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    for deg in range(360):
        glow_draw.arc(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            start=deg, end=deg + 1.5,
            fill=_palette_at(rim_palette, deg / 360),
            width=int(render_size * 0.055))
    glow = glow.filter(ImageFilter.GaussianBlur(render_size * 0.035))

    body = Image.new("RGBA", (render_size, render_size), (0, 0, 0, 0))
    body_draw = ImageDraw.Draw(body)
    bounds = [cx - radius, cy - radius, cx + radius, cy + radius]
    body_draw.ellipse(bounds, fill=(20, 26, 58, 255))
    for deg in range(360):
        body_draw.arc(bounds, start=deg, end=deg + 1.5,
                      fill=_palette_at(rim_palette, deg / 360),
                      width=max(int(render_size * 0.022), 2))
    body_draw.ellipse([cx - radius + 4, cy - radius + 4,
                       cx + radius - 4, cy + radius - 4],
                      outline=(60, 70, 130, 120), width=1)
    return Image.alpha_composite(glow, body).resize((size, size), Image.LANCZOS)


class FloatingWindow:
    """悬浮球桌宠"""

    SIZE = 96
    UPDATE_INTERVAL = 16
    HOLD_MS = 280
    DRAG_SLOP = 6
    TRANSPARENT_COLOR = "#010101"
    SLEEP_AFTER = 180.0   # 秒，无交互进入睡眠
    BLINK_S = 0.14        # 眨眼时长
    EAR_WIGGLE_S = 0.5    # 耳朵单次抖动时长
    # 无极尺寸调节（滚轮）：全员统一范围 [96, 480]=1x~5x
    MIN_SIZE = 96
    MAX_SIZE = 480
    WHEEL_STEP = 6       # 每格滚轮增减像素
    RESIZE_APPLY_MS = 16
    RESIZE_QUALITY_MS = 90
    RESIZE_SAVE_MS = 250
    FIGURE_FILL = 0.95   # V2 主题整体（头+耳）占球窗高度比例（六主题视觉归一化）
    MOTION_INTERVAL_S = 0.016
    POINTER_SMOOTH_TAU_S = 0.09
    BOB_IDLE_PERIOD_S = 2.8
    BOB_SLEEP_PERIOD_S = 4.5
    TYPING_HOLD_S = 1.0
    # 鼠标互动范围（×3 扩大，2026-07）：进入/离开滞回 + 视线跟随
    NEAR_ENTER_PX = 130.0
    NEAR_EXIT_PX = 165.0
    FOLLOW_RANGE_PX = 300.0
    NEAR_EXPR_PERIOD_S = 4.5
    V2_IDLE_FPS = 12
    V2_SLEEP_FPS = 6
    # Some fullscreen and third-party topmost windows can move a Tk tool
    # window down within the topmost band.  Reassert without activation at a
    # low cadence; this does not steal focus from the user's input target.
    TOPMOST_GUARD_MS = 1200

    # 宠物模型选项（robot=自绘机器人，其余为 V2 主题）与 V2 表情选项
    PET_MODEL_OPTIONS = [("robot", "机器人(自绘)")] + [(th.id, th.label) for th in _V2_THEMES]
    V2_EXPR_OPTIONS = [(e.id, e.label) for e in _V2_EXPRESSIONS]

    def __init__(self,
                 master: ctk.CTk,
                 on_toggle: Callable[[], None],
                 on_hold_start: Callable[[], None],
                 on_hold_action: Callable[[str], None],
                 on_pause: Callable[[], None],
                 on_hide: Callable[[], None],
                 on_show_main: Optional[Callable[[], None]] = None,
                 on_open_snippets: Optional[Callable[[], None]] = None,
                 on_model_changed: Optional[Callable[[str], None]] = None,
                 on_size_changed: Optional[Callable[[int], None]] = None,
                 x: int = 100,
                 y: int = 100,
                 alpha: float = 0.98,
                 ear_style: str = "cat",
                 pet_model: str = "robot",
                 pet_size: int = 96):
        self.master = master
        self.on_toggle = on_toggle
        self.on_hold_start = on_hold_start
        self.on_hold_action = on_hold_action
        self.on_pause = on_pause
        self.on_hide = on_hide
        self.on_show_main = on_show_main
        self.on_open_snippets = on_open_snippets
        self.on_model_changed = on_model_changed
        self.on_size_changed = on_size_changed

        self._size = max(self.MIN_SIZE, min(self.MAX_SIZE, int(pet_size)))
        # 显示器断开/排列变化后，保存的位置可能在所有屏外（宠物"消失"）：拉回可见区
        from utils.monitors import clamp_rect_visible
        self._x, self._y = clamp_rect_visible(int(x), int(y), self._size, self._size)
        self._alpha = alpha
        self._locked = False
        self._active = False
        self._paused = False
        self._size_save_after: Optional[str] = None
        self._topmost_after: Optional[str] = None
        self._resize_apply_after: Optional[str] = None
        self._resize_quality_after: Optional[str] = None
        self._resize_target_size = self._size
        self._resize_active = False
        self._resize_source_pil: Optional[Image.Image] = None
        self._resize_source_robot_frames: Dict[str, Image.Image] = {}
        self._display_guard_at = 0.0

        # 手势状态
        self._destroyed = False
        self._v2_render_requests: queue.Queue = queue.Queue(maxsize=1)
        self._v2_render_results: queue.Queue = queue.Queue(maxsize=2)
        self._v2_render_thread: Optional[threading.Thread] = None
        self._v2_render_stop = threading.Event()
        self._v2_render_generation = 0
        self._v2_render_seq = 0
        self._v2_latest_requested_seq = 0
        self._v2_last_applied_seq = 0
        self._v2_render_inflight = False
        self._v2_pending_max = 0

        self._press_root: Optional[tuple] = None
        self._last_root: Optional[tuple] = None
        self._press_after: Optional[str] = None
        self._holding = False
        self._moving = False
        self._drag_moved = False  # 本次按压是否拖过（松手弹跳用）
        self._drag_blocked = False  # 锁定时吞掉拖拽手势，避免误触录音
        # 锚点拖拽：按下时记"鼠标-窗口左上角"偏移，拖动中每帧刚性跟随（治横跳）
        self._drag_anchor = (self._size // 2, self._size // 2)
        self._drag_last_ptr = None   # 拖拽坐标翻转检测基准（跨屏断层用）

        # 预渲染球体：待机渐变 / 录音粉（尺寸变化时随 _rebuild_ball_images 重建）
        self._visual_bbox = (0, 0, self._size, self._size)
        self._robot_ball_bbox = self._visual_bbox
        self._ball_frames_pil: Dict[str, Image.Image] = {}
        self._ball_images: Dict[str, ImageTk.PhotoImage] = {}
        self._rebuild_ball_images()
        self._ball_state = "idle"

        self._window = ctk.CTkToplevel(master)
        # 脱离 CTk 缩放跟踪：本窗口自建坐标系（self._size 物理像素 1:1），
        # 跨屏时 ScalingTracker 会按新屏 DPI 重设 geometry 把窗口放大/缩小，
        # 导致画布内容只剩一角、坐标系分裂（气泡压脸/拖拽偏移的根治点）
        try:
            ctk.ScalingTracker.remove_window(None, self._window)
            ctk.ScalingTracker.window_dpi_scaling_dict.pop(self._window, None)
        except Exception:
            pass
        self._window.overrideredirect(True)
        self._window.attributes("-topmost", True)
        # 一律用 wm_geometry（tk 原生，不经 CTk 缩放）：全屏物理像素 1:1
        self._window.wm_geometry(f"{self._size}x{self._size}+{self._x}+{self._y}")
        self._window.configure(fg_color=self.TRANSPARENT_COLOR)
        try:
            self._window.wm_attributes("-transparentcolor", self.TRANSPARENT_COLOR)
        except Exception:
            self._window.attributes("-alpha", self._alpha)

        self._canvas = tk.Canvas(
            self._window, width=self._size, height=self._size,
            bg=self.TRANSPARENT_COLOR, highlightthickness=0, bd=0, takefocus=0,
        )
        self._geometry_fix_job = None
        self._window.bind("<Configure>", self._on_window_configure, add="+")
        self._canvas.pack()
        # 工具窗口：不在任务栏显示图标
        self._window.update_idletasks()
        theme.make_tool_window(self._window)
        # 渲染时的 DPI 缩放：跨屏拖拽后与之对比，变了就重建画面（防四分之一显示）
        try:
            self._render_dpi = float(tk_dpi_scale(self._window))
        except Exception:
            self._render_dpi = 1.0

        cx = cy = self._size // 2
        self._ball_item = self._canvas.create_image(cx, cy, image=self._ball_images["idle"])

        # ─── 桌宠状态 ─────────────────────────────
        self._ear_style = ear_style if ear_style in ("cat", "bear", "rabbit") else "cat"
        # V2 模型渲染状态（pet_model != "robot" 时接管球体绘制）
        self._pet_model = pet_model if pet_model in ("robot",) + _V2_THEME_IDS else "robot"
        self._v2_renderer = None        # 惰性创建（首个 V2 帧才加载资产）
        self._v2_base_expr = "smile"    # 手动选定的基础表情（双击/右键轮换）
        self._v2_expr = "smile"
        self._v2_expr_prev = "smile"
        self._v2_expr_since = time.monotonic()
        self._v2_imgtk = None           # 当前 V2 帧（防 GC）
        self._v2_last_pil: Optional[Image.Image] = None
        self._v2_last_sig = None
        self._v2_last_requested_sig = None
        self._v2_guest = "smile"        # 空闲客串表情与轮换计时
        self._v2_guest_until = 0.0
        self._v2_next_guest = time.monotonic() + random.uniform(180, 300)
        self._face_items = []
        self._head_items = []
        self._expr_name = "smile"
        self._v2_near_index = 0
        self._v2_near_cycle_at = time.monotonic() + self.NEAR_EXPR_PERIOD_S
        self._cursor_near = False
        self._expr_cycle_at = time.monotonic() + 4.5
        self._expression = "far"
        # 眨眼
        self._blink_until = 0.0
        self._next_blink = time.monotonic() + random.uniform(2.5, 6.0)
        # 视线跟随（平滑插值）
        self._eye_dx = 0.0
        self._eye_dy = 0.0
        # 呼吸浮动（绘制时统一加进 y 坐标）
        self._bob = 0.0
        # 耳朵抖动
        self._v2_gaze_x = 0.0
        self._v2_gaze_y = 0.0
        self._face_follow_x = 0.0
        self._face_follow_y = 0.0
        self._cursor_distance = 999.0
        self._cursor_ndx = 0.0
        self._pointer_follow_active = False
        self._cursor_ndy = 0.0
        self._motion_last_time = time.monotonic()
        self._ear_wiggle_start: Optional[float] = None
        self._ear_wiggle_side = "left"
        self._ear_next_wiggle = time.monotonic() + 3.0
        self._motion_deadline = self._motion_last_time + self.MOTION_INTERVAL_S
        self._last_motion_delta = 0.0
        # 睡眠
        self._last_interaction = time.monotonic()
        self._sleeping = False
        # 短暂情绪反应 (kind, until)
        self._reaction: Optional[Tuple[str, float]] = None

        # 渲染去抖：量化签名未变则跳过重建图元（流畅度关键，勿删）
        self._last_face_sig = None
        self._last_head_sig = None
        self._last_bob_q: Optional[float] = None
        # 全局真实打字活动仅保存截止时间，不保存按键内容
        self._typing_until = 0.0
        self._typing_since = 0.0   # 本段连续打字的起点（分档表情用）

        if self._pet_model == "robot":
            self._draw_face()
            self._draw_head(0.0, 0.0, 0.0)
        else:
            self._init_v2_mode()

        # 事件
        self._canvas.bind("<Button-1>", self._on_press)
        self._canvas.bind("<B1-Motion>", self._on_motion)
        self._canvas.bind("<ButtonRelease-1>", self._on_release)
        self._canvas.bind("<Button-3>", self._show_menu)
        self._canvas.bind("<Double-Button-1>", self._on_double_click)
        self._canvas.bind("<MouseWheel>", self._on_wheel)

        # 右键菜单
        self._menu = tk.Menu(self._window, tearoff=0)
        self._menu.add_command(label=t("menu.main"), command=self._on_show_main)
        self._menu.add_command(label=t("menu.pause"), command=self.on_pause)
        self._menu.add_command(label=t("menu.lock"), command=self._toggle_lock)
        self._menu.add_command(label=t("menu.reset_pos"), command=self._reset_position)
        self._menu.add_command(label="快捷资料", command=self._on_open_snippets)
        # 宠物模型子菜单（robot + V2 六主题）
        self._model_menu = tk.Menu(self._menu, tearoff=0)
        for _mid, _label in self.PET_MODEL_OPTIONS:
            self._model_menu.add_command(
                label=_label, command=lambda m=_mid: self._menu_set_model(m))
        self._menu.add_cascade(label=t("menu.pet_model"), menu=self._model_menu)
        # 表情子菜单（V2 模型时可用，10 表情直选）
        self._expr_menu = tk.Menu(self._menu, tearoff=0)
        for _eid, _label in self.V2_EXPR_OPTIONS:
            self._expr_menu.add_command(
                label=_label, command=lambda e=_eid: self._menu_set_expr(e))
        self._menu.add_cascade(label=t("menu.pet_expr"), menu=self._expr_menu)
        self._menu.add_separator()
        self._menu.add_command(label=t("menu.hide"), command=self.on_hide)

        self._schedule_topmost_guard(immediate=True)
        self._animate()

    # ─── 表情库 ───────────────────────────────────
    # 眼睛类型: open 竖线 / dot 短竖 / closed 横线 / happy 弯弧 /
    #           star 星星 / heart 爱心 / slant 斜线(生气) / confused 一斜一竖
    # 嘴巴类型: smile 微笑 / big_smile 大笑 / flat 平直 / o 小圆 /
    #           open 大圆(哈欠) / frown 撇嘴 / tilt 歪嘴
    EXPRESSIONS = {
        "smile":     (("open", "open"), "smile"),
        "big_smile": (("happy", "happy"), "big_smile"),
        "wink":      (("closed", "open"), "smile"),
        "sleepy":    (("closed", "closed"), "flat"),
        "surprised": (("dot", "dot"), "o"),
        "happy":     (("happy", "happy"), "smile"),
        "pout":      (("open", "open"), "flat"),
        "playful":   (("open", "closed"), "tilt"),
        "confused":  (("confused", "open"), "tilt"),
        "shy":       (("closed", "closed"), "smile_small"),
        "cool":      (("closed", "closed"), "flat"),
        "love":      (("heart", "heart"), "big_smile"),
        "starry":    (("star", "star"), "smile"),
        "yawn":      (("closed", "closed"), "open"),
        "angry":     (("slant", "slant"), "frown"),
        # 录音聆听态：专注听着你说话
        "listening": (("happy", "happy"), "o"),
    }
    # 鼠标联动表情集：靠近兴奋组 / 远离平静组
    NEAR_SET = ["big_smile", "happy", "starry", "love", "playful", "wink", "smile"]
    FAR_SET = ["smile", "cool", "shy", "confused", "pout", "surprised", "sleepy", "yawn", "angry"]
    # 情绪反应 → 表情
    REACTION_EXPR = {"celebrate": "starry", "thinking": "confused",
                     "sad": "pout", "love": "love"}

    # ─── 头部特征配色（避开透明色 #010101 及近黑色）───
    EAR_OUTER = "#F2A65A"    # 暖橙外耳
    EAR_INNER = "#F7C98B"    # 浅色内耳
    ANTENNA_C = "#8A94C8"    # 天线杆
    ANTENNA_TIP = "#FFD166"  # 天线顶端小球

    # ─── 绘制 ─────────────────────────────────────

    def _draw_face(self) -> None:
        """按当前表情绘制线条脸（含眨眼/视线/呼吸偏移、暂停压灰、睡眠 Z 字）"""
        for it in self._face_items:
            self._canvas.delete(it)
        self._face_items.clear()

        now = time.monotonic()
        blinking = now < self._blink_until
        paused = self._paused
        # 统一偏移：视线 + 呼吸
        ox = self._eye_dx
        oy = self._eye_dy

        eyes, mouth = self.EXPRESSIONS.get(self._expr_name, self.EXPRESSIONS["smile"])
        cx = self._size // 2
        # 暂停时表情压灰
        eye_c = "#7A8199" if paused else "#6C7BFF"
        mouth_c = "#7A8199" if paused else "#FF5CE1"
        star_c = "#7A8199" if paused else "#FFD166"
        heart_c = "#7A8199" if paused else "#FF6B9D"

        # 眼睛（眨眼时 open/dot/confused 临时按 closed 绘制）
        for etype, ex in zip(eyes, (cx - 11 + ox, cx + 11 + ox)):
            ey = self._size // 2 - 10 + oy
            if blinking and etype in ("open", "dot", "confused"):
                etype = "closed"
            if etype == "open":
                self._face_items.append(self._canvas.create_line(
                    ex, ey - 8, ex, ey + 8, fill=eye_c, width=4, capstyle=tk.ROUND))
            elif etype == "dot":
                self._face_items.append(self._canvas.create_line(
                    ex, ey - 2, ex, ey + 2, fill=eye_c, width=5, capstyle=tk.ROUND))
            elif etype == "closed":
                self._face_items.append(self._canvas.create_line(
                    ex - 5, ey, ex + 5, ey, fill=eye_c, width=3, capstyle=tk.ROUND))
            elif etype == "happy":
                self._face_items.append(self._canvas.create_arc(
                    ex - 6, ey - 3, ex + 6, ey + 9, start=20, extent=140,
                    style=tk.ARC, outline=eye_c, width=3))
            elif etype == "star":
                self._face_items.append(self._canvas.create_text(
                    ex, ey, text="★", font=("Segoe UI", 11), fill=star_c))
            elif etype == "heart":
                self._face_items.append(self._canvas.create_text(
                    ex, ey, text="♥", font=("Segoe UI", 9), fill=heart_c))
            elif etype == "slant":
                self._face_items.append(self._canvas.create_line(
                    ex - 6, ey - 4, ex + 6, ey + 3, fill=eye_c, width=3, capstyle=tk.ROUND))
            elif etype == "confused":
                self._face_items.append(self._canvas.create_line(
                    ex - 6, ey - 6, ex + 6, ey - 2, fill=eye_c, width=3, capstyle=tk.ROUND))

        # 嘴巴
        my = self._size // 2 + 9 + oy
        if mouth == "smile":
            self._face_items.append(self._canvas.create_arc(
                cx - 12 + ox, my - 8, cx + 12 + ox, my + 8, start=200, extent=140,
                style=tk.ARC, outline=mouth_c, width=3))
        elif mouth == "smile_small":
            self._face_items.append(self._canvas.create_arc(
                cx - 8 + ox, my - 5, cx + 8 + ox, my + 7, start=210, extent=120,
                style=tk.ARC, outline=mouth_c, width=2))
        elif mouth == "big_smile":
            self._face_items.append(self._canvas.create_arc(
                cx - 14 + ox, my - 10, cx + 14 + ox, my + 10, start=190, extent=160,
                style=tk.ARC, outline=mouth_c, width=3))
        elif mouth == "flat":
            self._face_items.append(self._canvas.create_line(
                cx - 8 + ox, my, cx + 8 + ox, my, fill=mouth_c, width=3, capstyle=tk.ROUND))
        elif mouth == "o":
            self._face_items.append(self._canvas.create_oval(
                cx - 4 + ox, my - 4, cx + 4 + ox, my + 4, outline=mouth_c, width=2))
        elif mouth == "open":
            self._face_items.append(self._canvas.create_oval(
                cx - 6 + ox, my - 7, cx + 6 + ox, my + 7, outline=mouth_c, width=3))
        elif mouth == "frown":
            self._face_items.append(self._canvas.create_arc(
                cx - 10 + ox, my - 6, cx + 10 + ox, my + 10, start=20, extent=140,
                style=tk.ARC, outline=mouth_c, width=3))
        elif mouth == "tilt":
            self._face_items.append(self._canvas.create_line(
                cx - 9 + ox, my + 3, cx + 9 + ox, my - 3, fill=mouth_c, width=3, capstyle=tk.ROUND))

        # 害羞加腮红
        if self._expr_name == "shy" and not paused:
            for bx in (cx - 19 + ox, cx + 15 + ox):
                self._face_items.append(self._canvas.create_line(
                    bx, self._size // 2 + 1 + oy, bx + 4, self._size // 2 + 4 + oy,
                    fill="#FF8FA3", width=2, capstyle=tk.ROUND))

        # 睡眠 Z 字：一大一小循环上升
        if self._sleeping:
            phase = (now % 1.8) / 1.8
            for offset in (0.0, 0.5):
                p = (phase + offset) % 1.0
                zx = cx + 20 + p * 10
                zy = 26 - p * 16
                size = int(9 + p * 5)
                shade = "#A8B0D8" if p < 0.7 else "#6C7290"
                self._face_items.append(self._canvas.create_text(
                    zx, zy, text="Z", font=("Segoe UI", size, "bold"), fill=shade))

        # The motion clock moves the complete face as a group. Newly drawn
        # items start at their model coordinates, then inherit the current bob.
        if self._bob:
            for item in self._face_items:
                self._canvas.move(item, 0, self._bob)

    def _draw_head(self, tip_l: float, tip_r: float, squeeze: float) -> None:
        """绘制动物耳朵（猫/熊/兔）与天线；抖动偏移由 _animate 统一计算传入"""
        for it in self._head_items:
            self._canvas.delete(it)
        self._head_items.clear()

        cx = self._size // 2
        bob = 0.0

        if self._ear_style == "bear":
            # 团子耳：外圆 + 内圆；抖动时对应耳整体轻挤压
            for sign in (-1, 1):
                sq = squeeze if ((sign < 0) == (self._ear_wiggle_side == "left")) else 0.0
                ex, ey = cx + sign * 24, 17 + bob
                r = 11 * (1 - sq)
                self._head_items.append(self._canvas.create_oval(
                    ex - r, ey - r, ex + r, ey + r, fill=self.EAR_OUTER, outline=""))
                r2 = 6 * (1 - sq)
                self._head_items.append(self._canvas.create_oval(
                    ex - r2, ey - r2, ex + r2, ey + r2, fill=self.EAR_INNER, outline=""))
        elif self._ear_style == "rabbit":
            # 长耳：竖立椭圆外耳 + 小椭圆内耳；抖动时耳尖偏移
            for sign, tip_dx in ((-1, tip_l), (1, tip_r)):
                ex = cx + sign * 13 + tip_dx
                self._head_items.append(self._canvas.create_oval(
                    ex - 7, 2 + bob, ex + 7, 28 + bob, fill=self.EAR_OUTER, outline=""))
                self._head_items.append(self._canvas.create_oval(
                    ex - 3.5, 8 + bob, ex + 3.5, 25 + bob, fill=self.EAR_INNER, outline=""))
        else:  # cat：三角耳 + 内耳；抖动时耳尖偏移
            for sign, tip_dx in ((-1, tip_l), (1, tip_r)):
                tip = (cx + sign * 16 + tip_dx, 3 + bob)
                base_out = (cx + sign * 26, 26 + bob)   # 靠外侧耳根（贴球缘）
                base_in = (cx + sign * 6, 19 + bob)     # 靠内侧耳根（进球面）
                self._head_items.append(self._canvas.create_polygon(
                    tip + base_out + base_in, fill=self.EAR_OUTER, outline=""))
                inner_tip = (cx + sign * 16 + tip_dx * 0.6, 9 + bob)
                inner_out = (cx + sign * 21, 24 + bob)
                inner_in = (cx + sign * 9, 19 + bob)
                self._head_items.append(self._canvas.create_polygon(
                    inner_tip + inner_out + inner_in, fill=self.EAR_INNER, outline=""))

        # 双天线：细杆 + 顶端小球
        for sign in (-1, 1):
            x0, y0 = cx + sign * 4, 18 + bob
            x1, y1 = cx + sign * 7, 6 + bob
            self._head_items.append(self._canvas.create_line(
                x0, y0, x1, y1, fill=self.ANTENNA_C, width=2, capstyle=tk.ROUND))
            self._head_items.append(self._canvas.create_oval(
                x1 - 2, y1 - 2, x1 + 2, y1 + 2, fill=self.ANTENNA_TIP, outline=""))

        if self._bob:
            for item in self._head_items:
                self._canvas.move(item, 0, self._bob)

    def _cursor_vector(self) -> Tuple[float, float, float]:
        """鼠标到球心的 (距离, 单位方向dx, 单位dy)（屏幕坐标）"""
        try:
            px, py = self._window.winfo_pointerxy()
            cx = self._window.winfo_rootx() + self._size // 2
            cy = self._window.winfo_rooty() + self._size // 2
            dx, dy = px - cx, py - cy
            dist = math.hypot(dx, dy)
            if dist < 1e-3:
                return 0.0, 0.0, 0.0
            return dist, dx / dist, dy / dist
        except Exception:
            return 999.0, 0.0, 0.0


    @staticmethod
    def _smooth_towards(current: float, target: float, dt: float,
                        tau: float) -> float:
        """Time-based smoothing which is stable across timer jitter."""
        if tau <= 0.0:
            return target
        alpha = 1.0 - math.exp(-max(0.0, dt) / tau)
        return current + (target - current) * alpha

    def _update_pointer_state(self, now: float, dt: float) -> None:
        distance, ndx, ndy = self._cursor_vector()
        self._cursor_distance = distance
        self._cursor_ndx = ndx
        self._cursor_ndy = ndy

        was_near = self._cursor_near
        if self._cursor_near:
            self._cursor_near = distance < self.NEAR_EXIT_PX
        else:
            self._cursor_near = distance < self.NEAR_ENTER_PX
        if self._cursor_near and not was_near:
            self._v2_near_index = 0
            self._v2_near_cycle_at = now + self.NEAR_EXPR_PERIOD_S
            if self._sleeping:
                self._wake()
        elif self._cursor_near and now >= self._v2_near_cycle_at:
            elapsed = now - self._v2_near_cycle_at
            steps = 1 + int(elapsed // self.NEAR_EXPR_PERIOD_S)
            self._v2_near_index = (self._v2_near_index + steps) % len(_V2_NEAR_POOL)
            self._v2_near_cycle_at += steps * self.NEAR_EXPR_PERIOD_S

        can_follow = (distance < self.FOLLOW_RANGE_PX
                      and not self._active and not self._sleeping)
        if can_follow:
            pupil_amp = min(12.0, max(4.0, self._size * 0.025))
            face_amp = min(4.8, max(1.5, self._size * 0.010))
            gaze_target_x, gaze_target_y = ndx * pupil_amp, ndy * pupil_amp
            face_target_x, face_target_y = ndx * face_amp, ndy * face_amp
            robot_amp = min(6.0, max(3.0, self._size * 0.0125))
            eye_target_x, eye_target_y = ndx * robot_amp, ndy * robot_amp
        else:
            gaze_target_x = gaze_target_y = 0.0
            face_target_x = face_target_y = 0.0
            eye_target_x = eye_target_y = 0.0

        self._pointer_follow_active = max(
            abs(gaze_target_x - self._v2_gaze_x),
            abs(gaze_target_y - self._v2_gaze_y),
            abs(face_target_x - self._face_follow_x),
            abs(face_target_y - self._face_follow_y)) > 0.15
        tau = self.POINTER_SMOOTH_TAU_S
        self._v2_gaze_x = self._smooth_towards(
            self._v2_gaze_x, gaze_target_x, dt, tau)
        self._v2_gaze_y = self._smooth_towards(
            self._v2_gaze_y, gaze_target_y, dt, tau)
        self._face_follow_x = self._smooth_towards(
            self._face_follow_x, face_target_x, dt, tau)
        self._face_follow_y = self._smooth_towards(
            self._face_follow_y, face_target_y, dt, tau)
        self._eye_dx = self._smooth_towards(self._eye_dx, eye_target_x, dt, tau)
        self._eye_dy = self._smooth_towards(self._eye_dy, eye_target_y, dt, tau)

    def _motion_amplitude(self) -> float:
        target = min(6.0, max(2.5, self._size * 0.012))
        if self._pet_model != "robot":
            y0, y1 = float(self._visual_bbox[1]), float(self._visual_bbox[3])
        else:
            boxes = [self._robot_ball_bbox]
            for item in self._face_items + self._head_items:
                try:
                    box = self._canvas.bbox(item)
                    if box:
                        boxes.append(box)
                except Exception:
                    pass
            y0 = min(float(box[1]) for box in boxes) - self._bob
            y1 = max(float(box[3]) for box in boxes) - self._bob
        safe_margin = max(0.0, min(y0, self._size - y1) - 0.5)
        return min(target, safe_margin)

    def _apply_motion_frame(self, now: float) -> None:
        period = self.BOB_SLEEP_PERIOD_S if self._sleeping else self.BOB_IDLE_PERIOD_S
        amplitude = self._motion_amplitude()
        target = amplitude * math.sin(now * math.tau / period)
        try:
            dpi_scale = max(0.25, float(tk_dpi_scale(self._window)))
        except Exception:
            dpi_scale = 1.0
        target = round(target * dpi_scale) / dpi_scale
        delta = target - self._bob
        if abs(delta) < 1e-7:
            return
        self._bob = target
        self._last_motion_delta = delta
        self._canvas.coords(
            self._ball_item, self._size / 2.0, self._size / 2.0 + target)
        for item in self._face_items + self._head_items:
            self._canvas.move(item, 0, delta)
    def _set_ball_state(self, state: str) -> None:
        # V2 模式下球体图像由渲染循环接管，不切换自绘球底
        if self._pet_model != "robot":
            return
        if state != self._ball_state and state in self._ball_images:
            self._ball_state = state
            self._canvas.itemconfig(self._ball_item, image=self._ball_images[state])

    def _wake(self) -> None:
        """睡眠唤醒：来个眨眼过渡"""
        self._sleeping = False
        self._last_interaction = time.monotonic()
        self._expr_name = "wink"
        self._expr_cycle_at = time.monotonic() + 4.5

    # ─── 手势处理 ─────────────────────────────────

    def _on_press(self, event: tk.Event) -> None:
        if self._sleeping:
            self._wake()
        self._last_interaction = time.monotonic()
        self._drag_moved = False
        self._drag_blocked = False
        self._press_root = (event.x_root, event.y_root)
        self._last_root = (event.x_root, event.y_root)
        self._drag_monitor = self._current_monitor()   # 跨屏判定基准
        self._drag_last_ptr = None                     # 拖拽坐标翻转检测基准
        try:
            # 锚点与起始坐标同步到 tk 逻辑空间（增量拖拽的基准，防 win32 物理值混入）
            px, py = self._window.winfo_pointerxy()
            self._drag_anchor = (px - self._window.winfo_x(),
                                 py - self._window.winfo_y())
            self._x, self._y = self._window.winfo_x(), self._window.winfo_y()
        except Exception:
            pass
        self._moving = False
        self._press_after = self._window.after(self.HOLD_MS, self._begin_hold)

    def _begin_hold(self) -> None:
        self._press_after = None
        if self._moving:
            return
        self._holding = True
        self.on_hold_start()

    def _on_motion(self, event: tk.Event) -> None:
        if self._press_root is None:
            return
        self._last_interaction = time.monotonic()
        dx = event.x_root - self._press_root[0]
        dy = event.y_root - self._press_root[1]

        if self._holding:
            return  # 按住说话中：无需跟踪（方向手势已移除）
        if not self._moving and (abs(dx) > self.DRAG_SLOP or abs(dy) > self.DRAG_SLOP):
            if self._locked:
                # 锁定的是位置而不是交互。拖拽手势本身要被完整吞掉，
                # 否则松手会落入普通点击分支并意外开始录音。
                self._drag_blocked = True
                self._drag_moved = True
                self._cancel_press_timer()
                return
            self._moving = True
            self._drag_moved = True
            self._cancel_press_timer()
        if self._moving and not self._locked:
            # 锚点拖拽：无需在 motion 里做事，跟随由动画循环每帧执行——
            # 拖快时鼠标跑出球体边缘 motion 事件会断供，靠事件置脏必冻结横跳
            pass

        self._last_root = (event.x_root, event.y_root)

    def _on_release(self, event: tk.Event) -> None:
        self._cancel_press_timer()
        self._last_interaction = time.monotonic()
        if self._holding:
            self._holding = False
            self.on_hold_action("normal")
        elif self._moving and not self._locked:
            self._moving = False
            # 松手贴回：把抓取点对准指针正下方，消除拖拽累计误差（跨屏残留偏移）
            try:
                px, py = self._window.winfo_pointerxy()
                nx = int(px - self._drag_anchor[0])
                ny = int(py - self._drag_anchor[1])
                if (nx, ny) != (self._x, self._y):
                    self._x, self._y = nx, ny
                    self._window.wm_geometry(
                        f"{self._size}x{self._size}+{nx}+{ny}")
            except Exception:
                pass
            self._refresh_after_drag_dpi()
        elif self._drag_blocked or self._moving:
            self._moving = False
        else:
            self.on_toggle()
        self._press_root = None
        self._drag_moved = False
        self._drag_blocked = False
        self._drag_last_ptr = None

    def _cancel_press_timer(self) -> None:
        if self._press_after:
            try:
                self._window.after_cancel(self._press_after)
            except Exception:
                pass
            self._press_after = None

    def _current_monitor(self):
        """宠物当前所在显示器的句柄（跨屏判定用，与坐标/缩放无关）"""
        try:
            import win32api
            hwnd = int(self._window.wm_frame(), 16)
            return win32api.MonitorFromWindow(hwnd, 1)
        except Exception:
            return None

    def _refresh_after_drag_dpi(self) -> None:
        """跨屏拖拽后：显示器变了就按滚轮路径重建画面（防残角/割裂闪动）"""
        mon = self._current_monitor()
        if mon is None or mon == getattr(self, "_drag_monitor", mon):
            return
        self._drag_monitor = mon
        # 等效滚轮收尾：内容按 self._size 重出 + 画布/几何重设 + V2 重渲
        if self._pet_model == "robot":
            self._rebuild_ball_images()
        else:
            self._cancel_v2_render_requests()
        self._canvas.configure(width=self._size, height=self._size)
        self._canvas.coords(self._ball_item, self._size / 2.0, self._size / 2.0 + self._bob)
        try:
            self._window.wm_geometry(
                f"{self._size}x{self._size}+{self._window.winfo_x()}+{self._window.winfo_y()}")
        except Exception:
            pass
        self._v2_last_sig = None
        self._v2_last_requested_sig = None
        self._last_face_sig = None
        self._last_head_sig = None

    # ─── 菜单 ─────────────────────────────────────

    def _show_menu(self, event: tk.Event) -> None:
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _on_show_main(self) -> None:
        """右键菜单：进入软件主界面"""
        if self.on_show_main:
            self.on_show_main()

    def _on_open_snippets(self) -> None:
        if self.on_open_snippets:
            self.on_open_snippets()

    def _toggle_lock(self) -> None:
        self._locked = not self._locked
        if self._locked:
            self._moving = False
            self._drag_blocked = True
        label = t("menu.unlock") if self._locked else t("menu.lock")
        # 菜单第 3 项（索引 2）是"锁定位置"
        self._menu.entryconfig(2, label=label)

    def _reset_position(self) -> None:
        self._x, self._y = 100, 100
        self._window.wm_geometry(f"{self._size}x{self._size}+{self._x}+{self._y}")

    # ─── 状态控制 ─────────────────────────────────

    def _on_window_configure(self, event: tk.Event) -> None:
        """跨不同 DPI 显示器时锁定用户设定的逻辑尺寸，避免系统自动放大/缩小。"""
        if event.widget is not self._window:
            return
        if self._moving or self._resize_active:
            return  # 拖拽/滚轮调尺寸期间禁用尺寸纠偏，避免互相抢位置（横跳/闪动根因）
        if event.width == self._size and event.height == self._size:
            return
        if self._geometry_fix_job:
            return

        def fix():
            self._geometry_fix_job = None
            self._x, self._y = self._window.winfo_x(), self._window.winfo_y()
            self._window.wm_geometry(
                f"{self._size}x{self._size}+{self._x}+{self._y}")

        self._geometry_fix_job = self._window.after_idle(fix)

    def set_active(self, active: bool) -> None:
        """录音状态：粉色球体 + 聆听表情；结束回待机"""
        self._active = active
        self._last_interaction = time.monotonic()
        self._sleeping = False
        if not active:
            self._paused = False
            self._holding = False
        self._set_ball_state("recording" if active else "idle")

    def set_paused(self, paused: bool) -> None:
        """暂停：表情压灰（在 _draw_face 中体现）"""
        self._paused = paused

    def set_ear_style(self, style: str) -> None:
        """切换耳朵样式：cat / bear / rabbit（robot 模型专用）"""
        if style in ("cat", "bear", "rabbit"):
            self._ear_style = style

    # ─── V2 模型渲染 ──────────────────────────────

    def _init_v2_mode(self) -> None:
        """进入 V2 模型渲染：清掉自绘矢量脸/耳朵，球体改逐帧 PIL 渲染"""
        if self._v2_renderer is None:
            from ui.pet_v2.renderer import PetRenderer
            self._v2_renderer = PetRenderer(get_asset_path("pet_themes"))
        self._ensure_v2_render_worker()
        for item in self._face_items + self._head_items:
            try:
                self._canvas.delete(item)
            except Exception:
                pass
        self._face_items.clear()
        self._head_items.clear()
        self._v2_last_sig = None
        self._v2_last_requested_sig = None
        self._v2_last_pil = None

    def set_pet_model(self, model: str) -> None:
        """切换宠物模型：robot（自绘）或 V2 主题 id（极光猫等 6 个）"""
        if model not in ("robot",) + _V2_THEME_IDS or model == self._pet_model:
            return
        self._cancel_resize_jobs()
        self._cancel_v2_render_requests()
        self._pet_model = model
        self._last_interaction = time.monotonic()
        if model != "robot":
            self._init_v2_mode()
        else:
            # 回到自绘机器人：恢复球底与矢量脸/耳朵
            self._rebuild_ball_images()
            self._v2_last_sig = None
            self._v2_last_requested_sig = None
            self._last_face_sig = None
            self._last_head_sig = None
            self._canvas.itemconfig(self._ball_item,
                                    image=self._ball_images[self._ball_state])
            self._draw_face()
            self._draw_head(0.0, 0.0, 0.0)

    def _menu_set_model(self, model: str) -> None:
        """右键菜单选模型：本地切换 + 通知 app 持久化"""
        self.set_pet_model(model)
        if self.on_model_changed:
            try:
                self.on_model_changed(model)
            except Exception:
                pass

    def set_pet_size(self, size: int) -> None:
        """Apply a Settings-dialog size change through the existing resize pipeline."""
        new_size = max(self.MIN_SIZE, min(self.MAX_SIZE, int(size)))
        if new_size == self._size:
            return
        self._cancel_resize_jobs()
        self._resize_active = True
        if self._pet_model == "robot":
            self._resize_source_robot_frames = {
                name: frame.copy() for name, frame in self._ball_frames_pil.items()
            }
        else:
            self._cancel_v2_render_requests()
            if self._v2_last_pil is None:
                now = time.monotonic()
                self._render_v2_frame(
                    self._v2_expression_for(now), 0.0, 0.0, now)
            self._resize_source_pil = (
                self._v2_last_pil.copy() if self._v2_last_pil else None)
        self._resize_target_size = new_size
        self._apply_pending_resize()
        self._finish_resize()

    # ─── 尺寸无极调节（滚轮）──────────────────────

    def _rebuild_ball_images(self) -> None:
        """按当前尺寸重建 robot 球底两态，并保留 PIL 帧供滚轮快速预览。"""
        base = [_hex_rgb(c) for c in RIM_GRADIENT]
        pink = _hex_rgb("#FF5470")
        palettes = {
            "idle": base,
            "recording": [_lerp(pink, _hex_rgb("#FF5CE1"), t / 3) for t in range(4)],
        }
        frames: Dict[str, Image.Image] = {}
        images: Dict[str, ImageTk.PhotoImage] = {}
        for name, palette in palettes.items():
            frame = _prepare_colorkey(_render_ball(self._size, palette))
            frames[name] = frame
            images[name] = ImageTk.PhotoImage(frame)
        self._ball_frames_pil = frames
        self._ball_images = images
        idle = frames["idle"]
        self._robot_ball_bbox = idle.getchannel("A").getbbox() or (0, 0, self._size, self._size)

    def _cancel_after(self, attribute: str) -> None:
        job = getattr(self, attribute, None)
        if job:
            try:
                self._window.after_cancel(job)
            except Exception:
                pass
            setattr(self, attribute, None)

    def _cancel_resize_jobs(self) -> None:
        self._cancel_after("_resize_apply_after")
        self._cancel_after("_resize_quality_after")
        self._resize_active = False
        self._cancel_after("_size_save_after")
        self._resize_target_size = self._size
        self._resize_source_pil = None
        self._resize_source_robot_frames = {}

    def _on_wheel(self, event: tk.Event) -> str:
        """累计滚轮目标；16ms 合帧预览，滚停后只渲染一次最终高清帧。"""
        if not event.delta:
            return "break"
        step = self.WHEEL_STEP if event.delta > 0 else -self.WHEEL_STEP
        base_size = self._resize_target_size if self._resize_active else self._size
        new_size = max(self.MIN_SIZE, min(self.MAX_SIZE, base_size + step))
        if new_size == base_size:
            return "break"
        self._last_interaction = time.monotonic()
        if not self._resize_active:
            self._resize_active = True
            if self._pet_model != "robot":
                self._cancel_v2_render_requests()
            if self._pet_model == "robot":
                self._resize_source_robot_frames = {
                    name: frame.copy() for name, frame in self._ball_frames_pil.items()
                }
            else:
                if self._v2_last_pil is None:
                    now = time.monotonic()
                    self._render_v2_frame(self._v2_expression_for(now), 0.0, 0.0, now)
                self._resize_source_pil = self._v2_last_pil.copy() if self._v2_last_pil else None
        self._resize_target_size = new_size
        self._cancel_after("_resize_apply_after")
        self._resize_apply_after = self._window.after(self.RESIZE_APPLY_MS, self._apply_pending_resize)
        self._cancel_after("_resize_quality_after")
        self._resize_quality_after = self._window.after(self.RESIZE_QUALITY_MS, self._finish_resize)
        self._cancel_after("_size_save_after")
        self._size_save_after = self._window.after(self.RESIZE_SAVE_MS, self._persist_size)
        return "break"

    @staticmethod
    def _resize_preview(source: Image.Image, size: int) -> Image.Image:
        return _prepare_colorkey(source.resize((size, size), Image.Resampling.LANCZOS))

    def _apply_pending_resize(self) -> None:
        self._resize_apply_after = None
        new_size = self._resize_target_size
        if new_size == self._size:
            return

        if self._pet_model == "robot" and self._resize_source_robot_frames:
            preview_frames = {
                name: self._resize_preview(frame, new_size)
                for name, frame in self._resize_source_robot_frames.items()
            }
            self._ball_images = {
                name: ImageTk.PhotoImage(frame) for name, frame in preview_frames.items()
            }
            self._canvas.itemconfig(self._ball_item, image=self._ball_images[self._ball_state])
            current = preview_frames[self._ball_state]
            self._robot_ball_bbox = current.getchannel("A").getbbox() or (0, 0, new_size, new_size)
        elif self._pet_model != "robot" and self._resize_source_pil is not None:
            preview = self._resize_preview(self._resize_source_pil, new_size)
            self._v2_imgtk = ImageTk.PhotoImage(preview)
            self._v2_last_pil = preview
            self._canvas.itemconfig(self._ball_item, image=self._v2_imgtk)
            self._visual_bbox = preview.getchannel("A").getbbox() or (0, 0, new_size, new_size)

        old_size = self._size
        self._size = new_size
        self._x += (old_size - new_size) // 2
        self._y += (old_size - new_size) // 2
        self._canvas.configure(width=new_size, height=new_size)
        self._canvas.coords(
            self._ball_item, new_size / 2.0, new_size / 2.0 + self._bob)
        self._window.wm_geometry(f"{new_size}x{new_size}+{self._x}+{self._y}")
        self._last_face_sig = None
        self._last_head_sig = None
        self._last_bob_q = None
        if self._pet_model == "robot":
            self._draw_face()
            self._draw_head(0.0, 0.0, 0.0)

    def _finish_resize(self) -> None:
        self._resize_quality_after = None
        if self._resize_apply_after:
            self._cancel_after("_resize_apply_after")
            self._apply_pending_resize()
        if not self._resize_active:
            return
        try:
            if self._pet_model == "robot":
                self._rebuild_ball_images()
                self._canvas.itemconfig(self._ball_item, image=self._ball_images[self._ball_state])
                self._draw_face()
                self._draw_head(0.0, 0.0, 0.0)
            else:
                now = time.monotonic()
                expr = self._v2_expression_for(now)
                if expr != self._v2_expr:
                    self._v2_expr_prev, self._v2_expr = self._v2_expr, expr
                    self._v2_expr_since = now
                gx, gy = self._v2_gaze()
                fx, fy = self._face_follow_x, self._face_follow_y
                sig = self._v2_frame_signature(expr, gx, gy, now, fx, fy)
                self._resize_active = False
                self._request_v2_frame(expr, gx, gy, fx, fy, now, sig)
        finally:
            self._resize_active = False
            self._resize_target_size = self._size
            self._resize_source_pil = None
            self._resize_source_robot_frames = {}

    def _persist_size(self) -> None:
        """滚停落盘：只通知 app 保存最终 pet_size。"""
        self._size_save_after = None
        if self.on_size_changed:
            try:
                self.on_size_changed(self._size)
            except Exception:
                pass

    def _menu_set_expr(self, expr: str) -> None:
        """右键菜单直选 V2 表情（作为基础表情）"""
        if expr in _V2_EXPR_IDS:
            self._v2_base_expr = expr
            self._last_interaction = time.monotonic()

    def _on_double_click(self, _event) -> None:
        """双击轮换 V2 表情（robot 模式忽略）"""
        if self._pet_model == "robot":
            return
        ids = _V2_EXPR_IDS
        idx = (ids.index(self._v2_base_expr) + 1) % len(ids) \
            if self._v2_base_expr in ids else 0
        self._v2_base_expr = ids[idx]
        self._last_interaction = time.monotonic()

    def _v2_expression_for(self, now: float) -> str:
        """Resolve expression using the shared interaction priority contract."""
        if self._active:
            return "surprised"
        if self._reaction and now < self._reaction[1]:
            return _V2_REACTION_MAP.get(self._reaction[0], self._v2_base_expr)
        if self._moving:
            return "surprised"
        if now < self._typing_until:
            return self._typing_expr(robot=False)
        if self._sleeping:
            return "sleep"
        if self._cursor_near:
            return _V2_NEAR_POOL[self._v2_near_index % len(_V2_NEAR_POOL)]
        if now < self._v2_guest_until:
            return self._v2_guest
        return self._v2_base_expr

    def _v2_gaze(self) -> tuple[float, float]:
        return self._v2_gaze_x, self._v2_gaze_y

    def _v2_frame_signature(self, expr: str, gx: float, gy: float,
                            now: float, fx: float = 0.0,
                            fy: float = 0.0) -> tuple:
        if self._sleeping:
            fps_q = self.V2_SLEEP_FPS
        elif getattr(self, "_pointer_follow_active", False):
            fps_q = 24 if self._size <= 360 else 18
        else:
            fps_q = self.V2_IDLE_FPS
        transition = (
            round((now - self._v2_expr_since) * 20)
            if now - self._v2_expr_since < 0.5 else -1
        )
        return (self._pet_model, self._size, expr,
                round(gx * 2.0) / 2.0, round(gy * 2.0) / 2.0,
                round(fx * 2.0) / 2.0, round(fy * 2.0) / 2.0,
                transition, int(now * fps_q))

    def _render_v2_frame(self, expr: str, gx: float, gy: float, now: float,
                         fx: float = 0.0, fy: float = 0.0) -> bool:
        """渲染一帧 V2 并贴到球体图元；成功时缓存 PIL 帧供平滑缩放。"""
        try:
            img = self._v2_render_normalized(
                self._pet_model, expr, gx, gy, now, fx, fy)
            self._v2_last_pil = img
            self._v2_imgtk = ImageTk.PhotoImage(img)
            self._canvas.itemconfig(self._ball_item, image=self._v2_imgtk)
            return True
        except Exception:
            return False

    def _v2_render_normalized(self, theme_id: str, expr: str,
                              gx: float, gy: float, now: float,
                              fx: float = 0.0, fy: float = 0.0,
                              size: Optional[int] = None,
                              expr_since: Optional[float] = None,
                              expr_prev: Optional[str] = None,
                              update_bounds: bool = True) -> Image.Image:
        """按"整体包围盒（头壳+双耳）"归一化：放大渲染后以整体中心裁出球窗尺寸。
        六个主题的视觉高度统一为球窗的 FIGURE_FILL（解决各主题大小不一致）。"""
        size = self._size if size is None else int(size)
        expr_since = self._v2_expr_since if expr_since is None else expr_since
        expr_prev = self._v2_expr_prev if expr_prev is None else expr_prev

        m = self._v2_renderer.manifest(theme_id)
        hg = m.head_guard
        fx0 = min(hg[0], m.left_ear.box[0], m.right_ear.box[0])
        fy0 = min(hg[1], m.left_ear.box[1], m.right_ear.box[1])
        fx1 = max(hg[2], m.left_ear.box[2], m.right_ear.box[2])
        fy1 = max(hg[3], m.left_ear.box[3], m.right_ear.box[3])
        fig_span = max(fx1 - fx0, fy1 - fy0, 1)
        scale = size * self.FIGURE_FILL / fig_span
        render_size = max(size, round(m.source_size[1] * scale))
        img = self._v2_renderer.render(
            theme_id, expr, render_size,
            gaze=(gx, gy), face_offset=(fx, fy), time_s=now,
            expression_age_s=now - expr_since,
            previous_expression_id=expr_prev)
        sc = render_size / m.source_size[1]
        cx, cy = (fx0 + fx1) / 2 * sc, (fy0 + fy1) / 2 * sc
        half = size / 2
        left = min(max(0.0, cx - half), max(0, render_size - size))
        top = min(max(0.0, cy - half), max(0, render_size - size))
        img = img.crop((round(left), round(top),
                        round(left + size), round(top + size)))
        if img.size != (size, size):
            img = img.resize((size, size), Image.LANCZOS)
        prepared = _prepare_colorkey(img)
        if update_bounds:
            self._visual_bbox = prepared.getchannel("A").getbbox() or (0, 0, size, size)
        return prepared


    @staticmethod
    def _replace_queue_item(target_queue: queue.Queue, item) -> None:
        while True:
            try:
                target_queue.get_nowait()
            except queue.Empty:
                break
        try:
            target_queue.put_nowait(item)
        except queue.Full:
            pass

    def _ensure_v2_render_worker(self) -> None:
        if self._v2_render_thread and self._v2_render_thread.is_alive():
            return
        self._v2_render_stop.clear()
        self._v2_render_thread = threading.Thread(
            target=self._v2_render_worker,
            name="VoxAI-PetRenderer",
            daemon=True,
        )
        self._v2_render_thread.start()

    def _cancel_v2_render_requests(self) -> None:
        self._v2_render_generation += 1
        self._v2_last_requested_sig = None
        self._replace_queue_item(self._v2_render_requests, None)
        while True:
            try:
                self._v2_render_results.get_nowait()
            except queue.Empty:
                break

    def _v2_render_worker(self) -> None:
        while not self._v2_render_stop.is_set():
            try:
                request = self._v2_render_requests.get(timeout=0.1)
            except queue.Empty:
                continue
            if request is None:
                continue
            self._v2_render_inflight = True
            try:
                image = self._v2_render_normalized(
                    request[2], request[4], request[5], request[6], request[7],
                    request[10], request[11], size=request[3],
                    expr_since=request[8], expr_prev=request[9], update_bounds=False)
                bbox = image.getchannel("A").getbbox() or (
                    0, 0, request[3], request[3])
                result = (request[0], request[1], request[2], request[3],
                          request[12], image, bbox)
                self._replace_queue_item(self._v2_render_results, result)
            except Exception:
                pass
            finally:
                self._v2_render_inflight = False

    def _request_v2_frame(self, expr: str, gx: float, gy: float,
                          fx: float, fy: float, now: float, signature) -> None:
        self._ensure_v2_render_worker()
        self._v2_render_seq += 1
        seq = self._v2_render_seq
        self._v2_latest_requested_seq = seq
        self._v2_last_requested_sig = signature
        request = (
            seq, self._v2_render_generation, self._pet_model, self._size,
            expr, gx, gy, now, self._v2_expr_since, self._v2_expr_prev,
            fx, fy, signature,
        )
        self._replace_queue_item(self._v2_render_requests, request)
        self._v2_pending_max = max(
            self._v2_pending_max, self._v2_render_requests.qsize())

    def _poll_v2_render_results(self) -> None:
        latest = None
        while True:
            try:
                candidate = self._v2_render_results.get_nowait()
            except queue.Empty:
                break
            if latest is None or candidate[0] > latest[0]:
                latest = candidate
        if latest is None:
            return
        seq, generation, model, size, signature, image, bbox = latest
        if (self._destroyed or generation != self._v2_render_generation
                or seq <= self._v2_last_applied_seq
                or model != self._pet_model or size != self._size):
            return
        try:
            image_tk = self._v2_imgtk
            if (image_tk is not None and image_tk.width() == size
                    and image_tk.height() == size):
                image_tk.paste(image)
            else:
                image_tk = ImageTk.PhotoImage(image)
                self._canvas.itemconfig(self._ball_item, image=image_tk)
            self._v2_last_pil = image
            self._v2_imgtk = image_tk
            self._visual_bbox = bbox
            self._canvas.itemconfig(self._ball_item, image=image_tk)
            self._canvas.coords(
                self._ball_item, self._size / 2.0,
                self._size / 2.0 + self._bob)
            self._v2_last_sig = signature
            self._v2_last_applied_seq = seq
        except Exception:
            pass
    def react(self, kind: str, duration: float = 2.0) -> None:
        """短暂情绪反应：robot 用矢量表情库，V2 用 10 表情映射（两库任一命中即收）"""
        if kind in self.REACTION_EXPR or kind in _V2_REACTION_MAP:
            self._reaction = (kind, time.monotonic() + duration)


    def note_typing_activity(self, now: Optional[float] = None) -> None:
        """续接连续打字会话（不保存任何按键内容）；停顿超 1 秒后的首键算新会话"""
        current = time.monotonic() if now is None else float(now)
        if current >= self._typing_until:
            self._typing_since = current   # 上一段已停，新连续打字开始
        self._typing_until = max(self._typing_until, current + self.TYPING_HOLD_S)
        self._last_interaction = current
        self._sleeping = False

    def _typing_expr(self, robot: bool) -> str:
        """连续打字分档表情：0-2s 沮丧，2-5s 不开心，>5s 愤怒（robot 无前两档映射 pout）"""
        dur = time.monotonic() - getattr(self, "_typing_since", 0.0)
        if dur < 2.0:
            return "pout" if robot else "depressed"
        if dur < 5.0:
            return "pout" if robot else "unhappy"
        return "angry"

    def visual_bounds(self) -> Tuple[int, int, int, int]:
        """返回宠物实际可见像素的屏幕矩形，透明窗口边缘不参与气泡避让。"""
        bob = float(getattr(self, "_bob", 0.0))
        bbox = self._visual_bbox
        if self._pet_model == "robot":
            bx0, by0, bx1, by1 = self._robot_ball_bbox
            boxes = [(bx0, by0 + bob, bx1, by1 + bob)]
            for item in self._face_items + self._head_items:
                try:
                    item_bbox = self._canvas.bbox(item)
                    if item_bbox:
                        boxes.append(item_bbox)
                except Exception:
                    pass
            if boxes:
                bbox = (
                    min(box[0] for box in boxes),
                    min(box[1] for box in boxes),
                    max(box[2] for box in boxes),
                    max(box[3] for box in boxes),
                )
        else:
            bbox = (bbox[0], bbox[1] + bob,
                    bbox[2], bbox[3] + bob)

        x0 = max(0, min(self._size - 1, int(bbox[0])))
        y0 = max(0, min(self._size - 1, int(bbox[1])))
        x1 = max(x0 + 1, min(self._size, int(bbox[2])))
        y1 = max(y0 + 1, min(self._size, int(bbox[3])))
        wx = self._window.winfo_x()
        wy = self._window.winfo_y()
        return (
            wx + x0,
            wy + y0,
            max(1, x1 - x0),
            max(1, y1 - y0),
        )


    def position(self) -> Tuple[int, int]:
        """返回当前位置"""
        return self._x, self._y

    # ─── 动画 ─────────────────────────────────────

    def _debug_metrics(self, now: float) -> None:
        """临时调试（VOXAI_DEBUG_METRICS=1 时启用）：每 3s 打印窗口/画布真实度量"""
        import os
        if not os.environ.get("VOXAI_DEBUG_METRICS"):
            return
        if now - getattr(self, "_dbg_last", 0.0) < 3.0:
            return
        self._dbg_last = now
        try:
            import win32gui
            rect = win32gui.GetWindowRect(int(self._window.wm_frame(), 16))
        except Exception as e:
            rect = f"err:{e}"
        try:
            ball_bbox = self._canvas.bbox(self._ball_item)
        except Exception:
            ball_bbox = None
        try:
            scaling = ctk.ScalingTracker.get_window_scaling(self._window)
        except Exception:
            scaling = "detached"
        print(f"[DBG] size={self._size} "
              f"winfo_xy=({self._window.winfo_x()},{self._window.winfo_y()}) "
              f"winfo_wh=({self._window.winfo_width()}x{self._window.winfo_height()}) "
              f"canvas_wh=({self._canvas.winfo_width()}x{self._canvas.winfo_height()}) "
              f"ball_bbox={ball_bbox} visual_bbox={self._visual_bbox} "
              f"win32={rect} vb={self.visual_bounds()} "
              f"scaling={scaling}",
              flush=True)

    def _animate(self) -> None:
        now = time.monotonic()
        self._debug_metrics(now)
        try:
            if not self._window.winfo_viewable():
                self._motion_last_time = now
                self._motion_deadline = now + self.MOTION_INTERVAL_S
                self._window.after(500, self._animate)
                return

            # DisplaySwitch / hot-unplug can invalidate a secondary monitor
            # without delivering a reliable Tk event.  The animation loop is
            # the one callback known to stay alive for the pet's lifetime, so
            # use a cheap 500 ms native-rectangle guard here as the primary
            # recovery lane.  The slower topmost guard remains a second lane.
            if now >= self._display_guard_at:
                self._display_guard_at = now + 0.5
                self._recover_visible_position()

            if now < self._motion_deadline:
                delay_ms = max(1, math.ceil(
                    (self._motion_deadline - now) * 1000.0))
                self._window.after(delay_ms, self._animate)
                return
            dt = min(0.1, max(0.0, now - self._motion_last_time))
            self._motion_last_time = now
            self._poll_v2_render_results()
            self._update_pointer_state(now, dt)

            # 拖拽应用：绝对锚点 + 步进钳制——目标 = 指针 - 抓取锚点，每帧朝目标
            # 收敛（钳制只限速不限精度），拖快落后也会自动追上、松手零偏移；
            # 指针坐标已实测全屏 == 物理像素（无跨屏断层），绝对锚点可靠
            if self._moving and not self._locked:
                try:
                    px, py = self._window.winfo_pointerxy()
                    dx = int(px - self._drag_anchor[0]) - self._x
                    dy = int(py - self._drag_anchor[1]) - self._y
                    max_step = max(8, self._size // 2)
                    dx = max(-max_step, min(max_step, dx))
                    dy = max(-max_step, min(max_step, dy))
                    if dx or dy:
                        nx, ny = self._x + dx, self._y + dy
                        self._x, self._y = nx, ny
                        self._window.wm_geometry(
                            f"{self._size}x{self._size}+{nx}+{ny}")
                except Exception:
                    pass

            # 尺寸看门狗：窗口物理尺寸必须恒等于 self._size。任何残留缩放
            # （理论上已被创建时的 remove_window 根除）一旦出现立即复位并重渲，
            # 防"画面只剩一角/坐标系分裂"复发
            if not self._moving and not self._resize_active:
                try:
                    if self._window.winfo_width() not in (self._size, 1):
                        self._canvas.configure(width=self._size, height=self._size)
                        self._window.wm_geometry(
                            f"{self._size}x{self._size}+{self._x}+{self._y}")
                        self._v2_last_sig = None
                        self._v2_last_requested_sig = None
                        self._last_face_sig = None
                        self._last_head_sig = None
                except Exception:
                    pass

            if self._reaction and now >= self._reaction[1]:
                self._reaction = None
            if not self._active and not self._sleeping \
                    and now - self._last_interaction > self.SLEEP_AFTER:
                self._sleeping = True

            if self._active:
                self._expr_name = "listening"
                self._sleeping = False
            else:
                if self._reaction:
                    self._expr_name = self.REACTION_EXPR.get(
                        self._reaction[0], "confused")
                elif self._moving:
                    self._expr_name = "surprised"
                elif now < self._typing_until:
                    self._expr_name = self._typing_expr(robot=True)
                elif self._sleeping:
                    self._expr_name = "sleepy"
                else:
                    previous_group = self._expression
                    self._expression = "near" if self._cursor_near else "far"
                    if self._expression != previous_group:
                        subset = self.NEAR_SET if self._cursor_near else self.FAR_SET
                        self._expr_name = subset[0]
                        self._expr_cycle_at = now + self.NEAR_EXPR_PERIOD_S
                    elif now >= self._expr_cycle_at:
                        self._expr_cycle_at = now + self.NEAR_EXPR_PERIOD_S
                        subset = self.NEAR_SET if self._cursor_near else self.FAR_SET
                        index = ((subset.index(self._expr_name) + 1) % len(subset)
                                 if self._expr_name in subset else 0)
                        self._expr_name = subset[index]

                if now >= self._next_blink:
                    self._next_blink = now + random.uniform(2.5, 6.0)
                    if not self._sleeping:
                        self._blink_until = now + self.BLINK_S
                if now >= self._ear_next_wiggle and not self._sleeping:
                    self._ear_next_wiggle = now + random.uniform(4.0, 8.0)
                    self._ear_wiggle_start = now
                    self._ear_wiggle_side = random.choice(("left", "right"))

            tip_l = tip_r = 0.0
            squeeze = 0.0
            if self._ear_wiggle_start is not None:
                progress = (now - self._ear_wiggle_start) / self.EAR_WIGGLE_S
                if progress >= 1.0:
                    self._ear_wiggle_start = None
                else:
                    envelope = math.sin(progress * math.pi * 5) * (1.0 - progress)
                    if self._ear_wiggle_side == "left":
                        tip_l = 3.0 * envelope
                    else:
                        tip_r = 3.0 * envelope
                    squeeze = 0.12 * abs(envelope)

            self._apply_motion_frame(now)

            if self._pet_model != "robot":
                if (not self._active and not self._sleeping and not self._reaction
                        and not self._cursor_near and now >= self._v2_next_guest):
                    self._v2_guest = random.choice(_V2_GUEST_POOL)
                    self._v2_guest_until = now + 8.0
                    self._v2_next_guest = now + random.uniform(180, 300)
                expr = self._v2_expression_for(now)
                if expr != self._v2_expr:
                    self._v2_expr_prev, self._v2_expr = self._v2_expr, expr
                    self._v2_expr_since = now
                gx, gy = self._v2_gaze()
                fx, fy = self._face_follow_x, self._face_follow_y
                signature = self._v2_frame_signature(expr, gx, gy, now, fx, fy)
                if (not self._resize_active
                        and signature != self._v2_last_requested_sig):
                    self._request_v2_frame(expr, gx, gy, fx, fy, now, signature)
            else:
                face_signature = (
                    self._expr_name, now < self._blink_until, self._paused,
                    self._sleeping, round(self._eye_dx * 4) / 4,
                    round(self._eye_dy * 4) / 4,
                    round((now % 1.8) / 1.8 * 8) if self._sleeping else -1,
                )
                if face_signature != self._last_face_sig:
                    self._last_face_sig = face_signature
                    self._draw_face()
                head_signature = (
                    self._ear_style, round(tip_l * 2) / 2,
                    round(tip_r * 2) / 2, round(squeeze * 24) / 24,
                )
                if head_signature != self._last_head_sig:
                    self._last_head_sig = head_signature
                    self._draw_head(tip_l, tip_r, squeeze)
        except Exception:
            pass

        if self._destroyed:
            return
        current = time.monotonic()
        if self._motion_deadline <= current:
            missed = int((current - self._motion_deadline) / self.MOTION_INTERVAL_S) + 1
            self._motion_deadline += missed * self.MOTION_INTERVAL_S
        delay_ms = max(1, math.ceil((self._motion_deadline - current) * 1000.0))
        self._window.after(delay_ms, self._animate)

    # ─── 显示控制 ─────────────────────────────────

    def _schedule_topmost_guard(self, *, immediate: bool = False) -> None:
        """Keep the visible pet at the head of the topmost band, focus-free."""
        self._cancel_after("_topmost_after")
        if self._destroyed:
            return
        delay = 0 if immediate else self.TOPMOST_GUARD_MS
        self._topmost_after = self._window.after(delay, self._ensure_topmost)

    def _ensure_topmost(self) -> None:
        self._topmost_after = None
        if self._destroyed:
            return
        self._recover_visible_position()
        try:
            if self._window.winfo_viewable():
                import win32con
                import win32gui
                hwnd = int(self._window.wm_frame(), 16)
                win32gui.SetWindowPos(
                    hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
                    | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
        except Exception:
            # Tk fallback keeps the contract on systems without pywin32.
            try:
                if self._window.winfo_viewable():
                    self._window.attributes("-topmost", True)
            except Exception:
                pass
        self._schedule_topmost_guard()

    def _recover_visible_position(self) -> bool:
        """Pull the pet onto a live monitor after display topology changes.

        The topmost guard already runs periodically, so folding the cheap
        visibility check into it avoids another animation-loop or polling
        timer.  Geometry remains physical-pixel based, matching drag logic.
        """
        if (getattr(self, "_destroyed", False)
                or getattr(self, "_moving", False)
                or getattr(self, "_resize_active", False)):
            return False
        try:
            from utils.monitors import clamp_rect_visible
            # Tk's coordinates can remain in the removed monitor's old DPI
            # space after DisplaySwitch.  Read the actual HWND rectangle and
            # enumerate workareas in the same Per-Monitor-V2 process instead.
            native = False
            try:
                import win32gui
                hwnd = int(self._window.wm_frame(), 16)
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                x, y = int(left), int(top)
                width = max(1, int(right - left))
                height = max(1, int(bottom - top))
                native = True
            except Exception:
                x, y = int(self._window.winfo_x()), int(self._window.winfo_y())
                width = height = self._size
                hwnd = None
            nx, ny = clamp_rect_visible(x, y, width, height)
            if (nx, ny) == (x, y):
                self._x, self._y = x, y
                return False
            self._x, self._y = int(nx), int(ny)
            self._window.wm_geometry(
                f"{self._size}x{self._size}+{self._x}+{self._y}")
            if native and hwnd:
                import win32con
                win32gui.SetWindowPos(
                    hwnd, win32con.HWND_TOPMOST,
                    self._x, self._y, self._size, self._size,
                    win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW)
            # A recovered window may land on a monitor with different DPI.
            self._drag_monitor = None
            self._refresh_after_drag_dpi()
            _logger.info(
                "[FloatingWindow] 显示器变化回收桌宠: "
                f"({x},{y},{width},{height}) -> ({self._x},{self._y},"
                f"{self._size},{self._size})")
            return True
        except Exception as exc:
            if time.monotonic() - getattr(
                    self, "_last_recovery_warning_at", 0.0) >= 5.0:
                self._last_recovery_warning_at = time.monotonic()
                _logger.warning(f"[FloatingWindow] 桌宠可见区回收失败: {exc}")
            return False

    def show(self) -> None:
        self._recover_visible_position()
        self._window.deiconify()
        self._schedule_topmost_guard(immediate=True)

    def hide(self) -> None:
        self._cancel_after("_topmost_after")
        self._window.withdraw()

    def is_visible(self) -> bool:
        return self._window.winfo_viewable()

    def destroy(self) -> None:
        self._cancel_press_timer()
        self._destroyed = True
        self._cancel_resize_jobs()
        self._cancel_after("_size_save_after")
        self._cancel_after("_topmost_after")
        self._window.destroy()
        self._cancel_v2_render_requests()
        self._v2_render_stop.set()
        self._replace_queue_item(self._v2_render_requests, None)
