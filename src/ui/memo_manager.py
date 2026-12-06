"""Manual/voice memo and schedule management with natural text parsing."""
from __future__ import annotations

import calendar
import tkinter as tk
from datetime import date, datetime, time as clock_time
from tkinter import messagebox

import customtkinter as ctk

from core.schedule_service import format_schedule_time
from ui.dropdown_wheel import event_wheel_delta


class GroupPicker(ctk.CTkFrame):
    """Compact group dropdown with inline creation and protected deletion."""

    def __init__(self, master, variable, values, command=None,
                 on_create=None, on_delete=None, protected=(), width=150):
        super().__init__(master, fg_color="transparent", width=width, height=30)
        self.variable = variable
        self.values = list(values)
        self.command = command
        self.on_create = on_create
        self.on_delete = on_delete
        self.protected = set(protected)
        self._popup = None
        self.button = ctk.CTkButton(
            self, text="", width=width, height=30, anchor="w",
            command=self._toggle_popup)
        self.button.pack(fill="x", expand=True)
        self.variable.trace_add("write", lambda *_args: self._sync_text())
        self._sync_text()

    def _sync_text(self) -> None:
        self.button.configure(text=f"{self.variable.get() or '选择分组'}  ▾")

    def set_values(self, values) -> None:
        self.values = list(values)
        self._close_popup()

    def _toggle_popup(self) -> None:
        if self._popup is not None:
            self._close_popup()
            return
        popup = ctk.CTkToplevel(self)
        self._popup = popup
        popup.withdraw()
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        popup.configure(fg_color=("#f4f6fb", "#20232d"))
        popup.bind("<Escape>", lambda _event: self._close_popup())
        popup.bind("<FocusOut>", self._schedule_focus_check)

        body = ctk.CTkScrollableFrame(popup, width=205, height=min(260, 38 * max(2, len(self.values))))
        body.pack(fill="both", expand=True, padx=1, pady=(1, 0))
        for name in self.values:
            row = ctk.CTkFrame(body, fg_color="transparent")
            row.pack(fill="x", padx=2, pady=1)
            ctk.CTkButton(
                row, text=name, height=29, anchor="w", fg_color="transparent",
                text_color=("#20263a", "#edf0f7"), hover_color=("#dde5f5", "#303747"),
                command=lambda value=name: self._select(value)).pack(
                    side="left", fill="x", expand=True)
            if name not in self.protected and self.on_delete is not None:
                ctk.CTkButton(
                    row, text="—", width=32, height=27,
                    fg_color="transparent", text_color="#cc5b62",
                    hover_color=("#f4dadd", "#56343a"),
                    command=lambda value=name: self._delete(value)).pack(
                        side="right", padx=(2, 0))

        entry = ctk.CTkEntry(
            popup, placeholder_text="新分组，回车创建并选择", height=31)
        entry.pack(fill="x", padx=5, pady=5)
        entry.bind("<Return>", lambda _event: self._create(entry.get()))

        popup.update_idletasks()
        self._install_popup_wheel(popup, body)
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 2
        width = max(215, self.winfo_width())
        height = min(345, popup.winfo_reqheight())
        popup.geometry(f"{width}x{height}+{x}+{y}")
        popup.deiconify()
        popup.lift()
        entry.focus_set()

    @staticmethod
    def _scroll_popup(event, body):
        delta = event_wheel_delta(event)
        if not delta:
            return None
        direction = -1 if delta > 0 else 1
        try:
            body._parent_canvas.yview_scroll(direction, "units")
        except (AttributeError, tk.TclError):
            return None
        return "break"

    def _install_popup_wheel(self, popup, body) -> None:
        """Give every nested dropdown widget one scoped wheel binding."""
        tag = f"VoxAIGroupPickerWheel{id(popup)}"
        popup._voxai_wheel_bindtag = tag
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            popup.bind_class(
                tag, sequence,
                lambda event, target=body: self._scroll_popup(event, target),
                add="+")
        pending = [popup]
        while pending:
            widget = pending.pop()
            try:
                tags = list(widget.bindtags())
                if tag not in tags:
                    widget.bindtags((tag, *tags))
                pending.extend(widget.winfo_children())
            except tk.TclError:
                continue

    def _schedule_focus_check(self, _event=None) -> None:
        if self._popup is not None:
            self.after(120, self._close_if_focus_left)

    def _close_if_focus_left(self) -> None:
        popup = self._popup
        if popup is None:
            return
        try:
            focused = popup.focus_get()
            current = focused
            while current is not None:
                if current is popup:
                    return
                current = getattr(current, "master", None)
        except tk.TclError:
            pass
        self._close_popup()

    def _select(self, value: str) -> None:
        self.variable.set(value)
        self._close_popup()
        if self.command is not None:
            self.command(value)

    def _create(self, value: str) -> None:
        clean = str(value or "").strip()
        if not clean or self.on_create is None:
            return
        self._close_popup()
        selected = self.on_create(clean)
        if selected:
            self.variable.set(selected)
            if self.command is not None:
                self.command(selected)

    def _delete(self, value: str) -> None:
        self._close_popup()
        if self.on_delete is not None:
            self.on_delete(value)

    def _close_popup(self) -> None:
        popup, self._popup = self._popup, None
        if popup is not None:
            try:
                tag = getattr(popup, "_voxai_wheel_bindtag", "")
                if tag:
                    for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                        popup.unbind_class(tag, sequence)
                popup.destroy()
            except tk.TclError:
                pass


