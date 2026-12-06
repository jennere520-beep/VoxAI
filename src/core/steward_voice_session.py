"""Transport-independent turn state; does not open a mic or claim AEC capability.

The audio backend must supply *near-end* voice during playback (post echo
cancellation), not raw speaker/microphone RMS. All clocks are monotonic.
"""
from dataclasses import dataclass
import re
import unicodedata

WAKE_DISPLAY = "嘿，小V"
WAKE_EXAMPLES = (WAKE_DISPLAY, "你好，小薇", "小薇，小薇")
WAKE = WAKE_DISPLAY.replace("，", "")
WAKE_SETTING = "steward_voice_wake_enabled"
WAKE_READY = "唤醒待机：" + " / ".join(WAKE_EXAMPLES)
WAKE_JOINED = "已唤醒，进入连续对话：请直接说话。"
WAKE_LOCKED = "桌面锁定，已停止收音。"
VOICE_ENDED = "连续对话已结束。"
VOICE_STOPPED = "已停止收音。"
VOICE_DEVICE_UNAVAILABLE = "麦克风未就绪或已断开，当前没有收音。"
VOICE_LISTENING = "正在听：连续聊天"
VOICE_BARGE_IN = "已打断，正在听你说"
VOICE_RECOGNIZING = "已收音，正在识别这句话…"
VOICE_LISTENING_HINT = "正在听，请说话…"
_CHAT = r"(?:(?:这[次轮场段个]|本[次轮]|当前|现在|我们)(?:的)?)?(?:(?:连续|语音){0,2})(?:对话|聊天)(?:模式)?"
# A whole directed utterance: who is addressed, what they should stop doing,
# and how they ask. Do not look for individual trigger words inside arbitrary
# text: '别退出', '他说闭嘴', '退出浏览器', and '不说话，改用文字回答' are not dismissals.
_NEG = r"(?:别|不要|不用|不必|不需要|用不着)"
_SPEAK = (r"(?:(?:跟|和|对)(?:我|我们))?(?:说(?:话|下去)?|讲(?:话|下去)?|聊(?:天|下去)?|"
          r"出声|吭声|开口|作声|(?:给我)?(?:回[复答]|回应)(?:我)?|打扰(?:我|我们))")
_SILENCE = (rf"{_NEG}(?:你)?(?:再|继续)?{_SPEAK}|(?:停止|停下)(?:继续)?(?:说话|讲话|回复|回答)|"
            r"闭(?:上)?(?:你的)?嘴(?:巴)?|把(?:你的)?嘴(?:巴)?闭上|"
            r"(?:保持)?安静(?:下来|一点[儿]?|点[儿]?|一[会下]儿?)?|让(?:我|我们)(?:自己)?(?:安静|静一静)(?:一会儿?)?|"
            r"(?:我|我们)?(?:暂时|现在)?不想(?:再|继续)?(?:听你(?:说|讲)(?:话|下去)?|(?:和|跟)你(?:聊(?:天)?|说话))")
_ADDRESS = r"(?:小[v薇微维威唯伟]|(?:小)?助手|(?:小)?管家)"
_VOICE_CONTROL = re.compile(
    rf"(?:{_ADDRESS}|嗯|啊|哦|呃|好[了的]?|行了|够了|谢谢|那个|那|(?:我)?(?:是说|说了|说|叫你|让你)|"
    rf"我(?:想让|想请|希望|让)|是让|请|麻烦|帮我|你(?:自己)?|先|暂时|可以|现在|就|赶紧){{0,9}}"
    rf"(?:(?P<dismiss>{_SILENCE}|退出(?:去)?|退下(?:去)?|(?:退回|回到|进入|回去)待机(?:模式)?|(?:我|我们|咱们)?(?:先)?不(?:聊|说)了|"
    rf"(?:把)?{_CHAT}(?:先)?(?:结束|关掉|停下|到此为止|就到这[里儿]?)|"
    rf"(?:结束|退出|关闭|停止|停下|结束掉){_CHAT}|(?:今天|这次)?(?:就)?(?:先)?聊到这[里儿]?)"
    r"|(?P<stop>停止(?:聆听|收音|语音|监听)|(?:关闭|暂停)(?:本地)?语音唤醒))"
    r"(?:吧|一下|了|啦|哈|呢|嗯|啊|哦|呃|谢谢|不用回[复答](?:我)?){0,4}", re.IGNORECASE)
# Polite requests about the assistant keeping quiet, as distinct from a
# question about whether a command exists. Leave questions about other actions
# (e.g. “你能退下吗？”) and “……是什么意思” to the conversation.
_POLITE_SILENCE = re.compile(
    rf"(?:{_ADDRESS})?(?:请问)?(?:你)?(?:能不能|可不可以|能|可以)(?:先|暂时)?(?:{_SILENCE})"
    r"(?:一下|了|啦|点儿)?(?:吗|么|嘛)?[?]?", re.IGNORECASE)
