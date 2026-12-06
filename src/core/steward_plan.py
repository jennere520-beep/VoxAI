"""Typed boundary between conversational planning and desktop side effects."""
from dataclasses import dataclass
import json
import re
import hashlib
from pathlib import Path
import sys

from core.steward_dialogue import music_request, non_action, plain, song_reference


_RECOMMEND = r"推荐|安利|你选|你挑|挑(?:一)?(?:部|个)|选(?:一)?(?:部|个)|找(?:一)?(?:部|个)|有什么|有没有|哪(?:一)?部"
_FILM = r"电影|影片|片子|看哪(?:一)?部|(?:科幻|喜剧|悬疑|动画|动作|恐怖|剧情|爱情|纪录)片"
_VETO = r"不(?:要|用|必|需要|准|想|打算)|别|先不|暂不|只(?:想|要)?(?:推荐|找|看看)"
_AUTO = r"(?:然后|接着|(?:选|挑)(?:好|完|定)(?:之后|了)?|推荐完(?:之后|了)?|找到(?:之后|了)?|就|直接|马上|顺便|并且|并|再)[，,\s]*(?:给我|帮我|替我|把(?:它|这部片(?:子)?|那部片(?:子)?)|用(?:默认)?播放器|直接|立刻|马上|就|可以|请你|打开|开始|并|和|、|\s){0,10}(?:播(?:放)?|开播|放出来|放映|放给我看|放|开始看|打开看|观看)"
_RISK = re.compile(r"删除|销毁|永久清空|清空.{0,10}(?:盘|文件|文档)|清理.{0,12}(?:磁盘|文件)|关机|重启电脑|"
                   r"安装|提权|绕过权限|偷偷|不经授权|不经允许|付费|下单|转账|"
                   r"(?:发送|发出).{0,16}(?:地址|消息|邮件|信息|密钥|去)|记住.{0,8}(?:密码|密钥)")

PLAN_ACTIONS = frozenset({
    "chat", "clarify", "cancel", "recommend_movie", "recommend_play", "play_movie", "play_song",
    "music_pick", "music_control", "film_feedback", "file_find", "file_open", "app_open", "app_close",
    "web_open", "web_link", "timer", "focus", "schedule_add", "memo_add", "weather", "news",
    "volume_get", "volume_set", "volume_step", "mute", "unmute", "brightness_get", "brightness_set",
    "brightness_step", "chat_start", "chat_stop", "confirm_risk", "unsupported",
})


@dataclass(frozen=True)
class FilmIntent:
    autoplay: bool
    genre: str = ""


@dataclass(frozen=True)
class SafeStep:
    action: str
    utterance: str


_SPAN = re.compile(r'《[^》]*》|「[^」]*」|“[^”]*”|"[^"]*"')
_JOIN = re.compile(r"[，,。；;]?\s*(?:(?:然后|接着|随后)\s*(?:再\s*)?|之后\s*(?:再\s*|(?=把|帮我|给我|取消|关闭|打开))|"
                   r"再(?=查|看|设|开|记|做|告诉|给我|帮我|把|将|取|关|解|调|恢)|"
                   r"并(?:且)?(?=把|将|调整|调节)|"
                   r"顺便(?=查|看|设|开|给我|帮我|把|将|取|关|解|调|恢))\s*|"
                   r"[，,；;]\s*(?=(?:(?:把|将)[^，,；;]{0,8}静音[^，,；;]{0,5}(?:关|解除|取消)|(?:解除|取消|关闭)[^，,；;]{0,8}静音|"
                   r"(?:(?:把|将|调整|调节|设置|调高|调低|调大|调小)[^，,；;]{0,7})?(?:系统|电脑)?(?:的)?(?:音量|声音)))")
_VOLUME_QUALIFIER = r"(?:系统|电脑|扬声器)?(?:的)?(?:音量|声音)"
_VOLUME_TAIL = re.compile(rf"(?=(?:(?:把|将|调整|调节|设置|调高|调低|调大|调小)[\s]*{_VOLUME_QUALIFIER}|"
                          rf"{_VOLUME_QUALIFIER}(?:调|设|改|降低|提高)))")