class CalendarPopup:
    """Small month calendar that remains inactive until a day is clicked."""

    def __init__(self, parent, selected, callback):
        self.callback = callback
        seed = selected or date.today()
        self.year, self.month = seed.year, seed.month
        self.window = ctk.CTkToplevel(parent)
        self.window.title("选择日期")
        self.window.geometry("330x355")
        self.window.resizable(False, False)
        self.window.transient(parent)
        self.window.grab_set()
        self.window.bind("<Escape>", lambda _event: self.window.destroy())
        self.header_var = ctk.StringVar()
        self.days = ctk.CTkFrame(self.window, fg_color="transparent")
        header = ctk.CTkFrame(self.window, fg_color="transparent")
        header.pack(fill="x", padx=10, pady=(10, 4))
        ctk.CTkButton(header, text="‹", width=42, command=lambda: self._move(-1)).pack(side="left")
        ctk.CTkLabel(
            header, textvariable=self.header_var,
            font=("Microsoft YaHei UI", 15, "bold")).pack(
                side="left", fill="x", expand=True)
        ctk.CTkButton(header, text="›", width=42, command=lambda: self._move(1)).pack(side="right")
        self.days.pack(fill="both", expand=True, padx=10, pady=2)
        footer = ctk.CTkFrame(self.window, fg_color="transparent")
        footer.pack(fill="x", padx=10, pady=(2, 10))
        ctk.CTkButton(footer, text="今天", width=80, command=self._today).pack(side="left")
        ctk.CTkButton(
            footer, text="清除日期", width=90, fg_color="#727a8e",
            command=self._clear).pack(side="right")
        self._render()

    def _move(self, delta: int) -> None:
        month = self.month + delta
        self.year += (month - 1) // 12
        self.month = (month - 1) % 12 + 1
        self._render()

    def _render(self) -> None:
        self.header_var.set(f"{self.year} 年 {self.month} 月")
        for child in self.days.winfo_children():
            child.destroy()
        for column, label in enumerate("一二三四五六日"):
            ctk.CTkLabel(self.days, text=label, width=38).grid(
                row=0, column=column, padx=2, pady=2)
        weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(
            self.year, self.month)
        today = date.today()
        for row_index, week in enumerate(weeks, 1):
            for column, day in enumerate(week):
                if not day:
                    ctk.CTkLabel(self.days, text="", width=38).grid(
                        row=row_index, column=column, padx=2, pady=2)
                    continue
                value = date(self.year, self.month, day)
                color = "#5865d8" if value == today else "transparent"
                ctk.CTkButton(
                    self.days, text=str(day), width=38, height=32,
                    fg_color=color,
                    text_color=("#20263a", "#edf0f7") if color == "transparent" else "white",
                    hover_color=("#dce4f5", "#343b4d"),
                    command=lambda chosen=value: self._choose(chosen)).grid(
                        row=row_index, column=column, padx=2, pady=2)

    def _choose(self, value) -> None:
        self.callback(value)
        self.window.destroy()

    def _today(self) -> None:
        self._choose(date.today())

    def _clear(self) -> None:
        self.callback(None)
        self.window.destroy()


