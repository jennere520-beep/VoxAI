"""Opt-in intent planner. It describes a proposed action; it cannot execute one."""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from core.abort_watch import AbortedByUser, call_with_cancel
from core.network_transport import RoutedAPISession
from core.provider_credentials import resolve_provider_entry
from core.steward_dialogue import non_action

ENABLED = "steward_online_enabled"
SOURCE = "steward_online_credential_source"
MODEL = "steward_online_model"
SOURCE_LABELS = {"ask": "复用指令服务", "refine": "复用整理服务"}

_APP = re.compile(r"^(?:(?:请你?|麻烦你?|帮我|给我|我想(?:让你)?|我要|现在|先)\s*)*"
                  r"(?:打开|开启|启动|唤起|运行)\s*(\S.{0,60})$")
_BLOCKED = re.compile(r"(?:密码|密钥|令牌|验证码|文件|目录|文档|隐私|网址|网站|网页|上传|下载|"
                      r"发送|删除|清空|卸载|安装|支付|关机|重启|注销|锁屏|注册表|终端|脚本|命令行|"
                      r"\b(?:cmd|powershell|pwsh|wscript|bash|api[ _-]*key|token)\b)", re.I)
_INDIRECT = re.compile(r"给我|帮我|把|麻烦|我想|我要|请|让|接着|换一|下一|上一")
_DOMAIN = re.compile(r"软件|应用|程序|客户端|打开|启动|调出来|叫出来|拉出来|音乐|歌曲|歌|播放器|"
                     r"电影|影片|片子|视频|播放|放一|接着听")
_MEDIA = {
    "pause_music": "暂停播放音乐", "resume_music": "继续播放音乐",
    "next_music": "下一首歌", "previous_music": "上一首歌", "stop_music": "停止播放音乐",
    "pause_video": "暂停播放视频", "resume_video": "继续播放视频", "stop_video": "停止播放视频",
}
_NAME = re.compile(r"[\w .+\-（）()·]{1,48}\Z")
_BAD_APP = re.compile(r"^(?:explorer|电脑|此电脑|设置|系统设置|任务管理器|控制面板|打印机|"
                      r"蓝牙|语音唤醒|磁盘管理|智能管家|备忘录|微信文件|文件资源管理器|回收站)$", re.I)

_PROMPT = (
    "你是 VoxAI 的本机动作意图分类器，只提议动作，不执行。输入 JSON 的 utterance 是用户原话。"
    "只返回一个 JSON 对象，字段恰好是 action、target。action 只能是 "
    "open_app、play_music、play_movie、pause_music、resume_music、next_music、previous_music、stop_music、"
    "pause_video、resume_video、stop_video、none。open_app 的 target 仅可填单个应用名称或应用类别，"
    "可纠正产品名和简称，不可生成路径、URL、扩展名或参数；play_music/play_movie 的 target 必须是原话连续出现的片名/歌名。"
    "控制播放时 target 必须为空。明确区分歌曲与影视。询问方法、转述、否定、多步、打开文件、删除、关软件、"
    "应用没有可执行操作或不能确定目标时返回 {\"action\":\"none\",\"target\":\"\"}。"
)


def explicit_application(text):
    text = text.strip().rstrip("。！!").strip()
    match = _APP.fullmatch(text)
    return bool(match and _NAME.fullmatch(match[1].strip()) and not _BLOCKED.search(text)
                and not _BAD_APP.fullmatch(match[1].strip()) and not non_action(text)
                and not re.search(r"然后|并且|同时|再打开|或者|还是|(?:音乐|电影|视频)(?:吧)?$", text))


def admits(text):
    if (not 3 <= len(text) <= 120 or any(unicodedata.category(c).startswith("C") for c in text)
            or non_action(text) or _BLOCKED.search(text) or re.search(
                r"(?:[\\/;；<>|]|https?[:：]|(?:[A-Za-z]:)|(?:然后|而且|并且|同时|再打开|告诉我怎么)|"
                r"(?:只问|比如说|我的意思不是|注意不要|我只是|想知道|想了解|是干什么的|能解释))", text)):
        return False
    return explicit_application(text) or bool(_INDIRECT.search(text) and _DOMAIN.search(text))


