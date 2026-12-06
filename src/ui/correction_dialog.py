"""Edit the recognized source, analyze reusable points, then save and replace."""
from __future__ import annotations

import tkinter as tk
from typing import Callable, List, Optional, Tuple

import customtkinter as ctk

from core.correction_memory import CorrectionCandidate, CorrectionLearner, CorrectionTrace
from ui import theme
from utils.monitors import center_child
from utils.i18n import bilingual as bi


def _l(zh: str, en: str) -> str:
    return bi(zh, en)


class CorrectionDialog:
    def __init__(self, parent, trace: CorrectionTrace,
                 on_save: Callable[[str, List[CorrectionCandidate], Callable], None],
                 on_close: Callable[[], None] = None):
        self.trace = trace
        self.on_save = on_save
        self.on_close = on_close
        self._rows = []
        self._analyzed_text: Optional[str] = None
        self._saving = False
        self._memory_committed = False
        self._retry_action: Optional[Tuple[str, Callable]] = None

        self.window = ctk.CTkToplevel(parent)
        self.window.title(_l("修改识别源并学习", "Edit Recognized Text and Learn"))
        self.window.geometry("720x650")
        self.window.transient(parent)
        self.window.grab_set()
        theme.restyle(self.window)
        self.window.protocol("WM_DELETE_WINDOW", self._close)

        ctk.CTkLabel(
            self.window,
            text=_l("只修改识别有误的词或短语；整理/翻译结果不会进入记忆。", "Edit only misrecognized words or phrases; refined/translated output is not learned."),
            text_color=theme.current("TEXT_MUTED"),
        ).pack(anchor="w", padx=18, pady=(16, 6))
        ctk.CTkLabel(self.window, text=_l("识别源文本", "Recognized source text")).pack(anchor="w", padx=18)
        self.source = ctk.CTkTextbox(self.window, height=155)
        self.source.pack(fill=tk.X, padx=18, pady=(4, 12))
        self.source.insert("1.0", trace.corrected_transcript)
        self.source.bind("<<Modified>>", self._on_source_modified, add="+")
        try:
            self.source._textbox.edit_modified(False)
        except Exception:
            pass

        ctk.CTkLabel(
            self.window, text=_l("本次最终输出（只读参考）", "Current final output (read-only)")
        ).pack(anchor="w", padx=18)
        self.final = ctk.CTkTextbox(self.window, height=95)
        self.final.pack(fill=tk.X, padx=18, pady=(4, 12))
        self.final.insert("1.0", trace.final_output)
        self.final.configure(state="disabled")

        row = ctk.CTkFrame(self.window, fg_color="transparent")
        row.pack(fill=tk.X, padx=18)
        self.analyze_button = ctk.CTkButton(
            row, text=_l("分析修改点", "Analyze changes"), command=self._analyze,
            fg_color=theme.current("ACCENT_INDIGO"),
            hover_color=theme.current("ACCENT_PURPLE"),
        )
        self.analyze_button.pack(side=tk.LEFT)
        self.summary = ctk.CTkLabel(
            row, text="", text_color=theme.current("TEXT_MUTED"))
        self.summary.pack(side=tk.LEFT, padx=12)

        # 底部按钮与状态行先以 side=BOTTOM 占位（pack 顺序保证永不被挤出可视区），
        # 候选列表最后填充剩余空间——修复高 DPI 下内容超高按钮被挤出窗口的问题
        buttons = ctk.CTkFrame(self.window, fg_color="transparent")
        buttons.pack(side=tk.BOTTOM, fill=tk.X, padx=18, pady=(0, 14))
        self.cancel_button = ctk.CTkButton(
            buttons, text=_l("取消", "Cancel"), fg_color=theme.current("BG_CARD_LIGHT"),
            hover_color=theme.current("BORDER"),
            text_color=theme.current("TEXT_MUTED"), command=self._close)
        self.cancel_button.pack(side=tk.RIGHT, padx=4)
        self.save_button = ctk.CTkButton(
            buttons, text=_l("修改并学习", "Apply and learn"), state="disabled",
            fg_color=theme.current("ACCENT_INDIGO"),
            hover_color=theme.current("ACCENT_PURPLE"),
            command=self._begin_save)
        self.save_button.pack(side=tk.RIGHT, padx=4)
        self.only_button = ctk.CTkButton(
            buttons, text=_l("仅修改本次（不学习）", "Apply once without learning"),
            fg_color=theme.current("BG_CARD_LIGHT"),
            hover_color=theme.current("ACCENT_BLUE"),
            text_color=theme.current("TEXT_MAIN"),
            command=self._begin_modify_only)
        # Always available: applying an exact edit must not depend on whether
        # the learner found a reusable local phrase or whether analysis was run.
        self.only_button.pack(side=tk.RIGHT, padx=4)
        self.operation_status = ctk.CTkLabel(
            self.window, text="", anchor="w",
            text_color=theme.current("TEXT_MUTED"))
        self.operation_status.pack(side=tk.BOTTOM, fill=tk.X, padx=20, pady=(0, 6))

        self.candidate_frame = ctk.CTkScrollableFrame(self.window, height=145)
        self.candidate_frame.pack(fill=tk.BOTH, expand=True, padx=18, pady=10)
        self._show_candidate_hint(_l("请先修改识别源文字，然后点击“分析修改点”。", "Edit the recognized text, then click Analyze changes."))

        center_child(self.window, parent, 720, 650)
        # 打开即置顶聚焦；并钳制进当前可见显示器——CTk 缩放后逻辑尺寸≠物理尺寸，
        # 且父窗/旧坐标所在显示器可能已断开（弹窗"消失"的根因）
        try:
            from utils.monitors import clamp_rect_visible
            self.window.update_idletasks()
            _w, _h = self.window.winfo_width(), self.window.winfo_height()
            _x, _y = clamp_rect_visible(
                self.window.winfo_x(), self.window.winfo_y(), _w, _h)
            if (_x, _y) != (self.window.winfo_x(), self.window.winfo_y()):
                self.window.wm_geometry(f"+{_x}+{_y}")
            self.window.deiconify()
            self.window.lift()
            self.window.attributes("-topmost", True)
            self.window.after_idle(
                lambda: self.window.attributes("-topmost", False))
            self.window.focus_force()
        except Exception:
            pass

    def _show_candidate_hint(self, text: str) -> None:
        for child in self.candidate_frame.winfo_children():
            child.destroy()
        ctk.CTkLabel(
            self.candidate_frame, text=text,
            text_color=theme.current("TEXT_MUTED"),
            wraplength=620, justify="left",
        ).pack(pady=20, padx=12)

    def _on_source_modified(self, _event=None) -> None:
        try:
            modified = bool(self.source._textbox.edit_modified())
            self.source._textbox.edit_modified(False)
        except Exception:
            modified = True
        if not modified or self._saving:
            return
        if self._analyzed_text is not None or self._rows:
            self._analyzed_text = None
            self._rows.clear()
            self.summary.configure(text=_l("文字已变化，请重新分析修改点", "Text changed; analyze the changes again"))
            self._show_candidate_hint(_l("分析结果已失效，请重新点击“分析修改点”。", "The analysis is stale; click Analyze changes again."))
        self.save_button.configure(
            state="disabled", text=_l("修改并学习", "Apply and learn"), command=self._begin_save)
        self.only_button.pack(side=tk.RIGHT, padx=4)
        self.only_button.configure(state="normal")
        self.operation_status.configure(text="")

    def _analyze(self) -> None:
        if self._saving or self._memory_committed:
            return
        for child in self.candidate_frame.winfo_children():
            child.destroy()
        self._rows.clear()
        edited = self.source.get("1.0", "end-1c")
        if not edited.strip():
            self._analyzed_text = None
            self.summary.configure(text=_l("识别源文字不能为空", "Recognized text cannot be empty"))
            self._show_candidate_hint(_l("请输入需要修正的识别源文字。", "Enter the recognized text that needs correction."))
            self.save_button.configure(state="disabled")
            return
        self._analyzed_text = edited
        candidates = CorrectionLearner.extract(
            self.trace.corrected_transcript, edited, self.trace.scene)
        for candidate in candidates:
            var = tk.BooleanVar(value=True)
            text = f"{candidate.wrong}  →  {candidate.corrected}"
            checkbox = ctk.CTkCheckBox(
                self.candidate_frame, text=text, variable=var,
                command=self._update_save_state)
            checkbox.pack(anchor="w", padx=8, pady=5)
            self._rows.append((var, candidate))
        self.summary.configure(
            text=_l(f"找到 {len(candidates)} 个可独立复用的局部修改点", f"Found {len(candidates)} reusable local correction(s)"))
        changed = edited != self.trace.corrected_transcript
        if candidates:
            self.only_button.pack(side=tk.RIGHT, padx=4)
            self._update_save_state()
            self.operation_status.configure(
                text=_l("请确认需要学习的修改点，然后点击“修改并学习”。", "Confirm the changes to learn, then click Apply and learn."),
                text_color=theme.current("TEXT_MUTED"))
        elif changed:
            self.save_button.configure(state="disabled")
            self.only_button.pack(side=tk.RIGHT, padx=4)
            self._show_candidate_hint(
                _l("未发现可复用的词语或短语修改点；可仅修正本次输入，但不会写入纠错记忆。", "No reusable word or phrase correction was found. You can apply this edit once without learning it."))
            self.operation_status.configure(
                text=_l("没有可学习的局部规则。", "No reusable correction rule was found."),
                text_color=theme.current("WARNING"))
        else:
            self.save_button.configure(state="disabled")
            self.only_button.pack_forget()
            self._show_candidate_hint(_l("文字没有发生修改。", "The text has not changed."))

    def _update_save_state(self) -> None:
        current = self.source.get("1.0", "end-1c")
        valid_snapshot = current == self._analyzed_text
        selected = any(var.get() for var, _candidate in self._rows)
        state = "normal" if valid_snapshot and selected else "disabled"
        self.save_button.configure(state=state)
        if valid_snapshot and not selected:
            self.operation_status.configure(
                text=_l("请至少勾选一个需要学习的修改点。", "Select at least one change to learn."),
                text_color=theme.current("WARNING"))

    def _set_busy(self, text: str) -> None:
        self._saving = True
        self.source.configure(state="disabled")
        self.analyze_button.configure(state="disabled")
        self.save_button.configure(state="disabled", text=text)
        self.only_button.configure(state="disabled")
        self.cancel_button.configure(state="disabled")
        self.operation_status.configure(
            text=text + "…", text_color=theme.current("ACCENT_BLUE"))

    def _hide_for_target_replacement(self) -> None:
        """Release the modal dialog so the original external editor can regain focus."""
        try:
            self.window.grab_release()
        except Exception:
            pass
        try:
            self.window.withdraw()
        except Exception:
            pass

    def _restore_after_target_replacement_failure(self) -> None:
        """Bring the editor back only when deletion/re-input could not complete."""
        try:
            self.window.deiconify()
            self.window.lift()
            self.window.attributes("-topmost", True)
            self.window.after_idle(
                lambda: self.window.attributes("-topmost", False))
            self.window.grab_set()
            self.window.focus_force()
        except Exception:
            pass
    def _begin_save(self) -> None:
        self._begin_operation(learn=True)

    def _begin_modify_only(self) -> None:
        self._begin_operation(learn=False)

    def _begin_operation(self, *, learn: bool) -> None:
        if self._saving:
            return
        edited = self.source.get("1.0", "end-1c")
        if learn and edited != self._analyzed_text:
            self.operation_status.configure(
                text=_l("文字已变化，请重新点击“分析修改点”。", "Text changed; click Analyze changes again."),
                text_color=theme.current("WARNING"))
            return
        if edited == self.trace.corrected_transcript:
            self.operation_status.configure(
                text=_l("文字没有发生修改。", "The text has not changed."),
                text_color=theme.current("WARNING"))
            return
        chosen = ([candidate for var, candidate in self._rows if var.get()]
                  if learn else [])
        if learn and not chosen:
            self.operation_status.configure(
                text=_l("请至少勾选一个需要学习的修改点。", "Select at least one change to learn."),
                text_color=theme.current("WARNING"))
            return
        self._set_busy(_l("正在保存并修改", "Saving and applying"))
        self._hide_for_target_replacement()
        try:
            self.on_save(edited, chosen, self._operation_complete)
        except Exception as exc:
            self._operation_complete(False, f"{_l('操作启动失败', 'Failed to start operation')}: {exc}")

    def _operation_complete(self, success: bool, message: str,
                            retry: Optional[Tuple[str, Callable]] = None) -> None:
        if success:
            self._saving = False
            self._close(force=True)
            return
        self._saving = False
        self._restore_after_target_replacement_failure()
        self.operation_status.configure(
            text=message, text_color=theme.current("DANGER"))
        self.cancel_button.configure(state="normal")
        if retry is not None:
            self._memory_committed = True
            self._retry_action = retry
            label, _callback = retry
            self.save_button.configure(
                state="normal", text=label, command=self._begin_retry)
            self.only_button.pack_forget()
            return
        self.source.configure(state="normal")
        self.analyze_button.configure(state="normal")
        self.only_button.configure(state="normal")
        self.save_button.configure(
            text=_l("修改并学习", "Apply and learn"), command=self._begin_save)
        self._update_save_state()

    def _begin_retry(self) -> None:
        if self._saving or not self._retry_action:
            return
        label, callback = self._retry_action
        self._set_busy(label)
        self._hide_for_target_replacement()
        try:
            callback(self._operation_complete)
        except Exception as exc:
            self._operation_complete(
                False, f"{_l('重试失败', 'Retry failed')}: {exc}", self._retry_action)

    def _close(self, force: bool = False) -> None:
        if getattr(self, "_closed", False):
            return
        if self._saving and not force:
            self.operation_status.configure(
                text=_l("正在保存并修改，请稍候…", "Saving and applying; please wait..."),
                text_color=theme.current("ACCENT_BLUE"))
            return
        self._closed = True
        try:
            self.window.grab_release()
        except Exception:
            pass
        self.window.destroy()
        if self.on_close:
            self.on_close()
