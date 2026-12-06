"""Opt-in Windows continuous chat: local KWS, AEC, VAD, ASR and cancellable TTS."""
from __future__ import annotations

from collections import deque
from datetime import date
import hashlib
import json
import logging
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

import numpy as np

from core.local_asr_preview import PreviewEngine, load_sherpa, preview_root
from core.local_text import LocalTextWorker, asset_root
from core.steward_chat_content import (content_request_kind, content_reply_valid, content_request_prompt,
                                       document_prompt_context, document_signature_plan, locally_sign_document,
                                       render_requested_document, LocalDocument)
from core.steward_voice_session import (VOICE_BARGE_IN, VOICE_DEVICE_UNAVAILABLE, VOICE_ENDED, VOICE_LISTENING, VOICE_RECOGNIZING,
                                        VOICE_STOPPED, WAKE, WAKE_JOINED, WAKE_LOCKED, WAKE_READY,
                                        VoiceTurns, voice_control)
from core.steward_voice_transport import TurnAudio, VoiceTransport
from core.voice_capture import HEADER, open_capture, voice_assets
from core.user_activity import WindowsActivityProbe

FRAME_SAMPLES = 512
KEYWORD_QUIET_FRAMES = 21  # 672 ms separates short utterances while allowing a natural pause between names.
CHAT_TONES = {
    "normal": "你是电脑管家的正常模式。接续上一轮，用简洁自然的中文回复。不声称完成尚未执行的操作。",
    "comfort": "你是电脑管家的安抚模式。先理解对方的感受，语气温和，不说教。不声称完成尚未执行的操作。",
    "roast": "你是电脑管家的吐槽模式。用俏皮的善意吐槽，不羞辱用户，不拿风险或权限开玩笑。不声称完成尚未执行的操作。",
}
CHAT_SCOPE = (" 知道自己的能力范围：连续聊天可对话以及打开本机位置或设置、请求关闭设置窗口。"
              "普通应用的关闭走 F7，由用户选窗口再请求正常关闭；不强关进程。"
              "只询问能力时要解释，不把问句当成执行授权，不假称做了没做的操作。")

_CONTENT_TONES = {"normal":"语言自然简洁。", "comfort":"温暖、柔和，避免惊吓。", "roast":"俏皮幽默，对人友善。"}


def _verify_file(path, expected):
    if not path.is_file() or path.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        raise RuntimeError("本地语音资源不完整或未验证")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise RuntimeError("本地语音资源校验失败")


_GAP = r"[\s，,。.!！?？]*"
_NAME = r"小\s*[v薇微维威唯伟]"
_ADDRESS = re.compile(rf"^{_GAP}(?:(?:嘿|嗨|黑|你好){_GAP}{_NAME}|{_NAME}{_GAP}{_NAME}){_GAP}", re.I)


def _wake_tail(text):
    """None if not addressed; never mine quoted/reported speech for an action."""
    match = _ADDRESS.match(text or "")
    if not match:
        return None
    tail = text[match.end():].strip()
    if re.match(r"(?:是(?:什么|谁|个|一)|这个(?:词|名字|唤醒词)|的(?:意思|名字)|这句话|是什么意思)", tail):
        return None
    return tail


def confirms_wake(text):
    return _wake_tail(text) == ""