TONES = {
    "normal": "自然、简洁，像桌面搭档；不要声称做了未执行的操作。",
    "comfort": "先听懂感受，温和地给一个可做的小步骤。确认和风险必须说清楚。",
    "roast": "用善意、自带分寸的俏皮吐槽。不得羞辱，也不弱化风险和确认。",
}


def voice_control(text):
    """Recognize a complete control utterance, not a quoted phrase or question."""
    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    if len(value) > 96:
        return None
    def classify(phrase):
        compact = re.sub(r"[\s,、。.!;；]+", "", phrase)
        compact = re.sub(r"(?:好吗|行吗|好不好|行不行)[?]?$", "", compact)
        match = _VOICE_CONTROL.fullmatch(compact) if len(compact) <= 48 else None
        if match:
            return match.lastgroup
        return "dismiss" if len(compact) <= 48 and _POLITE_SILENCE.fullmatch(compact) else None
    if action := classify(value):
        return action
    # Repeated direct requests are common when interrupting a loud reply.
    # Never pull a command substring out of a quote, explanation or mixed request.
    parts = [part for part in re.split(r"[,。!;；]+", value) if part.strip()]
    if 2 <= len(parts) <= 3:
        actions = {classify(part) for part in parts}
        return actions.pop() if len(actions) == 1 else None
    return None


@dataclass(frozen=True)
class VoiceEvent:
    event: str
    token: int
    mode: str


class VoiceTurns:
    def __init__(self, *, silence=.8, minimum=.18, idle=180., max_turn=42.):
        self.silence, self.minimum, self.idle, self.max_turn = silence, minimum, idle, max_turn
        self.state, self.generation, self.mode = "off", 0, "normal"
        self.last_activity = self.first_voice = self.last_voice = 0.
        self.interrupt_since = None

    def _emit(self, event):
        return VoiceEvent(event, self.generation, self.mode)

    def set_mode(self, mode):
        self.mode = mode if mode in TONES else "normal"

    def enable(self, now, *, wake_only=False):
        self.generation += 1
        self.state = "wake" if wake_only else "listening"
        self.last_activity = now
        self.interrupt_since = None
        return self._emit("arm_local_keyword" if wake_only else "listen")

    def wake(self, phrase, confidence, *, local, now):
        if self.state != "wake" or not local or phrase != WAKE or confidence < .92:
            return None
        return self.enable(now)

    def wake_keyword(self, phrase, now):
        """For the local KWS backend: a returned keyword passed its own gate."""
        if self.state != "wake" or phrase != WAKE:
            return None
        return self.enable(now)

    def stop(self):
        self.state = "off"
        self.generation += 1
        self.interrupt_since = None
        return self._emit("stop_mic_and_speech")

    def begin_verified_turn(self, now):
        """Hand off one complete request decoded along with the wake phrase."""
        if self.state != "listening":
            raise RuntimeError("Already handling this wake turn")
        self.generation += 1
        self.state = "recognizing"
        self.last_activity = now
        return self.generation

    def observe(self, now, *, voice=False, near_end=None, locked=False):
        if locked and self.state != "off":
            return (self.stop(),)
        if self.state == "listening":
            if now - self.last_activity >= self.idle:
                return (self.stop(),)
            if voice:
                self.generation += 1
                self.state = "capturing"
                self.first_voice = self.last_voice = now
                return (self._emit("begin_turn_with_preroll"),)
        elif self.state == "capturing":
            if voice:
                self.last_voice = now
            if now - self.first_voice >= self.max_turn or (not voice and now - self.last_voice >= self.silence):
                self.last_activity = now
                if self.last_voice - self.first_voice < self.minimum:
                    self.state = "listening"
                    return (self._emit("discard_noise_keep_listening"),)
                self.state = "recognizing"
                return (self._emit("transcribe_turn_keep_mic_open"),)
        elif self.state in {"recognizing", "speaking"}:
            if near_end is not True:
                self.interrupt_since = None
            elif self.interrupt_since is None:
                self.interrupt_since = now
            elif now - self.interrupt_since >= self.minimum:
                old = self._emit("stop_speech" if self.state == "speaking" else "cancel_cancellable_turn")
                self.generation += 1
                self.state = "capturing"
                self.first_voice, self.last_voice = self.interrupt_since, now
                self.interrupt_since = None
                return old, self._emit("begin_turn_with_preroll")
        return ()

    def respond(self, token, spoken_reply, now):
        if token != self.generation or self.state != "recognizing":
            return None
        self.state = "speaking" if spoken_reply else "listening"
        self.last_activity = now
        self.interrupt_since = None
        return self._emit("speak" if spoken_reply else "listen")

    def speech_done(self, token, now):
        if token != self.generation or self.state != "speaking":
            return None
        self.state = "listening"
        self.last_activity = now
        self.interrupt_since = None
        return self._emit("listen")