_VOLUME_PENDING = re.compile(rf"(?:(?:调整|调节|调|设置|设定)(?:一下)?{_VOLUME_QUALIFIER}|(?:把|将)?{_VOLUME_QUALIFIER}(?:调整|调节|调|设置)(?:一下)?)(?:大小|高低)?(?:一下|吧)?")
_VOLUME_ACTION_START = re.compile(
    rf"^(?:(?:把|将)?{_VOLUME_QUALIFIER}(?:往上|往下|调|设|改|降低|提高|增加|减少|响|小|加|减|开到|保持)|"
    rf"(?:调大|调高|提高|调小|调低|降低|增加|减少|设置|调整|调节){_VOLUME_QUALIFIER})")


def volume_followup(value):
    """Only an explicit volume change may fill a missing parameter."""
    from core.steward_system import system_phrase
    from core.steward_intents import request_text

    text = request_text(plain(value))
    if non_action(text) or _RISK.search(text):
        return None
    if re.fullmatch(r"(?:百分之)?(?:\d{1,3}|[零一二两三四五六七八九十百]+|一半)\s*%?", text):
        text = "系统音量调到" + text
    elif re.fullmatch(r"(?:调大|调高|提高|调小|调低|降低|大|小|响)(?:一点|一些|点)?|(?:调到|设为)(?:百分之)?[0-9零一二三四五六七八九十百]+\s*%?", text):
        if text.startswith(("大", "小")):
            text = "调" + text
        text = "系统音量" + text
    plan = system_phrase(text)
    if plan is not None and plan.key == "volume" and plan.operation in {"set", "step", "mute", "unmute"}:
        if (plan.operation in {"mute", "unmute"} or _VOLUME_ACTION_START.match(text)) and not re.search(
                r"[，,；;。]|然后|随后|接着|顺便|播放|打开软件|关机|如果|不要|不用|别", text):
            return SafeStep("system", text)
    return None


def _step_pieces(source):
    outside, cursor = [], 0
    for span in _SPAN.finditer(source):
        outside.append((cursor, span.start()))
        cursor = span.end()
    outside.append((cursor, len(source)))
    cuts = [(a + m.start(), a + m.end()) for a, b in outside for m in _JOIN.finditer(source[a:b])]
    pieces, start = [], 0
    for a, b in (*cuts, (len(source), len(source))):
        pieces.append(source[start:a].strip(" ，,。；;"))
        start = b
    return pieces