class LocalKeyword:
    def __init__(self, assets, asr, *, recognizer=None):
        root = Path(assets) / "kws"
        meta = json.loads((root / "kws_manifest.json").read_text("utf-8"))
        names = {"encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt", "wake.txt"}
        if meta.get("wake") != WAKE or set(meta["files"]) != names:
            raise RuntimeError("离线唤醒词配置无效")
        for name, sha in meta["files"].items():
            _verify_file(root / name, sha)
        shell = load_sherpa(asr)
        self._shell = shell.KeywordSpotter(
            tokens=str(root / "tokens.txt"), encoder=str(root / "encoder.onnx"),
            decoder=str(root / "decoder.onnx"), joiner=str(root / "joiner.onnx"),
            keywords_file=str(root / "wake.txt"), num_threads=1, provider="cpu", max_active_paths=8,
            keywords_score=2.8, keywords_threshold=.25, num_trailing_blanks=2)
        self._stop = lambda: False
        self._recognizer = recognizer or PreviewEngine(asr, "sensevoice-int8", language="zh", threads=2)
        self._owns_recognizer = recognizer is None
        self.reset()

    def reset(self):
        self._stream = self._shell.create_stream()
        self._history = deque(maxlen=78)
        self._verify_frames = 0
        self._quiet_frames = 0
        self._candidate = []
        self._candidate_overflow = False
        self._addressed_frames = None

    def close(self):
        if self._owns_recognizer:
            self._recognizer.close()

    def _short_utterance(self, samples):
        """Fallback for a missed keyword in an isolated, bounded piece of local audio."""
        quiet = np.dot(samples, samples) <= len(samples) * .0025 ** 2
        self._quiet_frames = self._quiet_frames + 1 if quiet else 0
        if not quiet and not self._candidate and not self._candidate_overflow:
            self._candidate.extend(tuple(self._history)[-3:-1])
            self._candidate.append(samples)
            return ()
        if not self._candidate and not self._candidate_overflow:
            return ()
        if self._quiet_frames >= KEYWORD_QUIET_FRAMES:
            heard = self._candidate[:-max(0, KEYWORD_QUIET_FRAMES - 4)]
            self._candidate = []
            self._candidate_overflow = False
            return heard if len(heard) >= 10 else ()
        if len(self._candidate) >= 102:
            self._candidate.clear()
            self._candidate_overflow = True
        elif not self._candidate_overflow:
            self._candidate.append(samples)
        return ()

    def accept(self, samples):
        self._history.append(samples)
        if self._addressed_frames is not None:
            frames = self._addressed_frames
            frames.append(samples)
            quiet = np.dot(samples, samples) <= len(samples) * .0025 ** 2
            self._quiet_frames = self._quiet_frames + 1 if quiet else 0
            if len(frames) >= 1350:  # Never execute a truncated ~43s utterance.
                self.reset()
                self._candidate_overflow = True
                return False
            if self._quiet_frames < KEYWORD_QUIET_FRAMES:
                return False
            try:
                tail = _wake_tail(self._recognizer.transcribe(np.concatenate(frames), self._stop))
                return (tail or True) if tail is not None else False
            except Exception:
                return False
            finally:
                self.reset()
        isolated = self._short_utterance(samples)
        if self._verify_frames:
            self._verify_frames -= 1
            if self._verify_frames and not isolated:
                return False
            self._verify_frames = 0
            try:
                # Bound verification to the actual utterance onset. A sliding window
                # could start half way through "不要在说小薇小微的时候…" and drop the negation.
                frames = tuple(isolated or self._candidate)
                if not frames or self._candidate_overflow:
                    return False
                recognizer = self._recognizer
                tail = _wake_tail(recognizer.transcribe(np.concatenate(frames), self._stop))
                if tail is not None:
                    if isolated:
                        self.reset()
                        return tail or True
                    # Even an apparently pure wake hit can precede a syllable
                    # ASR has not emitted yet. Never trim that syllable away.
                    self._addressed_frames = list(frames)
                    return False
                return False
            except Exception:
                return False
            finally:
                # On a rejected partial, preserve the utterance onset for any
                # later check: do not crop a quote into an apparently direct request.
                self._stream = self._shell.create_stream()
        self._stream.accept_waveform(16000, samples)
        while self._shell.is_ready(self._stream):
            self._shell.decode_stream(self._stream)
            if self._shell.get_result(self._stream).strip() == WAKE:
                # Verify only after a keyword hit. Letter V needs a generous
                # first stage, which on its own confuses similar short names.
                self._verify_frames = 6
                break
        if isolated and not self._verify_frames and not self._stop():
            try:
                tail = _wake_tail(self._recognizer.transcribe(np.concatenate(isolated), self._stop))
                if tail is not None:
                    self.reset()
                    return tail or True
            except Exception:
                return False
        return False