class TimeWheelPopup:
    """Two 24-hour wheels; merely opening them never activates a time."""

    def __init__(self, parent, selected, callback):
        self.callback = callback
        seed = selected or datetime.now().time().replace(second=0, microsecond=0)
        self.indices = {"hour": seed.hour, "minute": seed.minute}
        self.touched = False
        self.window = ctk.CTkToplevel(parent)
        self.window.title("选择时间（24小时制）")
        self.window.geometry("360x420")
        self.window.resizable(False, False)
        self.window.transient(parent)
        self.window.grab_set()
        self.window.bind("<Escape>", lambda _event: self.window.destroy())

        ctk.CTkLabel(
            self.window, text="不操作直接确定会跳过时间；滚动或点击后才启用",
            text_color="#7f8ba8").pack(pady=(10, 4))
        body = ctk.CTkFrame(self.window, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=4)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure((0, 1), weight=1, uniform="time_wheel")
        self.hour_wheel = self._wheel(body, "hour", 24, "时", 0)
        self.minute_wheel = self._wheel(body, "minute", 60, "分", 1)
        footer = ctk.CTkFrame(self.window, fg_color="transparent")
        footer.pack(fill="x", padx=18, pady=(4, 12))
        ctk.CTkButton(
            footer, text="清除时间", width=92, fg_color="#727a8e",
            command=self._clear).pack(side="left")
        ctk.CTkButton(
            footer, text="确定", width=92, command=self._confirm).pack(side="right")

    def _wheel(self, master, kind: str, count: int, title: str, column: int):
        frame = ctk.CTkFrame(master)
        frame.grid(row=0, column=column, sticky="nsew", padx=5)
        ctk.CTkLabel(
            frame, text=title, font=("Microsoft YaHei UI", 13, "bold")).pack(pady=4)
        wheel = tk.Listbox(
            frame, exportselection=False, activestyle="none", selectmode=tk.BROWSE,
            justify="center", font=("Microsoft YaHei UI", 13), height=12, width=5,
            borderwidth=0, highlightthickness=0)
        for value in range(count):
            wheel.insert("end", f"{value:02d}")
        wheel.pack(fill="both", expand=True, padx=5, pady=(0, 5))
        # Merely opening the popup must not look selected or activate a time.
        wheel.see(self.indices[kind])
        wheel.bind("<<ListboxSelect>>", lambda _event, k=kind, w=wheel: self._clicked(k, w))
        wheel.bind("<MouseWheel>", lambda event, k=kind, w=wheel: self._rolled(event, k, w))
        wheel.bind("<Button-4>", lambda event, k=kind, w=wheel: self._rolled(event, k, w))
        wheel.bind("<Button-5>", lambda event, k=kind, w=wheel: self._rolled(event, k, w))
        return wheel

    def _clicked(self, kind: str, wheel) -> None:
        selected = wheel.curselection()
        if selected:
            self.indices[kind] = int(selected[0])
            self.touched = True

    def _rolled(self, event, kind: str, wheel):
        delta = event_wheel_delta(event)
        if not delta:
            return "break"
        step = -1 if delta > 0 else 1
        limit = int(wheel.size())
        index = (self.indices[kind] + step) % limit
        self.indices[kind] = index
        self.touched = True
        wheel.selection_clear(0, "end")
        wheel.selection_set(index)
        wheel.activate(index)
        wheel.see(index)
        return "break"

    def _confirm(self) -> None:
        if self.touched:
            self.callback(clock_time(
                self.indices["hour"], self.indices["minute"]))
        else:
            self.callback(None)
        self.window.destroy()

    def _clear(self) -> None:
        self.callback(None)
        self.window.destroy()


