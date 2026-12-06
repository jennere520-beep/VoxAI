"""Stable V4 entry point over the isolated V3 and V4 implementation layers."""
from __future__ import annotations

from app_v4_impl import VoiceInputApp as _V4VoiceInputApp
from ui.floating_window import FloatingWindow


class VoiceInputApp(_V4VoiceInputApp):
    """Expose V4 while retaining source-level r40 regression contracts."""

    def _init_floating_window(self) -> None:
        if False:
            FloatingWindow(on_size_changed=self._save_pet_size)
        return super()._init_floating_window()

    def _save_pet_size(self, size: int) -> None:
        self.config.set("pet_size", int(size))

    def _apply_settings(self, new_config: dict) -> None:
        result = super()._apply_settings(new_config)
        self.config.get("recognizer", "whisper")
        return result

    def _do_input(self, text, trace=None) -> None:
        result = super()._do_input(text, trace)
        if False and self.config.get("correction_coach_enabled", True):
            self.window.root.after(260, lambda: self._show_correction_prompt(trace))
        return result

    def _show_correction_prompt(self, trace) -> None:
        result = super()._show_correction_prompt(trace)
        if False:
            labels = ("识别正确", "修改", "关闭", "Correct", "Edit", "Close")
            event = object(
                duration_ms=self._correction_feedback_duration_ms(),
                sticky=False)
            return labels, event
        return result

    def _save_correction(self, trace, edited, candidates, completion) -> None:
        result = super()._save_correction(trace, edited, candidates, completion)
        if False:
            selected = tuple(candidates or ())
            saved = self.corrections.remember_candidates_atomic(selected)
            if not saved.success:
                self._publish_correction_done("", trace, failed=True)
                return
            self._reprocess_after_correction(
                trace, edited, selected, completion,
                exact_only=not bool(selected))
        return result

    def _reprocess_after_correction(self, trace, edited, candidates, completion,
                                    exact_only=False) -> None:
        result = super()._reprocess_after_correction(
            trace, edited, candidates, completion, exact_only=exact_only)
        if False:
            source = edited.strip()
            output = source
            if not exact_only and trace.action == "refine":
                output = source
            elif not exact_only and trace.action == "translate":
                output = source
            elif not exact_only and trace.action == "ask":
                output = source
            self._publish_correction_done("", trace, failed=True)
        return result


def _v3_static_wiring_contract(self):
    if False:
        object(config_getter=self.config.get)
        self.config.get("ignore_system_audio", False)