def bounded_sequence(text):
    """Classify at most two explicit typed steps; never execute during preview."""
    from core.local_assistant_public_impl import parse_duration_seconds
    from core.smart_steward import named_viewing_request, viewing_command
    from core.steward_intents import request_text, website_request
    from core.steward_system import system_phrase
    from core.weather_service import steward_weather_request

    source = plain(text)
    if not 1 <= len(source) <= 220 or non_action(source):
        return None
    pieces = _step_pieces(source)
    if len(pieces) < 2:
        # ASR can return two commands with no punctuation or conjunction.
        # Only split a clear volume suffix after a recognised media request.
        masked = _SPAN.sub(lambda m: " " * len(m[0]), source)
        for join in _VOLUME_TAIL.finditer(masked):
            left, right = source[:join.start()].strip(" ，,；;"), source[join.end():].strip()
            if re.search(r"(?:把|将)[^，,；;]{0,12}$", _SPAN.sub("", left)):
                continue  # Do not strip a device/application qualifier off a volume request.
            if left and (music_request(request_text(left)) or named_viewing_request(left)) and (
                    _VOLUME_PENDING.fullmatch(right) or volume_followup(right)):
                pieces = [left, right]
                break
    if len(pieces) < 2 or not pieces[0]:
        return None

    def leaf(value):
        value = request_text(value.removeprefix("先"))
        outside = _SPAN.sub("〔作品〕", value)
        if not value or non_action(outside) or _RISK.search(outside):
            return None
        if named_viewing_request(value):
            return SafeStep("movie", value)
        if (music := music_request(value)) is not None and music.action in {"title", "shuffle", "artist", "style", "choose", "suggest"}:
            return SafeStep("music", value)
        if (plan := system_phrase(outside)) is not None and plan.operation != "invalid":
            return SafeStep("system", value) if outside == value else None
        if (re.fullmatch(r"(?:开始|开|设置|设|做)?(?:个|一个|一轮)?(?:倒计时|计时(?:器)?|专注).{1,40}", value)
                or re.fullmatch(r"(?:开始|开|设置|设|做)?(?:个|一个|一轮)?[0-9零〇一二两三四五六七八九十百半][^，。]{0,28}(?:倒计时|计时(?:器)?|专注)", value)) and parse_duration_seconds(value):
            return SafeStep("timer", value)
        site = website_request(value)
        if site is not None and site.verb == "link" and site.url:
            return SafeStep("link", value)
        if steward_weather_request(value) and not re.search(r"文件|下载|设置|搜|打开", value):
            return SafeStep("weather", value)
        # Require the catalogue to identify the app at execution time. No paths
        # or URLs may be smuggled through this batch route.
        if (re.fullmatch(r"(?:打开|启动|运行|唤起)[^:\\/<>&|\r\n]{2,35}", value)
                and not re.search(r"设置|磁盘管理|音量|亮度|文件|网页|网站|网址|播放|目录|专注|计时|电影|提醒", value)):
            return SafeStep("app", value)
        return None

    if _RISK.search(_SPAN.sub("〔作品〕", source)):
        return ()
    first = leaf(pieces[0])
    if first is None:
        if viewing_command(pieces[0]) and any((step := leaf(p)) is not None and step.action == "system" for p in pieces[1:]):
            return ()  # A missing movie name must not swallow a system action.
        return None  # Leave specialized media and desktop shortcuts alone.
    if len(pieces) == 2 and first.action in {"movie", "music"}:
        tail = request_text(pieces[1])
        if _VOLUME_PENDING.fullmatch(tail):
            return first, SafeStep("volume_pending", tail)
        if volume := volume_followup(tail):
            return first, volume
    if first.action == "music" and not any(volume_followup(p) for p in pieces[1:]):
        if any(re.search(r"音量|静音|声音(?:调|设|改)", _SPAN.sub("", p)) for p in pieces[1:]):
            return ()  # Unavailable per-app/device controls must never adjust global volume.
        return None  # e.g. artist followed by a song; keep the existing music parser.
    if len(pieces) != 2 or (second := leaf(pieces[1])) is None:
        return ()  # Explicit continuation, but not a safe supported pair.
    if "music" in {first.action, second.action} and {first.action, second.action} != {"music", "system"}:
        return None  # Keep multi-clause speech, e.g. artist plus song, on its media route.
    return first, second


def film_intent(text, tags=()):
    """Bind 'choose a film, then play' to the actual selected title."""
    source = plain(text)
    phrasing = re.sub(r"[《「“\"][^》」”\"]{1,100}[》」”\"]", "〔作品〕", source)
    if (non_action(source) or not re.search(_RECOMMEND, phrasing) or not re.search(_FILM, phrasing)
            or re.search(r"怎么|如何|教程|这句|只解释|录入|翻译|如果|假如|据说|帮别人|记个备忘|提醒我|"
                         r"小说|书名|歌词|文件|软件|游戏|设置|价钱|推荐(?:一部)?〔作品〕", phrasing)):
        return None
    if re.search(r"我说的是|我只是在|你知道什么是|是什么电影", phrasing):
        return None
    eligible = bool(re.search(_AUTO, phrasing)) and not re.search(
        _VETO + r".{0,10}(?:打开|播|播放|开播|放|看)", phrasing)
    if re.search(r"打开(?!(?:并|和|后|然后|播放|看|观看|电影|影片|片子|本机|它|这部|那部|[，,\s]|$))", phrasing):
        eligible = False  # “打开微信” isn't authorization to play a film.
    if re.search(r"\bhttps?://|〔作品〕", phrasing):
        eligible = False  # A named or pasted source must use its own tool.
    return FilmIntent(eligible, next((tag for tag in tags if tag in phrasing), ""))


@dataclass(frozen=True)
class ProposedPlan:
    action: str
    target: str
    detail: str
    number: int | None