class StreamingVad:
    def __init__(self):
        from faster_whisper.vad import get_vad_model
        self._session = get_vad_model().session
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._tail = np.zeros(64, dtype=np.float32)

    def accept(self, samples):
        values = np.concatenate((self._tail, samples)).reshape(1, 576)
        out, self._h, self._c = self._session.run(None, {"input": values, "h": self._h, "c": self._c})
        self._tail = samples[-64:].copy()
        return float(out.reshape(-1)[0])


class ChatReply:
    """Offline, no model tool access, bounded memory. An LLM reply only speaks text."""
    def __init__(self, assets, document_signer=None):
        root = asset_root()
        if root is None:
            raise RuntimeError("离线聊天模型未安装")
        assets = Path(assets)
        name = "chat-tone-f16.gguf"
        manifest = json.loads((assets / "chat_manifest.json").read_text("utf-8"))
        if set(manifest["files"]) != {name}:
            raise RuntimeError("离线聊天适配器清单无效")
        _verify_file(assets / name, manifest["files"][name])
        self.worker = LocalTextWorker(root, adapter=assets / name, adapter_sha256=manifest["files"][name])
        self.context = deque(maxlen=4)
        self.document_signer = document_signer

    def __call__(self, text, mode, cancelled):
        if cancelled():
            return ""
        context = self.context
        signer = getattr(self, "document_signer", None)
        today = date.today()
        document = render_requested_document(text, today=today, signer=signer)
        if document is not None:
            context.clear()
            return "" if cancelled() else document
        kind = content_request_kind(text, bool(context) and getattr(self, "_last_story", None) == (id(context), id(context[-1])))
        story = kind in {"story","continue"}
        suffix = ""
        private = False
        if kind == "draft":
            plain, suffix = document_signature_plan(text, signer)
            if not plain:
                return "没能确认要使用的署名，没有发送姓名。请重新说明，或不加署名。"
            private = plain != text.strip(" ，,。") or bool(suffix)
            text = plain
        if kind:
            prompt = content_request_prompt(kind)
            if kind == "draft" and re.search(r"申请|证明|文书|公函|落款日期", text):
                prompt += document_prompt_context(today)
            if kind == "explain" and re.search(r"区别|差别|不同", text):
                prompt = "用两句话解释，直接给出准确的区别，不超过60字。"
            if mode != "normal" or kind != "explain":
                prompt += _CONTENT_TONES.get(mode, _CONTENT_TONES["normal"])
        else:
            prompt = CHAT_TONES.get(mode, CHAT_TONES["normal"]) + CHAT_SCOPE
        messages = [{"role": "system", "content": prompt}]
        if not story and not private:
            messages.extend(context)
        request = text[:220]
        if kind == "continue":
            request = ("上段剧情：" + context[-1]["content"][:300] + "\n听众：" + request
                       + "\n写下一幕：故事过了些时间，主角遇见新人物，发生另一件事。不要复制上段剧情。")
        messages.append({"role": "user", "content": request})
        try:
            def generate():
                raw = self.worker.complete(messages, cancelled, max_tokens=352 if kind else 156,
                                           **({"base_only": True} if kind else {})).strip()
                if not kind:
                    return raw
                if not content_reply_valid(kind, raw, text):
                    return ""
                if kind == "continue":
                    grams = {raw[i:i+4] for i in range(len(raw)-3)}
                    if grams and sum(g in context[-1]["content"] for g in grams) / len(grams) > .62:
                        return ""
                return raw.replace("**", "")
            answer = generate()
            if kind and not answer and not cancelled():
                # Only retry a failed deliverable, using the original theme and context.
                messages[0] = dict(messages[0], content=prompt + " 不说你打算做什么，现在直接写正文。")
                if kind == "continue":
                    # With a small model a full prior chapter can induce copying.
                    # For the retry use just the opening to identify the cast and ask for a new scene.
                    messages[0] = {"role":"system", "content":"用三句中文写一个有结局的新场景，限六十字。直接讲，不模仿或重复已有内容。"}
                    messages[-1] = {"role":"user", "content":"角色线索：" + context[-1]["content"][:20] +
                                    "……\n新一幕：时间往前推一天。给这个角色一个新难题，写出解决的结果。"}
                answer = generate()
        except Exception:
            return "" if cancelled() else "我没能及时组织好回复，可以接着说。"
        if cancelled():
            return ""
        if not answer or answer.lstrip().startswith(("{", "<think>")):
            return "这次没生成合适的回复，可以接着说。"
        # Remove exact repeated lines and cap spoken length, not device settings.
        lines = list(dict.fromkeys(line.strip() for line in answer.splitlines() if line.strip()))
        answer = " ".join(lines)
        if not kind:
            answer = answer[:180]
        if private:
            context.clear()
            return locally_sign_document(answer, suffix)
        context.extend(({"role": "user", "content": text[:220]}, {"role": "assistant", "content": answer}))
        self._last_story = (id(context), id(context[-1])) if story else None
        return answer

    def close(self):
        self.worker.close()
        self.context.clear()


