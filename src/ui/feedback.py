"""Shared feedback event presenter for the pet popup and the HUD."""
from __future__ import annotations

import time
import tkinter as tk
import tkinter.font as tkfont
from math import ceil
from dataclasses import dataclass, field, replace
from typing import Callable, Optional, Tuple

from ui import theme
from utils.i18n import bilingual as bi


@dataclass(frozen=True)
class FeedbackAction:
    label: str
    callback: Callable[[], None]


@dataclass(frozen=True)
class FeedbackEvent:
    event_id: str
    kind: str
    text: str
    duration_ms: int = 3500
    sticky: bool = False
    actions: Tuple[FeedbackAction, ...] = field(default_factory=tuple)
    correction_trace: object = None
    created_at: float = field(default_factory=time.monotonic)

    @property
    def priority(self) -> int:
        return {
            "recording": 40,
            "busy": 40,
            "error": 30,
            "correction": 20,
            "correction_done": 20,
            "success": 10,
            "status": 0,
        }.get(self.kind, 0)


def _rounded_rect(canvas, x0, y0, x1, y1, r, fill, outline, tags):
    """与状态气泡同款的圆角矩形（4 弧 + 2 矩形），返回创建的元素 id 列表"""
    r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    kw = {"outline": "", "tags": tags}
    items = [
        canvas.create_arc(x0, y0, x0 + 2 * r, y0 + 2 * r, start=90, extent=90,
                          style=tk.PIESLICE, fill=fill, **kw),
        canvas.create_arc(x1 - 2 * r, y0, x1, y0 + 2 * r, start=0, extent=90,
                          style=tk.PIESLICE, fill=fill, **kw),
        canvas.create_arc(x0, y1 - 2 * r, x0 + 2 * r, y1, start=180, extent=90,
                          style=tk.PIESLICE, fill=fill, **kw),
        canvas.create_arc(x1 - 2 * r, y1 - 2 * r, x1, y1, start=270, extent=90,
                          style=tk.PIESLICE, fill=fill, **kw),
        canvas.create_rectangle(x0 + r, y0, x1 - r, y1, fill=fill, **kw),
        canvas.create_rectangle(x0, y0 + r, x1, y1 - r, fill=fill, **kw),
    ]
    if outline:
        # 细描边：四段直线 + 四段弧（outline 模式）
        ol = {"width": 1, "tags": tags}
        items += [
            canvas.create_line(x0 + r, y0, x1 - r, y0, fill=outline, **ol),
            canvas.create_line(x0 + r, y1, x1 - r, y1, fill=outline, **ol),
            canvas.create_line(x0, y0 + r, x0, y1 - r, fill=outline, **ol),
            canvas.create_line(x1, y0 + r, x1, y1 - r, fill=outline, **ol),
            canvas.create_arc(x0, y0, x0 + 2 * r, y0 + 2 * r, start=90, extent=90,
                              style=tk.ARC, outline=outline, **ol),
            canvas.create_arc(x1 - 2 * r, y0, x1, y0 + 2 * r, start=0, extent=90,
                              style=tk.ARC, outline=outline, **ol),
            canvas.create_arc(x0, y1 - 2 * r, x0 + 2 * r, y1, start=180, extent=90,
                              style=tk.ARC, outline=outline, **ol),
            canvas.create_arc(x1 - 2 * r, y1 - 2 * r, x1, y1, start=270, extent=90,
                              style=tk.ARC, outline=outline, **ol),
        ]
    return items