def validate_plan(raw, utterance, *, candidate=""):
    """Return only a proposal. No model payload can grant authority."""
    if not isinstance(raw, str) or len(raw) > 1024:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(value, dict) or set(value) != {"a", "t", "q", "n"}:
        return None
    action, target, detail, number = (value[k] for k in ("a", "t", "q", "n"))
    if (not isinstance(action, str) or action not in PLAN_ACTIONS
            or any(not isinstance(v, str) or len(v) > 120 or re.search(r"[\x00-\x1f<>|]", v) for v in (target, detail))
            or number is not None and (type(number) is not int or not -100 <= number <= 1440)):
        return None
    source = plain(utterance)
    if (non_action(source) or re.search(r"只想知道|解释|如何|怎么|教程|这句|台词|如果|假如", source)) and action not in {
            "chat", "cancel", "clarify", "unsupported"}:
        return None
    if _RISK.search(source) and action not in {"chat", "confirm_risk", "unsupported", "cancel", "clarify"}:
        return None
    if action == "recommend_play":
        expected = film_intent(source)
        if target or number is not None or not expected or not expected.autoplay:
            return None
    if action in {"file_find", "file_open", "app_open", "app_close", "web_open", "web_link", "play_movie", "play_song"}:
        if not target or (target.casefold() not in source.casefold() and target != candidate):
            return None
        if re.search(r"[/\\]|://", target):
            return None
    if action in {"play_movie", "play_song"} and target != candidate:
        hints = re.sub(r"[《「“\"][^》」”\"]{1,100}[》」”\"]", "", source)
        film = bool(re.search(r"电影|影片|片子|电视剧|纪录片|观看|主演|我想看", hints))
        song = bool(re.search(r"听|歌(?:曲)?|演唱", hints) or song_reference(source))
        if (film == song) or (action == "play_movie" and not film) or (action == "play_song" and not song):
            return None
    if action in {"volume_set", "brightness_set"} and (number is None or not 0 <= number <= 100):
        return None
    if action in {"volume_step", "brightness_step"} and (number is None or not 1 <= abs(number) <= 30):
        return None
    if action.startswith(("volume_", "brightness_")) or action in {"mute", "unmute"}:
        from core.steward_system import SystemPlan, system_phrase
        key, op = ("volume", action) if action in {"mute", "unmute"} else action.split("_")
        if target or detail or system_phrase(source) != SystemPlan(key, op, number):
            return None
    return ProposedPlan(action, target, detail, number)


class TrainedPlanWorker:
    """Optional admitted adapter; a result still goes through the user's preview."""
    def __init__(self, worker, system):
        self.worker, self.system = worker, system

    @classmethod
    def installed(cls):
        from core.local_text import LocalTextWorker, asset_root
        if not getattr(sys, "frozen", False):
            return None
        folder = Path(sys._MEIPASS) / "steward_voice"
        try:
            record = json.loads((folder / "plan_manifest.json").read_text("utf-8"))
            if record.get("release_gate") != "passed" or not asset_root():
                return None
            path = folder / "steward-planner-f16.gguf"
            sha, prompt = record["sha256"], record["prompt"]
            if path.is_symlink() or not 100 <= len(prompt) <= 5000:
                return None
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                    return None
            return cls(LocalTextWorker(asset_root(), adapter=path, adapter_sha256=sha), prompt)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def infer_for_preview(self, text, cancelled):
        from core.steward_intents import interpreted_action
        if cancelled() or non_action(text) or _RISK.search(text) or len(text) > 140:
            return None
        try:
            raw = self.worker.complete([
                {"role": "system", "content": self.system},
                {"role": "user", "content": "上下文：无\n语音：" + text}], cancelled, max_tokens=95)
        except Exception:
            return None
        candidate = validate_plan(raw, text)
        action_map = {"file_find": "find_file", "file_open": "open_file", "app_open": "open_app",
                      "app_close": "close_app", "play_movie": "movie", "play_song": "music"}
        if cancelled() or candidate is None or candidate.action not in action_map:
            return None
        return interpreted_action(json.dumps(
            {"action": action_map[candidate.action], "target": candidate.target}, ensure_ascii=False), text)

    def close(self):
        self.worker.close()