class DuplexVoice:
    """One AEC device stream, one processing lane, one bounded queued turn."""
    def __init__(self, *, status, on_turn, mode_getter, assets=None, locked=None,
                 keyword=None, vad=None, asr=None, reply=None, speaker=None, explicit_action=None,
                 target_getter=None, document_signer=None):
        self.assets = Path(assets) if assets is not None else voice_assets()
        self.status, self.on_turn, self.mode_getter = status, on_turn, mode_getter
        self.locked = locked or WindowsActivityProbe.session_locked
        self.keyword, self.vad, self.asr, self.reply, self.speaker = keyword, vad, asr, reply, speaker
        self.explicit_action = explicit_action
        self._target_getter = target_getter
        self._document_signer = document_signer
        self._turn_target = None
        self._mutex = threading.RLock()
        self._stop = threading.Event()
        self._jobs = queue.Queue(maxsize=1)
        self._device = None
        self._reader = None
        self._touch = 0.
        self._wake_mode = False
        self.transport = VoiceTransport(VoiceTurns(idle=180., max_turn=25.))

    @property
    def active(self):
        return not self._stop.is_set() and self.transport.turns.state != "off"

    @property
    def turn_target(self):
        with self._mutex:
            return self._turn_target

    def _emit(self, status):
        self.status(status)

    def cancel_reply_speech(self):
        """A mouse/key choice can interrupt a spoken prompt without stopping the mic."""
        with self._mutex:
            if not self._stop.is_set() and self.transport.turns.state == "speaking":
                self.transport.stop()
                self.transport.turns.enable(time.monotonic())

    def _attach_local(self, wake_only):
        root = preview_root()
        if root is None:
            raise RuntimeError("本地语音识别未安装")
        if self.vad is None:
            self.vad = StreamingVad()
        if self.asr is None:
            self.asr = PreviewEngine(root, "sensevoice-int8", language="zh", threads=2)
        if wake_only and self.keyword is None:
            self.keyword = LocalKeyword(self.assets, root, recognizer=self.asr)
            self.keyword._stop = self._stop.is_set
        if wake_only and isinstance(self.asr, PreviewEngine) and not self._stop.is_set():
            self.asr.load()  # Wake verification should not cold-start on the first spoken keyword.
        if self.reply is None:
            self.reply = ChatReply(self.assets, document_signer=self._document_signer)
        if self.speaker is None:
            from core.speech_notifier import SpeechNotifier
            self.speaker = lambda text, cancel: SpeechNotifier._speak_windows(text, "offline", cancel)

    def open(self, *, wake_only=False):
        if self._reader is not None or self._stop.is_set():
            raise RuntimeError("连续语音会话不可重复启动")
        with self._mutex:
            self._wake_mode = wake_only
            self.transport.turns.enable(time.monotonic(), wake_only=wake_only)
        self._reader = threading.Thread(target=self._capture, args=(wake_only,), name="VoxVoice-Capture", daemon=True)
        self._reader.start()

    def _capture(self, wake_only):
        process = None
        stage = "本地模型"
        try:
            if self._stop.is_set():
                return
            if self.locked():
                self._emit(WAKE_LOCKED)
                return
            self._attach_local(wake_only)
            if self._stop.is_set():
                return
            if self.locked():
                self._emit(WAKE_LOCKED)
                return
            stage = "Windows 麦克风／回声消除采集"
            with self._mutex:
                if self._stop.is_set():
                    return
                process = open_capture(self.assets)
                self._device = process
            self._touch = time.monotonic()
            threading.Thread(target=self._watchdog, daemon=True, name="VoxVoice-Health").start()
            if process.stdout.readline(64) != HEADER:
                raise RuntimeError("Windows 回声消除采集不可用")
            threading.Thread(target=self._work, daemon=True, name="VoxVoice-Turn").start()
            origin = time.monotonic()
            with self._mutex:
                self.transport.turns.enable(origin, wake_only=wake_only)
            samples = 0
            while not self._stop.is_set():
                pcm = process.stdout.read(FRAME_SAMPLES * 2)
                if len(pcm) != FRAME_SAMPLES * 2:
                    if not self._stop.is_set():
                        self._emit(VOICE_DEVICE_UNAVAILABLE)
                    break
                self._touch = time.monotonic()
                if not samples:
                    self._emit(WAKE_READY if wake_only else VOICE_LISTENING)
                samples += FRAME_SAMPLES
                self.feed_pcm(pcm, origin + samples / 16000.)
        except Exception as exc:
            if not self._stop.is_set():
                logging.getLogger("voice_input").warning("本地连续语音异常 [%s]：%s", stage, type(exc).__name__)
                self._emit(VOICE_DEVICE_UNAVAILABLE if stage.startswith("Windows") else
                           f"本地语音未启动：{stage}不可用。恢复后可从浮窗菜单重试。")
        finally:
            self.shutdown()
            if process is not None:
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        stream.close()

    def _watchdog(self):
        while not self._stop.wait(.25):
            locked = self.locked()
            if locked or time.monotonic() - self._touch > 4:
                self.shutdown()
                self._emit(WAKE_LOCKED if locked else VOICE_DEVICE_UNAVAILABLE)
                break

    def _rearm(self, now, *, token=None):
        with self._mutex:
            if (not self._wake_mode or self._stop.is_set()
                    or token is not None and self.transport.turns.generation != token):
                return False
            self.transport.stop()
            self._turn_target = None
            self.keyword.reset()
            if isinstance(self.reply, ChatReply):
                self.reply.context = deque(maxlen=4)
            self.transport.turns.enable(now, wake_only=True)
            self._emit(WAKE_READY)
        return True

    def shutdown(self, *, token=None):
        with self._mutex:
            if self._stop.is_set() or (token is not None and self.transport.turns.generation != token):
                return False
            self._stop.set()
            self.transport.stop()
            self._turn_target = None
            process = self._device
        if process is not None and process.poll() is None:
            # This is our own isolated mic helper. Release it immediately;
            # don't block the Tk/hotkey thread waiting for a stuck audio driver.
            try:
                process.terminate()
            except OSError:
                pass
        def release():
            if process is not None:
                try:
                    process.wait(timeout=1)
                except (OSError, subprocess.SubprocessError):
                    pass
            if isinstance(self.reply, ChatReply):
                self.reply.close()
            if isinstance(self.asr, PreviewEngine):
                self.asr.close()
        if process is not None or isinstance(self.reply, ChatReply) or isinstance(self.asr, PreviewEngine):
            threading.Thread(target=release, name="VoxVoice-Release", daemon=True).start()
        return True

    def feed_pcm(self, pcm, now):
        if self._stop.is_set():
            return ()
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.
        turns = self.transport.turns
        if turns.state == "wake":
            # The acoustic verifier may cold-start offline ASR. Do not block
            # UI shutdown while that backend is initializing or decoding.
            matched = self.keyword.accept(samples)
            with self._mutex:
                if matched and not self._stop.is_set() and turns.wake_keyword(WAKE, now):
                    self._emit(WAKE_JOINED)
                    if isinstance(matched, str):
                        # Completed ASR result, not a partial hypothesis. Enqueue
                        # on the normal control lane exactly once, never in capture.
                        token = turns.begin_verified_turn(now)
                        self._turn_target = self._target_getter() if self._target_getter else None
                        self._queue_turn(TurnAudio(token, b"", matched))
                    return ("wake",)
            return ()
        with self._mutex:
            if self._stop.is_set():
                return ()
            score = self.vad.accept(samples)
            events, clip = self.transport.feed(pcm, now, voice=score >= .55, near_end=score >= .82)
            for event in events:
                if event.event == "begin_turn_with_preroll":
                    self._turn_target = self._target_getter() if self._target_getter else None
                if event.event in {"stop_speech", "cancel_cancellable_turn"}:
                    self._emit(VOICE_BARGE_IN)
            if clip is not None:
                self._queue_turn(clip)
        if any(event.event == "stop_mic_and_speech" for event in events):
            if not self._rearm(now) and self.shutdown():
                self._emit(VOICE_ENDED)
        return tuple(event.event for event in events)

    def _queue_turn(self, clip):
        self._emit(VOICE_RECOGNIZING)
        try:
            self._jobs.put_nowait(clip)
        except queue.Full:
            try:
                self._jobs.get_nowait()
            except queue.Empty:
                pass
            self._jobs.put_nowait(clip)

    def _work(self):
        # Recognition owns the control lane. A slow model, provider or TTS must
        # never prevent the NEXT utterance ("退出对话") from reaching it.
        responses = queue.Queue(maxsize=1)
        def respond():
            while not self._stop.is_set():
                try:
                    token, utterance = responses.get(timeout=.1)
                except queue.Empty:
                    continue
                try:
                    self._answer(token, utterance)
                except Exception:
                    self._recover_turn(token)
        threading.Thread(target=respond, name="VoxVoice-Response", daemon=True).start()
        def submit(token, utterance):
            try:
                responses.get_nowait()  # Only the newest generation can act.
            except queue.Empty:
                pass
            responses.put_nowait((token, utterance))
        while not self._stop.is_set():
            try:
                clip = self._jobs.get(timeout=.1)
            except queue.Empty:
                continue
            try:
                self._turn(clip, submit)
            except Exception:
                self._recover_turn(clip.token)

    def _recover_turn(self, token):
        turns = self.transport.turns
        with self._mutex:
            if not self._stop.is_set() and turns.generation == token:
                turns.respond(token, False, time.monotonic())
                turns.speech_done(token, time.monotonic())
                self._emit(VOICE_LISTENING)

    def _turn(self, clip, submit=None):
        turns = self.transport.turns
        token = clip.token
        cancelled = lambda: self._stop.is_set() or token != turns.generation
        if cancelled():
            return
        try:
            utterance = (clip.wake_request if clip.wake_request is not None else self.asr.transcribe(
                np.frombuffer(clip.pcm, dtype="<i2").astype(np.float32) / 32768., cancelled)).strip()
        except Exception:
            utterance = ""
        if cancelled():
            return
        control = voice_control(utterance)
        if control:
            if control == "dismiss" and self._rearm(time.monotonic(), token=token):
                return
            if self.shutdown(token=token):
                self._emit(VOICE_STOPPED if control == "stop" else VOICE_ENDED)
            return
        (submit or self._answer)(token, utterance)

    def _answer(self, token, utterance):
        turns = self.transport.turns
        cancelled = lambda: self._stop.is_set() or token != turns.generation
        if cancelled():
            return
        mode = self.mode_getter()
        turns.set_mode(mode)
        answer = self.explicit_action(utterance, cancelled) if utterance and self.explicit_action else None
        if answer is None:
            answer = self.reply(utterance, turns.mode, cancelled) if utterance else ""
        with self._mutex:
            if cancelled() or turns.respond(token, bool(answer), time.monotonic()) is None:
                return
        if not answer:
            with self._mutex:
                if not cancelled():
                    self._emit(VOICE_LISTENING)
            return
        self.on_turn(utterance, answer)
        with self._mutex:
            if cancelled():
                return
            self._emit("管家在说话，可以插话")
        try:
            self.speaker(answer.spoken if isinstance(answer, LocalDocument) else answer, cancelled)
        finally:
            with self._mutex:
                if not cancelled() and turns.speech_done(token, time.monotonic()) is not None:
                    self._emit(VOICE_LISTENING)