class FeedbackPresenter:
    """Own one feedback event and render it through exactly one display target."""

    def __init__(self, master, popup_getter: Callable[[], object],
                 hud_getter: Callable[[], object],
                 pet_visible: Callable[[], bool],
                 on_action: Optional[Callable[[], None]] = None):
        self.master = master
        self._popup_getter = popup_getter
        self._hud_getter = hud_getter
        self._pet_visible = pet_visible
        self._on_action = on_action
        self._current: Optional[FeedbackEvent] = None
        self._listening = None
        self._deadline = 0.0
        self._timer = None
        self._action_window = None
        self._action_follow_after = None

    @property
    def current(self) -> Optional[FeedbackEvent]:
        return self._current

    def publish(self, event: FeedbackEvent, force: bool = False) -> bool:
        if getattr(self._popup_getter(), "interactive", False) is True:
            return False  # A status update cannot interrupt the user's pending choice.
        current = self._current
        if (not force and current and self.remaining_ms() > 0
                and event.priority < current.priority):
            return False
        self.dismiss(render_listening=False)
        self._current = event
        self._deadline = float("inf") if event.sticky else (
            time.monotonic() + max(1, event.duration_ms) / 1000.0)
        self._render()
        if not event.sticky:
            self._timer = self.master.after(max(1, event.duration_ms), self.dismiss)
        return True

    def remaining_ms(self) -> int:
        if not self._current:
            return 0
        if self._deadline == float("inf"):
            return 2_147_483_647
        return max(0, int((self._deadline - time.monotonic()) * 1000))

    def show_document(self, text: str, duration_ms: int) -> bool:
        """Use the existing bubble, but never evict a pending decision."""
        if self._current and self._current.actions:
            return False
        return self.publish(FeedbackEvent(
            event_id=f"document-{time.monotonic_ns()}", kind="document",
            text=text, duration_ms=duration_ms), force=True)

    def set_listening(self, text="") -> None:
        """Show a passive live-mic hint without consuming an underlying reminder."""
        if text == (self._listening.text if self._listening else ""):
            return
        self._listening = FeedbackEvent("duplex-listening", "recording", text, sticky=True) if text else None
        if self._listening is None and not self._current:
            self.dismiss()
        else:
            self._render()

    def transfer(self) -> None:
        """Move the active event between popup/HUD without restarting its clock."""
        if not self._listening and (not self._current or self.remaining_ms() <= 0):
            return
        popup, hud = self._popup_getter(), self._hud_getter()
        try:
            if self._pet_visible():
                if hud:
                    hud.dismiss()
            elif popup:
                popup.dismiss()
        except Exception:
            pass
        self._render()

    def dismiss(self, *, render_listening=True) -> None:
        if self._timer:
            try:
                self.master.after_cancel(self._timer)
            except Exception:
                pass
            self._timer = None
        for target in (self._popup_getter(), self._hud_getter()):
            if target:
                try:
                    target.dismiss()
                except Exception:
                    pass
        self._current = None
        self._deadline = 0.0
        self._destroy_actions()
        if render_listening and self._listening:
            self._render()

    @staticmethod
    def _keyboard_confirmation_action(
            event: Optional[FeedbackEvent]) -> Optional[FeedbackAction]:
        """Choose one unambiguous affirmative action, never a list choice.

        Candidate-app/schedule choices and destructive actions deliberately
        have no implicit default.  This prevents an ordinary keystroke from
        opening the wrong app, deleting data, cancelling a draft, or snoozing
        a reminder while still allowing the visible Confirm/Correct/Got-it
        button to be accepted with Enter without moving the mouse.
        """
        if not event or not event.actions:
            return None
        exact = {
            "确认", "确定", "识别正确", "知道了", "好的", "是",
            "confirm", "ok", "correct", "got it", "yes",
        }
        matches = []
        for action in event.actions:
            label = " ".join(str(action.label or "").strip().lower().split())
            if (label in exact or label.startswith("确认")
                    or label.startswith("confirm")):
                matches.append(action)
        return matches[0] if len(matches) == 1 else None

    def confirm_by_keyboard(self) -> bool:
        """Invoke the currently visible, unambiguous confirmation action."""
        if getattr(self._popup_getter(), "interactive", False) is True:
            return False
        action = self._keyboard_confirmation_action(self._current)
        if action is None:
            return False
        self.dismiss()
        on_action = getattr(self, "_on_action", None)
        if on_action is not None:
            on_action()
        action.callback()
        return True

    def _render(self) -> None:
        event = self._current
        if self._listening is not None:
            if event and event.kind == "document":
                event = replace(event, text=event.text + "\n" + self._listening.text)
            elif event and event.actions:
                event = replace(event, text=self._listening.text + "\n" + event.text)
            else:
                event = self._listening
        if not event or getattr(self._popup_getter(), "interactive", False) is True:
            return
        remaining = event.duration_ms if event.sticky else self.remaining_ms()
        target = self._popup_getter() if self._pet_visible() else self._hud_getter()
        if target:
            target.show_feedback(event, remaining_ms=remaining)
        self._show_actions(event, target)

    def suspend_for_controls(self) -> None:
        """Hide parallel feedback surfaces while keeping any unconfirmed reminder."""
        self._destroy_actions()
        if hud := self._hud_getter():
            hud.dismiss()

    def _destroy_actions(self) -> None:
        follow_after, self._action_follow_after = self._action_follow_after, None
        if follow_after:
            try:
                self.master.after_cancel(follow_after)
            except Exception:
                pass
        window, self._action_window = self._action_window, None
        if window:
            try:
                window.destroy()
            except Exception:
                pass

    def _action_geometry(self, target, width: int, height: int) -> tuple[int, int]:
        """Keep the action bar attached to the bubble and away from the pet."""
        host = getattr(target, "_window", None)
        try:
            host.update_idletasks()
            host_x, host_y = host.winfo_rootx(), host.winfo_rooty()
            host_w, host_h = host.winfo_width(), host.winfo_height()
            side = getattr(target, "_side", "center")
            if side == "right":
                x = host_x
            elif side == "left":
                x = host_x + host_w - width
            else:
                x = host_x + (host_w - width) // 2
            y = host_y + host_h + 6
            anchor = getattr(target, "_anchor", None)
            if callable(anchor):
                pet_x, _pet_y, pet_w, _pet_h = anchor()
                if side == "right":
                    x = max(x, pet_x + pet_w + 8)
                elif side == "left":
                    x = min(x, pet_x - width - 8)
            mon_l = int(getattr(target, "_mon_l", 0))
            mon_t = int(getattr(target, "_mon_t", 0))
            mon_r = int(getattr(target, "_mon_r", host.winfo_screenwidth()))
            mon_b = int(getattr(target, "_mon_b", host.winfo_screenheight()))
            x = min(max(mon_l, x), max(mon_l, mon_r - width))
            if y + height > mon_b:
                y = host_y - height - 6
            y = min(max(mon_t, y), max(mon_t, mon_b - height))
            return int(x), int(y)
        except Exception:
            screen_w = self.master.winfo_screenwidth()
            return max(0, (screen_w - width) // 2), 80

    def _follow_actions(self, target) -> None:
        window = self._action_window
        if not window:
            return
        try:
            window.update_idletasks()
            width, height = window.winfo_reqwidth(), window.winfo_reqheight()
            x, y = self._action_geometry(target, width, height)
            window.geometry(f"+{x}+{y}")
            self._action_follow_after = self.master.after(
                80, lambda: self._follow_actions(target))
        except Exception:
            self._action_follow_after = None

    @staticmethod
    def _plan_action_grid(natural_widths, available_width: int,
                          host_width: int = 0, gap: int = 8,
                          max_columns: int = 12) -> tuple[int, int, int, int]:
        """Return columns, rows, cell width and a screen-bounded bar width.

        Confirmation choices used to be drawn in one unbounded row.  That
        made later buttons invisible for duplicate schedules or a narrow
        monitor.  A small uniform grid is easier to scan and remains attached
        to the same bubble.
        """
        widths = [max(72, int(value)) for value in natural_widths]
        if not widths:
            return 0, 0, 0, 0
        available = max(72, int(available_width))
        widest = min(available, max(widths))
        columns = min(max(1, int(max_columns)), len(widths))
        while columns > 1:
            required = columns * widest + gap * (columns - 1)
            if required <= available:
                break
            columns -= 1
        rows = int(ceil(len(widths) / columns))
        content_width = min(
            available, columns * widest + gap * (columns - 1))
        width = min(available, max(content_width, int(host_width or 0)))
        cell_width = max(
            1, (width - gap * max(0, columns - 1)) // columns)
        return columns, rows, cell_width, width

    def _show_actions(self, event: FeedbackEvent, target) -> None:
        self._destroy_actions()
        if not event.actions:
            return
        transparent = "#010203"
        window = tk.Toplevel(self.master, bg=transparent, takefocus=0)
        self._action_window = window
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        try:
            window.wm_attributes("-transparentcolor", transparent)
        except Exception:
            window.attributes("-alpha", 0.96)

        normal_font = tkfont.Font(
            window, family="Microsoft YaHei UI", size=-15, weight="bold")
        labels = [action.label for action in event.actions]
        gap = 8
        min_cell = 72
        natural_widths = [
            max(min_cell, normal_font.measure(label) + 28)
            for label in labels]
        # 条宽跟随宿主（气泡/HUD），但绝不超过当前显示器工作区。
        host_w = 0
        try:
            host = getattr(target, "_window", None)
            host.update_idletasks()
            host_w = int(host.winfo_width())
        except Exception:
            pass
        try:
            monitor_width = (
                int(getattr(target, "_mon_r"))
                - int(getattr(target, "_mon_l")))
            width_ratio = min(
                1.0, max(0.1, float(getattr(target, "MAX_WIDTH_RATIO", 1.0))))
            available_width = max(
                min_cell,
                int(monitor_width * width_ratio))
        except Exception:
            available_width = max(min_cell, int(window.winfo_screenwidth()) - 24)
        columns, rows, cell_width, width = self._plan_action_grid(
            natural_widths, available_width, host_w, gap)
        cell_height = normal_font.metrics("linespace") + 10
        height = rows * cell_height + gap * max(0, rows - 1)
        reserve = getattr(target, "set_action_footprint", None)
        if callable(reserve):
            reserve(height + 6)
        canvas = tk.Canvas(
            window, width=width, height=height, bg=transparent,
            highlightthickness=0, bd=0, takefocus=0)
        canvas.pack()
        window._action_fonts = (normal_font,)
        window._action_canvas = canvas

        # 语义文字色：识别正确=成功色，修改/重试=蓝，关闭=弱化，其余=主色
        def text_color(label: str) -> str:
            if label == bi("识别正确", "Correct"):
                return theme.current("SUCCESS")
            if label == bi("修改", "Edit") or "重试" in label or "Retry" in label:
                return theme.current("ACCENT_BLUE")
            if label == bi("关闭", "Close"):
                return theme.current("TEXT_MUTED")
            return theme.current("TEXT_MAIN")

        for index, action in enumerate(event.actions):
            def invoke(_event=None, item=action):
                self.dismiss()
                on_action = getattr(self, "_on_action", None)
                if on_action is not None:
                    on_action()
                item.callback()
            normal = text_color(action.label)
            row, column = divmod(index, columns)
            items_in_row = min(columns, len(labels) - row * columns)
            row_width = items_in_row * cell_width + gap * max(0, items_in_row - 1)
            row_left = max(0, (width - row_width) // 2)
            left = row_left + column * (cell_width + gap)
            right = left + cell_width
            top = row * (cell_height + gap)
            bottom = top + cell_height
            tag = f"action-{index}"
            fill = theme.current("BG_CARD_LIGHT")
            border = theme.current("BORDER")
            items = _rounded_rect(canvas, left, top, right, bottom,
                                  cell_height // 2, fill, border, (tag,))
            for iid in items[:6]:
                canvas.addtag_withtag(f"{tag}-body", iid)
            for iid in items[6:]:
                canvas.addtag_withtag(f"{tag}-edge", iid)
            text_item = canvas.create_text(
                (left + right) // 2, (top + bottom) // 2,
                text=action.label, fill=normal,
                font=normal_font, tags=(tag,))

            def on_enter(_event, tag=tag, item=text_item):
                canvas.itemconfigure(f"{tag}-body", fill=theme.current("ACCENT_INDIGO"))
                canvas.itemconfigure(f"{tag}-edge", fill=theme.current("ACCENT_PURPLE"))
                canvas.itemconfigure(item, fill="#FFFFFF")
                canvas.configure(cursor="hand2")

            def on_leave(_event, tag=tag, item=text_item, color=normal):
                canvas.itemconfigure(f"{tag}-body", fill=theme.current("BG_CARD_LIGHT"))
                canvas.itemconfigure(f"{tag}-edge", fill=theme.current("BORDER"))
                canvas.itemconfigure(item, fill=color)
                canvas.configure(cursor="")

            canvas.tag_bind(tag, "<Enter>", on_enter)
            canvas.tag_bind(tag, "<Leave>", on_leave)
            canvas.tag_bind(tag, "<ButtonRelease-1>", invoke)

        window.update_idletasks()
        x, y = self._action_geometry(target, width, height)
        window.wm_geometry(f"{width}x{height}+{x}+{y}")
        theme.make_tool_window(window, no_activate=True)
        window.deiconify()
        self._action_follow_after = self.master.after(
            80, lambda: self._follow_actions(target))

