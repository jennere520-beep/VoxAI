"""Hands-free voice follow-up for ambiguous application launch choices.

This layer sits above the unchanged V4 public implementation.  It only owns
the short candidate-selection recording lifecycle; ordinary dictation,
WeChat injection, correction bubbles and standard recording keep their prior
paths.
"""
from __future__ import annotations

import time

from app_public_impl import VoiceInputApp as _V4VoiceInputApp
from core.candidate_voice_listener import (
    CandidateVoiceSession, PROCESS, TIMEOUT)
from ui.feedback import FeedbackAction, FeedbackEvent
from utils import sound


class VoiceInputApp(_V4VoiceInputApp):
    CANDIDATE_LISTEN_TIMEOUT_SECONDS = 15.0
    CANDIDATE_LISTEN_POLL_MS = 100

    def __init__(self):
        self._candidate_voice_session = CandidateVoiceSession(
            no_speech_timeout=self.CANDIDATE_LISTEN_TIMEOUT_SECONDS)
        self._candidate_voice_after = None
        self._candidate_voice_generation = 0
        self._candidate_voice_prompt = ""
        self._candidate_voice_starting = False
        self._candidate_choice_visible = False
        self._schedule_voice_session = CandidateVoiceSession(
            no_speech_timeout=self.CANDIDATE_LISTEN_TIMEOUT_SECONDS)
        self._schedule_voice_after = None
        self._schedule_voice_generation = 0
        self._schedule_voice_prompt = ""
        self._schedule_voice_visible = False
        # A short VAD may hear a click/background burst and enter recognition,
        # while the full-recording silence gate later rejects the audio.  Keep
        # the follow-up draft alive until a real result reaches _deliver_result;
        # otherwise finalize it with the same safe policy as a 15-second timeout.
        self._schedule_voice_processing = False
        self._schedule_voice_result_delivered = False
        super().__init__()

    @staticmethod
    def _multi_choice_decision(local):
        if local is None or getattr(local, "action", "") != "app_confirm":
            return None
        decision = getattr(local, "payload", None)
        choices = tuple(getattr(decision, "choices", ()) or ())
        # A single sensitive/system candidate is also a confirmation and must
        # expose Confirm/Cancel buttons instead of requiring speech only.
        return decision if choices else None

    @staticmethod
    def _choice_signature(choices) -> tuple:
        result = []
        for item in tuple(choices or ()):
            entry = getattr(item, "entry", None)
            result.append((
                str(getattr(entry, "name", "")),
                str(getattr(entry, "target", ""))))
        return tuple(result)

    def _update_status(self, text: str) -> None:
        if (self._candidate_voice_starting and
                str(text).startswith("正在录音")):
            self.logger.info(text)
            self._ui_dispatch(lambda value=text: self.window.set_status(value))
            return
        return super()._update_status(text)

    def _deliver_result(self, processed_text, ambiguities, answered, mode,
                        trace=None):
        """Offer hands-free follow-up listening for ambiguous app choices."""
        self._mark_schedule_followup_result_received()
        local = getattr(self, "_last_local_command_result", None)
        decision = self._multi_choice_decision(local) if mode == "ask" else None
        if decision is None:
            return super()._deliver_result(
                processed_text, ambiguities, answered, mode, trace)
        display_text = (
            f"{processed_text}\n\n"
            "[正在听] 已自动开启语音选择，15秒无声音自动关闭。")
        self._last_local_command_result = None

        def present():
            self.window.set_result(display_text, [])
            self.window.set_status(display_text)

        self._ui_dispatch(present)
        if processed_text and (not self._history or self._history[0] != processed_text):
            self._history.appendleft(processed_text)
        self._last_correction_trace = trace
        self.logger.info(display_text)
        self._react_floating("celebrate_ask")
        def begin_listening(choice=decision, prompt=display_text):
            # Prepare first so the confirmation buttons are visible in the
            # same frame as the question.  TTS only delays microphone start.
            starter = self._queue_candidate_voice_listen(
                choice, prompt, defer_start=True)
            announce_then = getattr(self, "_announce_followup_then", None)
            if callable(announce_then):
                announce_then(processed_text, starter)
            else:
                starter()

        self._ui_dispatch(begin_listening)
        return None

    def _cancel_candidate_voice_callback(self) -> None:
        job = getattr(self, "_candidate_voice_after", None)
        self._candidate_voice_after = None
        if job:
            try:
                self.window.root.after_cancel(job)
            except Exception:
                pass

    def _end_candidate_voice_session(self) -> None:
        self._candidate_voice_session.cancel()
        self._cancel_candidate_voice_callback()
        if self._candidate_choice_visible and self._feedback:
            try:
                self._feedback.dismiss()
            except Exception:
                pass
        self._candidate_choice_visible = False

    def _schedule_candidate_voice_callback(self, delay_ms: int, callback) -> None:
        self._cancel_candidate_voice_callback()
        try:
            self._candidate_voice_after = self.window.root.after(
                int(delay_ms), callback)
        except Exception:
            self._candidate_voice_after = None

    def _publish_candidate_choice_feedback(self, prompt: str,
                                           generation: int) -> None:
        if not self._feedback:
            return
        self._feedback.publish(FeedbackEvent(
            event_id=f"app-choice-{generation}", kind="recording",
            text=prompt, duration_ms=15000, sticky=True,
            actions=self._candidate_choice_actions()), force=True)
        self._candidate_choice_visible = True

    def _queue_candidate_voice_listen(self, decision, prompt: str,
                                      defer_start: bool = False):
        self._end_schedule_voice_session()
        self._end_candidate_voice_session()
        self._candidate_voice_generation += 1
        generation = self._candidate_voice_generation
        signature = self._choice_signature(decision.choices)
        self._candidate_voice_prompt = prompt
        self._publish_candidate_choice_feedback(prompt, generation)

        def start_prepared() -> None:
            if generation != self._candidate_voice_generation:
                return
            self._schedule_candidate_voice_callback(
                180, lambda: self._start_candidate_voice_listen(
                    generation, signature, 0))

        if not defer_start:
            start_prepared()
        return start_prepared

    def _pending_choices_match(self, signature: tuple) -> bool:
        launcher = getattr(self, "app_launcher", None)
        pending = tuple(getattr(launcher, "_pending", ()) or ())
        return bool(pending and self._choice_signature(pending) == signature)

    @staticmethod
    def _candidate_action_label(index: int, name: str) -> str:
        clean = str(name or "软件").strip()
        if len(clean) > 18:
            clean = clean[:17] + "…"
        return f"{index + 1}. {clean}"

    def _stop_candidate_voice_capture(self) -> None:
        self._candidate_voice_generation += 1
        self._end_candidate_voice_session()
        self._cancel_silence_watchdog()
        self._record_action = "normal"
        if self.recorder.is_recording:
            self.recorder.stop()
            sound.play("stop")
            self.window.set_recording(False)
            if self._floating_window:
                self._floating_window.set_active(False)
            self.recorder.discard()

    def _choose_candidate_by_click(self, index: int) -> None:
        launcher = getattr(self, "app_launcher", None)
        self._stop_candidate_voice_capture()
        if launcher is None:
            return
        decision = launcher.confirm(f"第{index + 1}个")
        self.window.set_result(decision.message, [])
        self._update_status(decision.message)
        if decision.status == "open":
            self._react_floating("celebrate_ask")
        else:
            self._react_fail()

    def _cancel_candidate_by_click(self) -> None:
        launcher = getattr(self, "app_launcher", None)
        self._stop_candidate_voice_capture()
        if launcher is not None:
            launcher.cancel_pending()
        message = "已取消，本次不打开软件。"
        self.window.set_result(message, [])
        self._update_status(message)
        self._react_floating("empty")

    def _candidate_choice_actions(self) -> tuple:
        launcher = getattr(self, "app_launcher", None)
        choices = tuple(getattr(launcher, "_pending", ()) or ())[:3]
        actions = [
            FeedbackAction(
                (f"确认打开 {item.entry.name[:16]}" if len(choices) == 1 else
                 self._candidate_action_label(index, item.entry.name)),
                lambda selected=index: self._choose_candidate_by_click(selected))
            for index, item in enumerate(choices)
        ]
        actions.append(FeedbackAction("取消", self._cancel_candidate_by_click))
        return tuple(actions)

    def _start_candidate_voice_listen(self, generation: int,
                                      signature: tuple,
                                      retry_count: int) -> None:
        self._candidate_voice_after = None
        if (generation != self._candidate_voice_generation or
                getattr(self, "_closing", False) or
                not self._pending_choices_match(signature)):
            return
        if self.recorder.is_recording:
            # A user-started recording has priority over the automatic follow-up.
            return
        if self._processing:
            if retry_count < 25:
                self._schedule_candidate_voice_callback(
                    80, lambda: self._start_candidate_voice_listen(
                        generation, signature, retry_count + 1))
            else:
                self.logger.warning("候选语音选择等待上一任务结束超时")
            return

        self._candidate_voice_session.begin(time.monotonic())
        self._candidate_voice_starting = True
        try:
            self._start_recording(action="ask")
        finally:
            self._candidate_voice_starting = False
        if not self.recorder.is_recording:
            self._candidate_voice_session.cancel()
            return

        # Replace the ordinary 60-second guard with this isolated short VAD.
        self._cancel_silence_watchdog()
        self.window.set_result(self._candidate_voice_prompt, [])
        status = "正在等待候选选择（15秒无语音自动关闭）..."
        self.logger.info(status)
        self.window.set_status(status)
        if self._feedback:
            self._publish_candidate_choice_feedback(
                self._candidate_voice_prompt, generation)
        self._schedule_candidate_voice_callback(
            self.CANDIDATE_LISTEN_POLL_MS,
            lambda: self._poll_candidate_voice(generation))

    def _cancel_schedule_voice_callback(self) -> None:
        job = getattr(self, "_schedule_voice_after", None)
        self._schedule_voice_after = None
        if job:
            try:
                self.window.root.after_cancel(job)
            except Exception:
                pass

    def _end_schedule_voice_session(self) -> None:
        session = getattr(self, "_schedule_voice_session", None)
        if session is not None:
            session.cancel()
        self._cancel_schedule_voice_callback()
        if getattr(self, "_schedule_voice_visible", False) and self._feedback:
            try:
                self._feedback.dismiss()
            except Exception:
                pass
        self._schedule_voice_visible = False

    def _schedule_schedule_voice_callback(self, delay_ms: int, callback) -> None:
        self._cancel_schedule_voice_callback()
        try:
            self._schedule_voice_after = self.window.root.after(
                int(delay_ms), callback)
        except Exception:
            self._schedule_voice_after = None

    def _schedule_followup_pending(self) -> bool:
        router = getattr(self, "local_assistant", None)
        checker = getattr(router, "has_pending_schedule_followup", None)
        if not callable(checker):
            checker = getattr(router, "has_pending_schedule", None)
        return bool(callable(checker) and checker())

    def _mark_schedule_followup_result_received(self) -> None:
        """Mark that the automatic follow-up produced a routed text result."""
        if getattr(self, "_schedule_voice_processing", False):
            self._schedule_voice_result_delivered = True

    def _finish_schedule_followup_without_valid_input(self, reason: str) -> None:
        """Apply the non-destructive timeout policy to an unfinished follow-up."""
        router = getattr(self, "local_assistant", None)
        kind_getter = getattr(router, "pending_followup_kind", None)
        pending_kind = kind_getter() if callable(kind_getter) else ""
        if not pending_kind:
            return
        finish = getattr(router, "finish_pending_followup_timeout", None)
        message = (finish() if callable(finish) else
                   "没有收到有效补充信息，已保留原内容。")
        self.window.set_result(message, [])
        self._update_status(message)
        announce = getattr(self, "_announce_category", None)
        if callable(announce):
            announce(message, "followup")
        self._react_floating("empty")
        self.logger.info(f"日程补充信息未形成有效结果，已保底处理: {reason}")

    def _begin_schedule_followup_processing(self) -> None:
        self._schedule_voice_processing = True
        self._schedule_voice_result_delivered = False

    def _stop_schedule_voice_for_processing(self) -> None:
        """Stop a follow-up capture and guarantee a fallback if no file is saved."""
        self._begin_schedule_followup_processing()
        self._stop_recording(action="ask")
        if not getattr(self, "_processing", False):
            self._schedule_voice_processing = False
            self._schedule_voice_result_delivered = False
            self._finish_schedule_followup_without_valid_input("没有可识别的录音文件")

    def _recognize_and_input(self, audio_path, mode="normal") -> None:
        """Never lose a schedule/memo draft when follow-up audio is unusable."""
        was_schedule_followup = bool(
            mode == "ask" and getattr(self, "_schedule_voice_processing", False))
        try:
            return super()._recognize_and_input(audio_path, mode)
        finally:
            if was_schedule_followup:
                delivered = bool(getattr(
                    self, "_schedule_voice_result_delivered", False))
                self._schedule_voice_processing = False
                self._schedule_voice_result_delivered = False
                if not delivered:
                    self._ui_dispatch(
                        lambda: self._finish_schedule_followup_without_valid_input(
                            "静音、识别失败或没有有效补充内容"))

    def _choose_schedule_followup_by_click(self, response: str) -> None:
        self._schedule_voice_generation += 1
        self._end_schedule_voice_session()
        self._cancel_silence_watchdog()
        self._record_action = "normal"
        if self.recorder.is_recording:
            self.recorder.stop()
            sound.play("stop")
            self.window.set_recording(False)
            if self._floating_window:
                self._floating_window.set_active(False)
            self.recorder.discard()
        router = getattr(self, "local_assistant", None)
        result = router.route(response) if router is not None else None
        if result is None:
            return
        self.window.set_result(result.text, [])
        self._update_status(result.text)
        announce = getattr(self, "_announce_category", None)
        if callable(announce):
            announce(result.text, "schedule_operation")
        self._react_floating("celebrate_ask")

    def _choose_schedule_delete_by_click(self, index: int) -> None:
        self._choose_schedule_followup_by_click(f"第{index + 1}个")

    def _schedule_followup_actions(self) -> tuple:
        router = getattr(self, "local_assistant", None)
        kind_getter = getattr(router, "pending_followup_kind", None)
        pending_kind = kind_getter() if callable(kind_getter) else ""
        getter = getattr(router, "pending_schedule_delete_choices", None)
        choices = tuple(getter() if callable(getter) else ())
        actions = []
        for index, record in enumerate(choices[:8]):
            title = str(getattr(record, "title", "日程"))
            if len(title) > 16:
                title = title[:15] + "…"
            actions.append(FeedbackAction(
                f"{index + 1}. {title}",
                lambda selected=index: self._choose_schedule_delete_by_click(selected)))
        if pending_kind in {"memo_group_create", "memo_group_similar"}:
            context_getter = getattr(router, "pending_memo_group_context", None)
            context = context_getter() if callable(context_getter) else {}
            requested = str(context.get("requested_group") or "新分组")
            similar = str(context.get("similar_group") or "")
            default = str(context.get("default_group") or "备忘")
            short_requested = requested[:10] + ("…" if len(requested) > 10 else "")
            if similar:
                short_similar = similar[:10] + ("…" if len(similar) > 10 else "")
                actions.append(FeedbackAction(
                    f"使用“{short_similar}”",
                    lambda value=similar: self._choose_schedule_followup_by_click(
                        f"使用现有{value}分组")))
            actions.append(FeedbackAction(
                f"新建“{short_requested}”",
                lambda value=requested: self._choose_schedule_followup_by_click(
                    f"新建{value}分组")))
            actions.append(FeedbackAction(
                f"保存到“{default[:10]}”",
                lambda value=default: self._choose_schedule_followup_by_click(
                    f"保存到{value}")))
        actions.append(FeedbackAction("取消", self._cancel_schedule_by_click))
        return tuple(actions)

    def _publish_schedule_followup_feedback(self, prompt: str,
                                            generation: int) -> None:
        if not self._feedback:
            return
        self._feedback.publish(FeedbackEvent(
            event_id=f"schedule-time-{generation}", kind="recording",
            text=prompt, duration_ms=15000, sticky=True,
            actions=self._schedule_followup_actions()), force=True)
        self._schedule_voice_visible = True

    def _queue_schedule_voice_listen(self, prompt: str,
                                     defer_start: bool = False):
        """Start hands-free time capture after a schedule omitted its time."""
        self._end_candidate_voice_session()
        self._end_schedule_voice_session()
        self._schedule_voice_generation += 1
        generation = self._schedule_voice_generation
        self._schedule_voice_prompt = str(prompt or "")
        # Buttons must appear with the question, not after a long TTS prompt.
        self._publish_schedule_followup_feedback(
            self._schedule_voice_prompt, generation)

        def start_prepared() -> None:
            if generation != self._schedule_voice_generation:
                return
            self._schedule_schedule_voice_callback(
                180, lambda: self._start_schedule_voice_listen(generation, 0))

        if not defer_start:
            start_prepared()
        return start_prepared

    def _cancel_schedule_by_click(self) -> None:
        router = getattr(self, "local_assistant", None)
        kind_getter = getattr(router, "pending_followup_kind", None)
        pending_kind = kind_getter() if callable(kind_getter) else ""
        self._schedule_voice_generation += 1
        self._end_schedule_voice_session()
        self._cancel_silence_watchdog()
        self._record_action = "normal"
        if self.recorder.is_recording:
            self.recorder.stop()
            sound.play("stop")
            self.window.set_recording(False)
            if self._floating_window:
                self._floating_window.set_active(False)
            self.recorder.discard()
        cancel = getattr(router, "cancel_pending_schedule", None)
        if callable(cancel):
            cancel()
        message = (
            "已取消，本次没有删除任何日程。" if pending_kind == "delete" else
            "已取消，本次没有保存备忘。" if pending_kind.startswith("memo_group") else
            "已取消，本次没有创建日程。")
        self.window.set_result(message, [])
        self._update_status(message)
        self._react_floating("empty")

    def _start_schedule_voice_listen(self, generation: int,
                                     retry_count: int) -> None:
        self._schedule_voice_after = None
        if (generation != self._schedule_voice_generation or
                getattr(self, "_closing", False) or
                not self._schedule_followup_pending()):
            return
        if self.recorder.is_recording:
            if retry_count < 80:
                self._schedule_schedule_voice_callback(
                    180, lambda: self._start_schedule_voice_listen(
                        generation, retry_count + 1))
            else:
                self._finish_schedule_followup_without_valid_input(
                    "录音设备持续忙碌，自动拾音未启动")
            return
        if self._processing:
            if retry_count < 25:
                self._schedule_schedule_voice_callback(
                    80, lambda: self._start_schedule_voice_listen(
                        generation, retry_count + 1))
            else:
                self.logger.warning("日程时间补充等待上一任务结束超时")
                self._finish_schedule_followup_without_valid_input(
                    "上一项识别长时间未结束，自动拾音未启动")
            return

        self._schedule_voice_session.begin(time.monotonic())
        self._start_recording(action="ask")
        if not self.recorder.is_recording:
            self._schedule_voice_session.cancel()
            self._finish_schedule_followup_without_valid_input("录音设备启动失败")
            return
        self._cancel_silence_watchdog()
        self.window.set_result(self._schedule_voice_prompt, [])
        status = "正在等待日程补充信息（15秒无语音自动关闭）..."
        self.logger.info(status)
        self.window.set_status(status)
        if self._feedback:
            self._publish_schedule_followup_feedback(
                self._schedule_voice_prompt, generation)
        self._schedule_schedule_voice_callback(
            self.CANDIDATE_LISTEN_POLL_MS,
            lambda: self._poll_schedule_voice(generation))

    def _poll_schedule_voice(self, generation: int) -> None:
        self._schedule_voice_after = None
        if (generation != self._schedule_voice_generation or
                not self._schedule_voice_session.active):
            return
        if not self.recorder.is_recording:
            self._end_schedule_voice_session()
            self._finish_schedule_followup_without_valid_input("录音意外终止")
            return
        outcome = self._schedule_voice_session.observe(
            time.monotonic(), self.recorder.rms, self.recorder.is_paused)
        if outcome == PROCESS:
            self.logger.info("日程时间补充检测到说话结束，开始分析")
            self._stop_schedule_voice_for_processing()
            return
        if outcome == TIMEOUT:
            self._timeout_schedule_voice_listen()
            return
        self._schedule_schedule_voice_callback(
            self.CANDIDATE_LISTEN_POLL_MS,
            lambda: self._poll_schedule_voice(generation))

    def _timeout_schedule_voice_listen(self) -> None:
        self._end_schedule_voice_session()
        self._cancel_silence_watchdog()
        self._record_action = "normal"
        self.recorder.stop()
        sound.play("stop")
        self.window.set_recording(False)
        if self._floating_window:
            self._floating_window.set_active(False)
        self.recorder.discard()
        router = getattr(self, "local_assistant", None)
        self._finish_schedule_followup_without_valid_input("15秒没有检测到语音")
        self.logger.info("日程补充信息15秒无输入，已自动处理并关闭")

    def _poll_candidate_voice(self, generation: int) -> None:
        self._candidate_voice_after = None
        if (generation != self._candidate_voice_generation or
                not self._candidate_voice_session.active or
                not self.recorder.is_recording):
            return
        outcome = self._candidate_voice_session.observe(
            time.monotonic(), self.recorder.rms, self.recorder.is_paused)
        if outcome == PROCESS:
            self.logger.info("候选语音选择检测到说话结束，开始分析")
            self._stop_recording(action="ask")
            return
        if outcome == TIMEOUT:
            self._timeout_candidate_voice_listen()
            return
        self._schedule_candidate_voice_callback(
            self.CANDIDATE_LISTEN_POLL_MS,
            lambda: self._poll_candidate_voice(generation))

    def _timeout_candidate_voice_listen(self) -> None:
        self._end_candidate_voice_session()
        self._cancel_silence_watchdog()
        self._record_action = "normal"
        self.recorder.stop()
        sound.play("stop")
        self.window.set_recording(False)
        if self._floating_window:
            self._floating_window.set_active(False)
        self.recorder.discard()
        if getattr(self, "app_launcher", None) is not None:
            self.app_launcher.cancel_pending()
        message = "15秒内未检测到候选语音，已停止监听；本次不打开软件。"
        self.window.set_result(message, [])
        self._update_status(message)
        self._react_floating("empty")
        self.logger.info("候选语音选择15秒无输入，已自动关闭")

    def _hotkey_action(self, action: str) -> None:
        if (self._candidate_voice_session.active and
                self.recorder.is_recording and action in ("normal", "ask")):
            self._stop_recording(action="ask")
            return
        if (getattr(self, "_schedule_voice_session", None) is not None and
                self._schedule_voice_session.active and
                self.recorder.is_recording and action in ("normal", "ask")):
            self._stop_schedule_voice_for_processing()
            return
        return super()._hotkey_action(action)

    def _stop_recording(self, action=None) -> None:
        if getattr(self, "_candidate_voice_session", None) is not None:
            self._end_candidate_voice_session()
        if getattr(self, "_schedule_voice_session", None) is not None:
            self._end_schedule_voice_session()
        return super()._stop_recording(action)

    def _on_close(self) -> None:
        if getattr(self, "_candidate_voice_session", None) is not None:
            self._candidate_voice_generation += 1
            self._end_candidate_voice_session()
        if getattr(self, "_schedule_voice_session", None) is not None:
            self._schedule_voice_generation += 1
            self._end_schedule_voice_session()
        return super()._on_close()
