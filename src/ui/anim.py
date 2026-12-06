"""补间动画助手：easeOutCubic 缓动 + 帧驱动的尺寸/透明度动画"""
import logging
from typing import Callable, Optional

_logger = logging.getLogger("voice_input")

FRAME_MS = 16
DUR_APPEAR = 160
DUR_MORPH = 150
DUR_DISMISS = 120


def ease_out_cubic(t: float) -> float:
    """缓出三次曲线：起步快、收尾稳"""
    t = min(max(t, 0.0), 1.0)
    return 1 - (1 - t) ** 3


def animate_size_alpha(window,
                       w0: float, h0: float, w1: float, h1: float,
                       a0: float, a1: float,
                       duration_ms: int,
                       on_frame: Callable[[int, int, float], None],
                       on_done: Optional[Callable[[], None]] = None) -> Callable[[], None]:
    """在 duration 内从 (w0,h0,a0) 补间到 (w1,h1,a1)。

    每帧调用 on_frame(w, h, alpha)；结束调用 on_done。
    返回取消函数（中途取消动画，不再推进帧）。
    """
    steps = max(1, duration_ms // FRAME_MS)
    state = {"i": 0, "cancelled": False, "job": None}

    def step():
        if state["cancelled"]:
            return
        state["i"] += 1
        t = ease_out_cubic(state["i"] / steps)
        w = round(w0 + (w1 - w0) * t)
        h = round(h0 + (h1 - h0) * t)
        a = a0 + (a1 - a0) * t
        try:
            on_frame(w, h, a)
        except Exception as e:
            # 观测点：帧异常不再静默（HUD/弹窗动画夭折排查用）
            _logger.warning(f"[anim] 动画帧异常，动画取消: {e}")
            state["cancelled"] = True
            return
        if state["i"] < steps:
            state["job"] = window.after(FRAME_MS, step)
        elif on_done:
            on_done()

    step()

    def cancel():
        state["cancelled"] = True
        if state["job"]:
            try:
                window.after_cancel(state["job"])
            except Exception:
                pass

    return cancel