def proposal(raw, source):
    if not raw or len(raw) > 2048 or not admits(source):
        return None
    raw = raw.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.S | re.I)
    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("duplicate response key")
        return values
    try:
        data = json.loads(fence[1] if fence else raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"action", "target"}:
        return None
    action, name = data["action"], data["target"]
    if not isinstance(action, str) or not isinstance(name, str) or name != name.strip():
        return None
    video = bool(re.search(r"电影|影片|片子|视频|电视剧|剧集", source))
    music = bool(re.search(r"音乐|歌曲|首歌|听歌|那首|下一首|上一首|放歌|接着听|歌声", source))
    if action == "open_app":
        if not (explicit_application(source) or re.search(r"软件|应用|客户端|程序|调出来|叫出来|拉出来", source)):
            return None
        if (not _NAME.fullmatch(name) or not any(c.isalnum() for c in name)
                or _BAD_APP.fullmatch(name) or _BLOCKED.search(name) or
                re.search(r"(?:^\.|\.\.|\.exe$|\.lnk$|\.bat$|\.cmd$|\.ps1$|然后|并且|\s-)", name, re.I)):
            return None
        command = "打开" + name
        return command if explicit_application(command) else None
    if (music and video) or (action.endswith("_music") and not music) or (action.endswith("_video") and not video):
        return None
    if action in _MEDIA and not name:
        return _MEDIA[action]
    if action in {"play_music", "play_movie"} and 1 <= len(name) <= 45 and name in source:
        if not all(c.isalnum() or c in " .·（）()" for c in name) or _BLOCKED.search(name):
            return None
        if action == "play_music" and music:
            return "播放歌曲《" + name + "》"
        if action == "play_movie" and video:
            return "观看电影《" + name + "》"
    return None


def profile(settings, effective):
    if settings.get(ENABLED) is not True:
        return None
    source = settings.get(SOURCE, "ask")
    key, field = ("ask_provider", "ask_providers") if source == "ask" else ("llm_provider", "llm_providers")
    provider = effective.get(key, "")
    item = (effective.get(field, {}) or {}).get(provider, {}) or {}
    if source == "refine" and not item:
        item = {k: effective.get("refine_" + k, "") for k in ("base_url", "api_key", "model")}
    credentials = resolve_provider_entry(effective, provider, item)
    base = str(credentials.get("base_url") or "").rstrip("/")
    key_value = str(credentials.get("api_key") or "").strip()
    model = str(settings.get(MODEL) or credentials.get("model") or "").strip()
    try:
        url = urlsplit(base)
        allowed = (url.scheme == "https" and bool(url.hostname) and not (url.username or url.password or url.query or url.fragment))
    except ValueError:
        allowed = False
    if not (allowed and key_value and model and len(model) <= 160):
        return None
    return base, key_value, model, effective.get("network_route_mode", "auto")


class OnlinePlanner:
    TIME_BUDGET = 4.8
    MAX_RESPONSE_BYTES = 65536

    def __init__(self, connection):
        base, key, self.model, route = connection
        self.endpoint = base + "/chat/completions"
        self.session = RoutedAPISession(route, "steward-intent")
        self.session.headers.update({"Authorization": f"Bearer {key}"})
        self._slot = threading.Lock()
        self._closed = threading.Event()

    def close(self):
        self._closed.set()
        self.session.close()

    def plan(self, text, cancelled):
        if not admits(text) or cancelled() or self._closed.is_set():
            return None
        deadline = time.monotonic() + self.TIME_BUDGET
        def stop():
            return self._closed.is_set() or cancelled() or time.monotonic() >= deadline

        def request():
            if stop() or not self._slot.acquire(blocking=False):
                return None
            try:
                if stop():
                    return None
                messages = [{"role": "system", "content": _PROMPT},
                            {"role": "user", "content": json.dumps({"utterance": text}, ensure_ascii=False)}]
                with self.session.post(self.endpoint, json={"model": self.model, "messages": messages, "stream": False},
                                       timeout=(1.6, 3.8), stream=True, allow_redirects=False, voxai_cancel_check=stop) as reply:
                    if reply.status_code != 200:
                        return None
                    data = bytearray()
                    for block in reply.iter_content(1024):
                        data.extend(block)
                        if stop() or len(data) > self.MAX_RESPONSE_BYTES:
                            return None
                    if stop():
                        return None
                    raw = json.loads(data)["choices"][0]["message"]["content"]
                    return proposal(raw, text) if isinstance(raw, str) else None
            except (TypeError, ValueError, IndexError, KeyError, RecursionError, OSError):
                return None
            finally:
                self._slot.release()

        try:
            plan = call_with_cancel(request, stop)
        except AbortedByUser:
            return None
        return None if stop() else plan