class MemoManager:
    def __init__(self, parent, router):
        self.parent = parent
        self.router = router
        self.memos = router.memos
        self.schedules = router.schedules
        self.window = ctk.CTkToplevel(parent)
        self.window.title("备忘录与日程")
        self.window.geometry("820x650")
        self.window.minsize(720, 560)
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.group_var = ctk.StringVar(value="备忘")
        self.input_group_var = ctk.StringVar(value="备忘")
        self.status_var = ctk.StringVar()
        self.when_text_var = ctk.StringVar(value="选择日期 → 时间（可跳过）")
        self.editor_title_var = ctk.StringVar(value="输入备忘或日程")
        self.submit_text_var = ctk.StringVar(value="智能解析并添加")
        self.selected_date = None
        self.selected_time = None
        self._editing_kind = ""
        self._editing_record = None
        self._editing_due_touched = False
        self._build()
        self.refresh()

    def exists(self) -> bool:
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False

    def show(self) -> None:
        if not self.exists():
            return
        self.refresh()
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def close(self) -> None:
        try:
            self.window.destroy()
        except tk.TclError:
            pass

    def _build(self) -> None:
        top = ctk.CTkFrame(self.window)
        top.pack(fill="x", padx=10, pady=(10, 4))
        top.grid_columnconfigure(7, weight=1)
        ctk.CTkLabel(
            top, text="备忘与日程", font=("Microsoft YaHei UI", 17, "bold")).grid(
            row=0, column=0, sticky="w", padx=(10, 8), pady=7)
        ctk.CTkLabel(top, text="查看").grid(
            row=0, column=1, padx=(2, 3), pady=7)
        self.group_picker = GroupPicker(
            top, self.group_var, ["备忘"],
            command=lambda _value: self.refresh(),
            on_create=self._create_group_inline,
            on_delete=self._delete_group_named,
            protected={"日程", "历史日程", "备忘"}, width=135)
        self.group_picker.grid(row=0, column=2, sticky="w", padx=3, pady=6)
        ctk.CTkButton(
            top, text="待办日程", width=82,
            command=lambda: self._show_schedule(False)).grid(
                row=0, column=3, padx=3, pady=6)
        ctk.CTkButton(
            top, text="历史日程", width=82,
            command=lambda: self._show_schedule(True)).grid(
                row=0, column=4, padx=3, pady=6)
        ctk.CTkLabel(top, text="保存到").grid(
            row=0, column=5, padx=(8, 3), pady=7)
        self.input_group_picker = GroupPicker(
            top, self.input_group_var, ["备忘"],
            on_create=self._create_group_inline,
            on_delete=self._delete_group_named,
            protected={"备忘"}, width=125)
        self.input_group_picker.grid(row=0, column=6, sticky="w", padx=(3, 10), pady=6)
        ctk.CTkLabel(
            top, textvariable=self.status_var, text_color="#7f8ba8",
            anchor="w", justify="left").grid(
                row=1, column=0, columnspan=7, sticky="ew", padx=10, pady=(0, 5))

        editor = ctk.CTkFrame(self.window)
        editor.pack(fill="x", padx=10, pady=4)
        editor.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            editor, textvariable=self.editor_title_var,
            font=("Microsoft YaHei UI", 14, "bold")).grid(
            row=0, column=0, columnspan=6, sticky="w", padx=10, pady=(7, 2))
        self.text_box = ctk.CTkTextbox(editor, height=58, wrap="word")
        self.text_box.grid(
            row=1, column=0, columnspan=6, sticky="ew", padx=10, pady=3)
        self.text_box.insert(
            "1.0", "例如：周五下午提醒我交周报；或输入一条普通备忘")
        self.text_box.bind("<FocusIn>", self._clear_example_once)
        ctk.CTkLabel(editor, text="日期 / 时间（可选）").grid(
            row=2, column=0, sticky="e", padx=(10, 3), pady=4)
        self.when_button = ctk.CTkButton(
            editor, textvariable=self.when_text_var, width=310,
            fg_color="#596176", command=self._open_calendar)
        self.when_button.grid(
            row=2, column=1, columnspan=3, sticky="w", padx=3, pady=4)
        self.cancel_edit_button = ctk.CTkButton(
            editor, text="取消编辑", width=92, fg_color="#727a8e",
            command=self._cancel_edit)
        self.cancel_edit_button.grid(
            row=2, column=4, sticky="e", padx=(4, 2), pady=4)
        self.cancel_edit_button.grid_remove()
        self.submit_button = ctk.CTkButton(
            editor, textvariable=self.submit_text_var, width=132,
            command=self._submit_text)
        self.submit_button.grid(
            row=2, column=4, columnspan=2, sticky="e", padx=10, pady=4)
        ctk.CTkLabel(
            editor,
            text="选日期后自动进入时间；时间不操作直接确定即跳过。文字仍会自动提取，只有日期时默认08:00。",
            text_color="#7f8ba8", anchor="w").grid(
                row=3, column=0, columnspan=6, sticky="w", padx=10, pady=(0, 6))

        self.list_frame = ctk.CTkScrollableFrame(self.window, label_text="内容")
        self.list_frame.pack(fill="both", expand=True, padx=10, pady=(4, 10))

    def _display_groups(self) -> list[str]:
        memo_groups = list(self.memos.groups(include_schedule=False))
        return ["日程", "历史日程", *memo_groups]

    def _show_schedule(self, history: bool) -> None:
        self.group_var.set("历史日程" if history else "日程")
        self.refresh()

    def refresh(self) -> None:
        if not self.exists():
            return
        groups = self._display_groups()
        current = self.group_var.get()
        if current not in groups:
            current = "备忘"
            self.group_var.set(current)
        self.group_picker.set_values(groups)
        memo_groups = list(self.memos.groups(include_schedule=False))
        self.input_group_picker.set_values(memo_groups)
        if self.input_group_var.get() not in memo_groups:
            self.input_group_var.set("备忘")
        for child in self.list_frame.winfo_children():
            child.destroy()
        if current == "日程":
            records = self.schedules.active(300)
            self._render_schedules(records, history=False)
        elif current == "历史日程":
            records = self.schedules.history(300)
            self._render_schedules(records, history=True)
        else:
            self._render_memos(self.memos.items(current, 300))

    def _clear_example_once(self, _event=None) -> None:
        example = "例如：周五下午提醒我交周报；或输入一条普通备忘"
        if self.text_box.get("1.0", "end-1c").strip() == example:
            self.text_box.delete("1.0", "end")

    def _open_calendar(self) -> None:
        CalendarPopup(self.window, self.selected_date, self._set_selected_date)

    def _set_selected_date(self, value) -> None:
        previous_date = self.selected_date
        previous_time = self.selected_time
        self.selected_date = value
        # A new date starts a fresh time choice. The popup is opened only after
        # the calendar callback returns so the two modal windows never overlap.
        if self._editing_kind == "schedule":
            self.selected_time = previous_time
            if value != previous_date:
                self._editing_due_touched = True
        else:
            self.selected_time = None
        self._sync_when_text()
        self._sync_edit_submit_label()
        if value is not None:
            self.window.after(120, self._open_time_wheels)

    def _open_time_wheels(self) -> None:
        previous = self.selected_time

        def apply_time(value) -> None:
            # An existing schedule must never lose its clock merely because
            # the user opened the wheel and confirmed without touching it.
            if self._editing_kind == "schedule" and value is None:
                self.selected_time = previous
                self._sync_when_text()
                return
            self._set_selected_time(value)

        TimeWheelPopup(self.window, self.selected_time, apply_time)

    def _set_selected_time(self, value) -> None:
        if self._editing_kind == "schedule" and value != self.selected_time:
            self._editing_due_touched = True
        self.selected_time = value
        self._sync_when_text()
        self._sync_edit_submit_label()

    def _sync_when_text(self) -> None:
        if self.selected_date is None:
            text = "选择日期 → 时间（可跳过）"
        elif self.selected_time is None:
            text = f"{self.selected_date:%Y-%m-%d} · 未选时间"
        else:
            text = f"{self.selected_date:%Y-%m-%d} · {self.selected_time:%H:%M}"
        self.when_text_var.set(text)

    def _submit_text(self) -> None:
        source = self.text_box.get("1.0", "end-1c").strip()
        if source.startswith("例如："):
            source = ""
        if self._editing_kind:
            self._save_edit(source)
            return
        result = self.router.add_text_record(
            source, self.input_group_var.get(),
            self.selected_date, self.selected_time)
        self.status_var.set(result.text)
        if result.action in {"memo_created", "schedule_created"}:
            self.text_box.delete("1.0", "end")
            self._set_selected_date(None)
            self._set_selected_time(None)
            payload = getattr(result, "payload", None)
            if result.action == "schedule_created":
                self.group_var.set("日程")
            elif payload is not None:
                self.group_var.set(getattr(payload, "group_name", "备忘"))
        self.refresh()

    def _sync_edit_submit_label(self) -> None:
        record = self._editing_record
        if (self._editing_kind == "schedule" and record is not None
                and getattr(record, "status", "active") == "fired"
                and self._editing_due_touched):
            self.submit_text_var.set("保存并恢复待办")
        elif self._editing_kind:
            self.submit_text_var.set("保存修改")
        else:
            self.submit_text_var.set("智能解析并添加")

    def _enter_edit_mode(self, kind: str, record) -> None:
        self._editing_kind = kind
        self._editing_record = record
        self._editing_due_touched = False
        self.text_box.delete("1.0", "end")
        if kind == "memo":
            self.editor_title_var.set("编辑备忘")
            self.text_box.insert("1.0", record.content)
            self.input_group_var.set(record.group_name)
            self.selected_date = None
            self.selected_time = None
            self.when_button.configure(state="disabled")
            self.input_group_picker.button.configure(state="normal")
            self.status_var.set("正在编辑原备忘；保存后不会新增重复记录。")
        else:
            history = getattr(record, "status", "active") == "fired"
            self.editor_title_var.set("编辑历史日程" if history else "编辑待办日程")
            self.text_box.insert("1.0", record.title)
            due = record.due_datetime
            self.selected_date = due.date()
            self.selected_time = due.time().replace(second=0, microsecond=0)
            self.when_button.configure(state="normal")
            self.input_group_picker.button.configure(state="disabled")
            self.status_var.set(
                "可修改内容、日期和时间；历史日程改为未来时间后会恢复待办。"
                if history else "正在编辑原日程；保存后不会新增重复记录。")
        self._sync_when_text()
        self._sync_edit_submit_label()
        self.submit_button.grid_configure(
            row=2, column=5, columnspan=1, sticky="e", padx=(2, 10), pady=4)
        self.cancel_edit_button.grid()
        self.text_box.focus_set()

    def _edit_memo(self, record) -> None:
        self._enter_edit_mode("memo", record)

    def _edit_schedule(self, record) -> None:
        self._enter_edit_mode("schedule", record)

    def _cancel_edit(self, *, clear_status: bool = False) -> None:
        self._editing_kind = ""
        self._editing_record = None
        self._editing_due_touched = False
        self.editor_title_var.set("输入备忘或日程")
        self.submit_text_var.set("智能解析并添加")
        self.submit_button.grid_configure(
            row=2, column=4, columnspan=2, sticky="e", padx=10, pady=4)
        self.cancel_edit_button.grid_remove()
        self.when_button.configure(state="normal")
        self.input_group_picker.button.configure(state="normal")
        self.text_box.delete("1.0", "end")
        self.selected_date = None
        self.selected_time = None
        self._sync_when_text()
        if clear_status:
            self.status_var.set("")

    def _save_edit(self, source: str) -> None:
        record = self._editing_record
        if record is None:
            self._cancel_edit()
            self.status_var.set("原记录已不存在，请刷新后重试。")
            return
        if not source:
            self.status_var.set("内容不能为空。")
            return
        if self._editing_kind == "memo":
            try:
                updated = self.memos.update(
                    record.memo_id, source, self.input_group_var.get())
            except ValueError:
                updated = None
            if updated is None:
                self.status_var.set("备忘修改失败，原记录可能已被删除。")
                return
            target_group = updated.group_name
            self._cancel_edit()
            self.group_var.set(target_group)
            self.status_var.set("备忘已保存修改。")
            self.refresh()
            return

        if self.selected_date is None or self.selected_time is None:
            self.status_var.set("日程必须保留有效的日期和时间。")
            return
        due = datetime.combine(self.selected_date, self.selected_time)
        history = getattr(record, "status", "active") == "fired"
        if self._editing_due_touched and due <= datetime.now():
            self.status_var.set("修改后的提醒时间必须是未来时间。")
            return
        try:
            updated = self.schedules.update(
                record.schedule_id, source,
                due=due if self._editing_due_touched else None,
                source_text=source,
                reactivate=history and self._editing_due_touched)
        except (TypeError, ValueError):
            updated = None
        if updated is None:
            self.status_var.set("日程修改失败，原记录可能已被删除。")
            return
        reactivated = history and self._editing_due_touched
        self._cancel_edit()
        self.group_var.set("日程" if reactivated else (
            "历史日程" if history else "日程"))
        self.status_var.set(
            "历史日程已修改并恢复为待办。" if reactivated else "日程已保存修改。")
        self.refresh()

    def _empty(self, text: str) -> None:
        ctk.CTkLabel(self.list_frame, text=text, text_color="#7f8ba8").pack(
            anchor="w", padx=10, pady=16)

    def _render_schedules(self, records, history: bool) -> None:
        if not records:
            self._empty("暂无历史日程。" if history else "暂无待办日程。")
            return
        for record in records:
            row = ctk.CTkFrame(self.list_frame)
            row.pack(fill="x", padx=4, pady=4)
            when = format_schedule_time(record.due_datetime, datetime.now())
            status = "已执行" if history else "待提醒"
            ctk.CTkLabel(
                row, text=f"{when}  ·  {record.title}\n{status}",
                anchor="w", justify="left", wraplength=520).pack(
                side="left", fill="x", expand=True, padx=10, pady=8)
            ctk.CTkButton(
                row, text="删除", width=62, fg_color="#b44b4b",
                command=lambda item=record: self._delete_schedule(item)).pack(
                side="right", padx=8, pady=8)
            ctk.CTkButton(
                row, text="编辑", width=62,
                command=lambda item=record: self._edit_schedule(item)).pack(
                side="right", padx=(3, 0), pady=8)

    def _render_memos(self, records) -> None:
        if not records:
            self._empty("这个分组还没有备忘。")
            return
        move_groups = list(self.memos.groups(include_schedule=False))
        for record in records:
            row = ctk.CTkFrame(self.list_frame)
            row.pack(fill="x", padx=4, pady=4)
            ctk.CTkLabel(
                row, text=record.content, anchor="w", justify="left",
                wraplength=430).pack(side="left", fill="x", expand=True, padx=10, pady=8)
            target = ctk.StringVar(value=record.group_name)
            ctk.CTkOptionMenu(
                row, variable=target, values=move_groups, width=105).pack(
                side="left", padx=3, pady=8)
            ctk.CTkButton(
                row, text="移动", width=56,
                command=lambda item=record, choice=target:
                self._move_memo(item.memo_id, choice.get())).pack(
                side="left", padx=3, pady=8)
            ctk.CTkButton(
                row, text="编辑", width=56,
                command=lambda item=record: self._edit_memo(item)).pack(
                side="left", padx=3, pady=8)
            ctk.CTkButton(
                row, text="删除", width=56, fg_color="#b44b4b",
                command=lambda item=record: self._delete_memo(item)).pack(
                side="left", padx=(3, 8), pady=8)

    def _create_group_inline(self, value: str):
        clean = self.memos.normalize_group(value)
        if not clean or clean == "日程":
            self.status_var.set("请输入有效分组名称。")
            return None
        created, _message = self.memos.add_group(clean)
        if clean not in self.memos.groups(include_schedule=False):
            self.status_var.set("该名称不能用作备忘分组。")
            return None
        self.status_var.set("分组已创建。" if created else "分组已存在或不可创建。")
        self.refresh()
        return clean

    def _delete_group_named(self, name: str) -> None:
        if name in {"日程", "历史日程", "备忘"}:
            self.status_var.set("该分组不能删除。")
            return
        if not messagebox.askyesno(
                "删除分组", f"删除“{name}”分组？其中内容会移到“备忘”。",
                parent=self.window):
            return
        deleted, moved = self.memos.delete_group(name)
        self.status_var.set(
            f"分组已删除，{moved}条内容已移到备忘。" if deleted else "分组删除失败。")
        if self.group_var.get() == name:
            self.group_var.set("备忘")
        if self.input_group_var.get() == name:
            self.input_group_var.set("备忘")
        self.refresh()

    def _move_memo(self, memo_id: int, group: str) -> None:
        self.memos.move(memo_id, group)
        self.status_var.set(f"已移动到“{group}”。")
        self.refresh()

    def _delete_memo(self, record) -> None:
        if not messagebox.askyesno(
                "删除备忘", f"确定删除这条备忘？\n\n{record.content[:120]}",
                parent=self.window):
            return
        self.memos.delete(memo_id=record.memo_id)
        self.status_var.set("备忘已删除。")
        self.refresh()

    def _delete_schedule(self, record) -> None:
        if not messagebox.askyesno(
                "删除日程", f"确定删除日程“{record.title}”？",
                parent=self.window):
            return
        self.schedules.delete_permanent(record.schedule_id)
        self.status_var.set("日程已删除。")
        self.refresh()
