"""Local voice-settings plans. Parsing and confirmation never write config."""
from dataclasses import dataclass
from copy import deepcopy
import re
import unicodedata
from urllib.parse import urlsplit

from core.steward_defaults import CONFIG_KEY, MediaDefaults, player_path, validate_template
from core.media_clients import installed_client
from core.speech_notifier import SPEECH_STYLE_OPTIONS


def _word(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).strip(
        "，,。！？!?：:「」“”\"").casefold()


@dataclass(frozen=True)
class Plan:
    key: str
    old: object
    new: object
    label: str
    before: str
    after: str
    runtime: bool = False
    notice: str = ""
    verify_exe: str = ""

    def preview(self):
        return f"{self.label}：{self.before} → {self.after}。\n保存这项更改吗？" + (
            "\n" + self.notice if self.notice else "")

    def current(self, getter):
        return getter(self.key, None) == self.old and (not self.verify_exe or bool(player_path(self.verify_exe)))


@dataclass(frozen=True)
class Page:
    name: str
    message: str = ""


@dataclass(frozen=True)
class Choices:
    plans: tuple


PAGES = {
    "通用": "通用 通用设置 外观 主题 热键 快捷键 开机自启动 自启动 关闭按钮 关闭行为 麦克风热键 hud 界面语言 配置导入 导出配置",
    "智能管家": "智能管家 默认应用 默认播放器 播放器 搜索网址 默认网址 默认观影应用 视频浏览器",
    "宠物助手": "宠物助手 萌宠 桌宠 作息 休息提醒 自动定位 地理位置 位置 家庭住址 公司地址 工作地点 工作位置 宠物音色 语音播报 软件别名 热点提示",
    "语音识别": "语音识别 识别 模型管理 离线模型 本地识别 模型下载 下载模型 删除模型 麦克风 输入设备 录音设备 音频识别 语音识别模型",
    "一体化": "一体化 全能 音频直出 omni",
    "模式管理": "模式管理 场景 通用模式 自定义模式 模式提示词",
    "AI 接口": "ai接口 ai供应商 api api接口 apikey 密钥 访问令牌 账号密码 大模型 接入方式 翻译模型 整理模型 api地址 接口地址 baseurl base_url",
    "AI 记忆与联网": "ai记忆与联网 ai记忆 记忆与联网 联网 实时工具 搜索接口 搜索密钥 和风天气",
}
_SENSITIVE = re.compile(r"api\s*key|secret\s*key|密钥|访问令牌|密码|访问凭证|base[ _-]?url", re.I)
_PRIVATE_LOCATION = re.compile(r"(?:工作|公司|家庭|住家|住宅)(?:地点|地址|位置)|家庭住址", re.I)


def private_setting_request(source):
    return (bool(re.search(r"设置|修改|改成|更改|调到|设为|切换|绑定|启用|关闭|保存|更新|查看|显示|输出|读出", source))
            and bool(_SENSITIVE.search(source) or _PRIVATE_LOCATION.search(source)))


@dataclass(frozen=True)
class Rule:
    key: str
    page: str
    aliases: tuple
    default: object
    values: object = None
    span: tuple = ()
    unit: str = ""
    runtime: bool = False

    def display(self, value):
        if self.span:
            factor = self.span[2] if len(self.span) > 2 else 1
            return f"{float(value) / factor:g}{self.unit}" if isinstance(value, (int, float)) else "未设置"
        if self.values:
            return next((label for label, result in self.values.items() if result == value), "默认")
        return str(value or "未设置")


_BOOL = dict(开启=True, 关闭=False, 打开=True, 启用=True, 停用=False, 开=True, 关=False, 是=True, 否=False)


def _toggle(key, page, names, default, runtime=False):
    return Rule(key, page, tuple(names.split()), default, _BOOL, runtime=runtime)


def _enum(key, page, names, default, values, runtime=False):
    return Rule(key, page, tuple(names.split()), default, values, runtime=runtime)


def _num(key, page, names, default, low, high, unit="", factor=1, runtime=False):
    return Rule(key, page, tuple(names.split()), default, span=(low, high, factor), unit=unit, runtime=runtime)


_PET, _GENERAL, _ASR = "宠物助手", "通用", "语音识别"
_RULES = (
    _toggle("sound_feedback", _GENERAL, "提示音 录音提示音 操作提示音 声音反馈", True, True),
    _toggle("auto_input", _GENERAL, "自动输入 自动上屏", True),
    _toggle("edit_before_input", _GENERAL, "输入前确认 上屏前确认 编辑确认", False),
    _toggle("copy_result_clipboard", _GENERAL, "复制识别结果 自动复制 自动复制到剪贴板", False),
    _toggle("wechat_reliable_input", _GENERAL, "微信稳定输入 微信可靠输入", True),
    _toggle("correction_homophone_enabled", _GENERAL, "同音纠错 同音字纠错", True, True),
    _toggle("ignore_system_audio", _ASR, "忽略系统声音 忽略系统音频", True),
    _toggle("long_recording_enabled", _ASR, "长录音分段 长录音处理 长时间录音", True),
    _toggle("long_recording_keep_audio", _ASR, "保留长录音 保存长录音 保留原始长录音", True),
    _toggle("hotspot_digest_enabled", _PET, "热点提示 热点推送 热点新闻推送 每日热点", False),
    _toggle("automatic_greetings_enabled", _PET, "自动问候 作息问候 宠物问候", True),
    _toggle("work_break_enabled", _PET, "休息提醒 工作休息提醒 久坐提醒", True),
    _toggle("video_activity_detection_enabled", _PET, "视频活动检测 视频播放检测", True),
    _toggle("weekend_advice_enabled", _PET, "周末建议 周末出游建议", True),
    _toggle("extreme_weather_alerts_enabled", _PET, "极端天气提醒 极端天气提示", True),
    _toggle("automatic_location_enabled", _PET, "自动定位 自动更新位置 系统定位", True, True),
    _toggle("network_location_fallback_enabled", _PET, "网络定位 允许网络定位 网络定位降级", False, True),
    _toggle("voice_input_status_announcement_enabled", _PET, "输入状态播报 识别状态播报 录音状态播报 状态播报", False),
    _toggle("followup_voice_announcement_enabled", _PET, "追问播报 追问语音播报 跟进播报", True),
    _toggle("operation_result_voice_announcement_enabled", _PET, "操作结果播报 操作播报 提示语音", False),
    _toggle("schedule_operation_voice_announcement_enabled", _PET, "日程操作播报 备忘操作播报", False),
    _toggle("timer_voice_announcement_enabled", _PET, "到时播报 日程到时播报 倒计时播报 专注播报", True),
    _toggle("companion_voice_announcement_enabled", _PET, "热点播报 慰问播报 问候播报 热点和慰问播报", True),
    _toggle("app_ai_correction_enabled", _PET, "应用名称纠错 软件名称纠错", True),
    _enum("theme_mode", _GENERAL, "主题 界面主题 深色模式", "system",
          {"夜晚": "night", "白天": "day", "跟随系统": "system", "深色": "night", "浅色": "day",
           "夜间模式": "night", "深色模式": "night", "浅色模式": "day", "系统": "system"}, True),
    _enum("ui_lang", _GENERAL, "界面语言 界面显示语言", "zh_CN",
          {"中文": "zh_CN", "简体中文": "zh_CN", "英语": "en_US", "英文": "en_US", "english": "en_US"}),
    _enum("translate_target", _GENERAL, "翻译目标语言 翻译语言 目标语言", "en",
          {"英语": "en", "英文": "en", "中文": "zh", "日语": "ja", "韩语": "ko",
           "法语": "fr", "德语": "de", "西班牙语": "es", "俄语": "ru"}, True),
    _enum("window_close_action", _GENERAL, "关闭按钮 关闭方式 关闭行为", "ask",
          {"每次询问": "ask", "直接最小化到托盘": "minimize", "直接退出软件": "exit",
           "最小化": "minimize", "直接退出": "exit", "询问": "ask"}),
    _enum("companion_mode", _PET, "宠物模式 萌宠模式 互动模式", "normal",
          {"正常模式": "normal", "吐槽模式": "roast", "安抚模式": "comfort",
           "正常": "normal", "吐槽": "roast", "嘲讽": "roast", "安抚": "comfort"}),
    _enum("timer_voice_style", _PET, "播报音色 提示音色 音色", "natural",
          {**{label: key for key, label in SPEECH_STYLE_OPTIONS}, "晓晓": "natural", "晓伊": "gentle",
           "活力女声": "bright", "云希": "calm", "慧慧": "offline", "本地离线": "offline"}),
    _enum("hud_position", _GENERAL, "hud位置 状态条位置 悬浮条位置", "top_center",
          {"上方居中": "top_center", "下方居中": "bottom_center", "左上角": "top_left",
           "右上角": "top_right", "左下角": "bottom_left", "右下角": "bottom_right"}, True),
    _num("hud_font_size", _GENERAL, "hud字号 hud字体 悬浮条字号", 14, 11, 45, "", runtime=True),
    _num("hud_base_height_ratio", _GENERAL, "hud基础高度 悬浮条基础高度", .075, 3.5, 9.5, "%", .01, True),
    _num("hud_max_height_ratio", _GENERAL, "hud最大高度 悬浮条最大高度", .10, 4, 10, "%", .01, True),
    _num("hud_max_width_ratio", _GENERAL, "hud最大宽度 悬浮条最大宽度", .80, 30, 90, "%", .01, True),
    _num("popup_opacity", _GENERAL, "弹窗不透明度 hud不透明度 不透明度", .71, 30, 100, "%", .01, True),
    _num("pet_size", _PET, "宠物大小 萌宠大小 桌宠大小", 138, 96, 480, "像素", runtime=True),
    _num("work_minutes", _PET, "连续使用时长 工作时长 休息提醒间隔", 60, 5, 240, "分钟"),
    _num("rest_minutes", _PET, "休息时长 有效休息时长", 5, 1, 60, "分钟"),
    _num("work_break_repeat_minutes", _PET, "再次提醒间隔", 15, 5, 120, "分钟"),
    _num("location_refresh_minutes", _PET, "位置更新间隔 定位更新间隔", 10, 5, 120, "分钟", runtime=True),
    _num("location_match_radius_meters", _PET, "地点匹配半径 位置匹配半径", 1000, 300, 3000, "米", runtime=True),
    _num("long_recording_segment_minutes", _ASR, "长录音分段时长 长录音分段时间", 3, .5, 5, "分钟"),
    Rule("hotspot_digest_time", _PET, ("热点提示时间", "热点推送时间"), "09:30"),
    Rule("weekend_advice_time", _PET, ("周末建议时间", "周末出游建议时间"), "09:00"),
)
_ALIASES = {key: rule for rule in _RULES for key in rule.aliases}

_MOVIE_PRESETS = {
    "爱奇艺": ("爱奇艺", "https://so.iqiyi.com/so/q_{query}"),
    "腾讯视频": ("腾讯视频", "https://v.qq.com/x/search/?q={query}"),
    "优酷": ("优酷", "https://so.youku.com/search_video/q_{query}"),
}
_PLAYER_FIELDS = {
    "默认观影应用": ("movie", "source"), "默认电影应用": ("movie", "source"), "默认观影来源": ("movie", "source"),
    "默认电影搜索网站": ("movie", "website"), "默认观影网站": ("movie", "website"), "默认电影站": ("movie", "website"),
    "默认音乐搜索网站": ("music", "website"), "默认音乐网站": ("music", "website"),
    "默认资源搜索网站": ("resource", "website"), "默认资源网站": ("resource", "website"),
    "默认视频播放器": ("movie", "app"), "默认电影播放器": ("movie", "app"), "视频播放器": ("movie", "app"),
    "默认音乐播放器": ("music", "app"), "默认音频播放器": ("music", "app"), "音乐播放器": ("music", "app"),
    "默认网页浏览器": ("browser", "app"), "默认浏览器": ("browser", "app"), "网页浏览器": ("browser", "app"),
    "电影播放优先级": ("movie", "priority"), "电影播放来源": ("movie", "priority"),
    "音乐播放优先级": ("music", "priority"), "音乐播放来源": ("music", "priority"),
}


def _number(raw):
    raw = raw.replace("百分之", "").strip()
    match = re.fullmatch(r"(.+?)(?:%|号|像素|分钟|米)?", raw)
    value = match.group(1) if match else raw
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value)
    cn = "零一二三四五六七八九"
    value = value.replace("两", "二")
    if not re.fullmatch(r"[零一二三四五六七八九十百千]+", value):
        raise ValueError
    if not any(c in value for c in "十百千"):
        return float("".join(str(cn.index(c)) for c in value))
    total, pending = 0, None
    for char in value:
        if char in cn:
            pending = cn.index(char)
        else:
            total += (pending if pending is not None else 1) * {"十": 10, "百": 100, "千": 1000}[char]
            pending = None
    return float(total + (pending or 0))


def _time(raw):
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", raw)
    if match:
        return f"{int(match.group(1)):02}:{int(match.group(2)):02}"
    match = re.fullmatch(r"(上午|下午|早上|中午|晚上)?([0-9零一二两三四五六七八九十]{1,3})(?:点|时)(半|[0-9零一二三四五六七八九十]{1,3}分?)?", raw)
    if not match:
        raise ValueError
    part, hour, minutes = match.groups()
    hour = int(_number(hour))
    minute = 30 if minutes == "半" else int(_number(minutes.removesuffix("分"))) if minutes else 0
    if part in {"下午", "中午", "晚上"} and hour < 12:
        hour += 12
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        raise ValueError
    return f"{hour:02}:{minute:02}"


def _page(source):
    normalized = _word(source)
    if _SENSITIVE.search(source):
        return "AI 接口"
    if _PRIVATE_LOCATION.search(source):
        return _PET
    for name, aliases in PAGES.items():
        if normalized == _word(name) or normalized in aliases.split():
            return name
    candidates = [(len(alias), name) for name, aliases in PAGES.items()
                  for alias in aliases.split() if len(alias) >= 2 and alias in normalized]
    return max(candidates, default=(0, "通用"))[1]


def _assignment(text):
    # Reverse form: 把「爱奇艺」设为「默认观影应用」.
    match = re.fullmatch(r"(?:把|将)?(.{1,300}?)(?:设置为|设置成|设为|设成|定为|更改为|修改为|改成|改为|换成|调整为|调到|调成|调为|切换到|切换为)(.{1,600})", text)
    if match:
        left, right = match.groups()
        left = re.sub(r"^(?:把|将|设置|调整|修改)", "", left)
        if _word(right) in (_PLAYER_FIELDS.keys() | _ALIASES.keys()) and _word(left) not in (
                _PLAYER_FIELDS.keys() | _ALIASES.keys()):
            return right, left
        return left, right
    match = re.fullmatch(r"(打开|开启|启用|关闭|停用|禁用)(.{1,40})", text)
    if match and _word(match.group(2)) in _ALIASES:
        return match.group(2), "关闭" if match.group(1) in {"停用", "禁用"} else match.group(1)
    match = re.fullmatch(r"(?:以后(?:默认)?|默认)用(.{1,35}?)(?:看电影|观影)", text)
    if match:
        return "默认观影应用", match.group(1)
    return None


class VoiceSettings:
    def __init__(self, getter=None):
        self.get = getter or (lambda _key, fallback=None: fallback)

    def _rule(self, rule, raw):
        lookup = _word(raw)
        try:
            if rule.span:
                low, high, factor = rule.span
                number = _number(lookup)
                if (not low <= number <= high or
                        (factor == 1 and rule.key != "long_recording_segment_minutes" and number % 1)):
                    raise ValueError
                new = int(number) if factor == 1 and number.is_integer() else round(number * factor, 5)
            elif rule.values:
                new = {_word(name): value for name, value in rule.values.items()}[lookup]
            else:
                new = _time(lookup)
        except (KeyError, ValueError):
            detail = (f"可用范围是 {rule.span[0]}–{rule.span[1]}{rule.unit}。" if rule.span else
                      "可选：" + "、".join(tuple(rule.values)[:6]) + "。" if rule.values else
                      "请说如「下午六点半」或「18:30」。")
            return Page(rule.page, f"没有改动{rule.aliases[0]}。{detail}")
        old = deepcopy(self.get(rule.key, None))
        note = ""
        if rule.key == "ui_lang":
            note = "界面语言在下次启动时生效。"
        elif rule.key == "network_location_fallback_enabled" and new:
            note = "当系统定位不可用时可能会联网获取近似位置。"
        elif rule.key == "timer_voice_style" and new != "offline":
            note = "所选音色需要联网播报。"
        return Plan(rule.key, old, new, rule.aliases[0], rule.display(rule.default if old is None else old),
                    rule.display(new), rule.runtime, note)

    def inspect(self, text, launcher=None):
        source = str(text or "").strip(" ，,。！？!?")
        if private_setting_request(source):
            return Page(_page(source), "这项设置请在对应页面手动填写或确认，不会根据这句话读出或写入设置。")
        if not source or len(source) > 950 or re.match(r"^(?:不要|别|取消|为什么|如何|怎么|什么|是不是)", source):
            return None
        source = re.sub(r"^(?:我想|我要)(?=把|将|设置|调整|修改)", "", source)
        compact = _word(source)
        if compact in {"设置", "打开设置", "进入设置", "总设置", "打开总设置"}:
            return Page("通用")
        m = re.fullmatch(r"(?:打开|进入|查看|带我去|跳到)(.{1,50}?)(?:设置|选项|配置)", source)
        if m:
            return Page(_page(m.group(1)))
        if compact in {"设置帮助", "哪些设置可以语音修改", "管家怎么设置"}:
            return Page("通用", "可说「关闭热点推送」「把 HUD 字号调到 30」「把爱奇艺设为默认观影应用」。"
                        "设置会先预览；其他选项可说「打开某某设置」。")
        # Recognize sensitive setting requests before any reusable previews.
        changing = bool(re.search(r"设置|修改|改成|更改|调到|设为|切换|绑定|启用|关闭|保存|更新|删除|下载", source))
        if re.match(r"^(?:下载|删除|卸载)(?:.{0,16})模型", source):
            return Page("语音识别", "请在模型管理中检查并确认，没有自动下载或删除。")
        pair = _assignment(source)
        if pair:
            name, value = pair
            normalized = _word(name)
            if normalized in _ALIASES:
                return self._rule(_ALIASES[normalized], value)
            if normalized in _PLAYER_FIELDS:
                return self._media(normalized, value.strip(" ，,。！？!?「」“”\""), launcher)
            if any(token in normalized for token in ("设置", "模式", "热键", "识别", "模型", "接口", "自启动", "位置", "麦克风", "提示词", "应用", "网址")):
                return Page(_page(name), "这项设置需要从页面选择，没有改动。")
        normalized = re.sub(r"^(?:开启|打开|启用|关闭|下载|删除|修改|更换|设置)", "", compact)
        if changing and (normalized in {"开机自启动", "自启动", "离线模型", "识别模型", "麦克风", "录音设备"}):
            return Page(_page(normalized), "这项设置请在对应页面选择或确认，没有改动。")
        return None

    def _media(self, label, raw, launcher):
        kind, target = _PLAYER_FIELDS[label]
        value = _word(raw)
        old = deepcopy(self.get(CONFIG_KEY, None))
        profile = dict(old) if isinstance(old, dict) else {}
        before = MediaDefaults(profile)
        if target in {"source", "website"}:
            preset = _MOVIE_PRESETS.get({"iqiyi": "爱奇艺", "youku": "优酷"}.get(value, value)) if kind == "movie" else None
            if preset and target == "source":
                name, link = preset
                executable = installed_client(name)
                profile.update({kind + "_url": link, kind + "_site_name": name,
                                kind + "_player": str(executable) if executable else "",
                                kind + "_web_first": not bool(executable)})
                previous = (before.sites[kind].name if kind in before.sites else
                            "已选播放器" if before.players.get(kind) else "未设置")
                return Plan(CONFIG_KEY, old, profile, label, previous, name,
                            notice=("优先使用本机客户端搜索/播放；客户端不可用时才回退同平台网页。"
                                    if executable else "本机暂未识别到可用客户端；执行时仍先检查客户端，再回退该平台网页。")
                                   + "仅影响 VoxAI，不修改 Windows 默认应用。",
                            verify_exe=str(executable) if executable else "")
            if preset or target == "website":
                if value in {"清空", "不设置", "关闭", "恢复默认"}:
                    name, link = "", ""
                elif preset:
                    name, link = preset
                elif value.startswith("https://"):
                    try:
                        link = validate_template(raw)
                    except ValueError:
                        return Page("智能管家", "无法验证搜索网址，请在页面填写 HTTPS 模板，并保留一个 {query}。")
                    name = (urlsplit(link).hostname or "")[:32]
                else:
                    return Page("智能管家", "没有可靠识别出该站点，请在总设置中填写其搜索地址。")
                profile.update({kind + "_url": link, kind + "_site_name": name})
                if kind in {"movie", "music"} and (target == "source" or not link):
                    profile[kind + "_web_first"] = bool(link)
                return Plan(CONFIG_KEY, old, profile, "默认电影搜索网站" if kind == "movie" else label,
                            before.sites[kind].name if kind in before.sites else "未设置",
                            name or "未设置", notice=("今后电影优先用该网站搜索；不修改 Windows 默认播放器。"
                                                   if link and target == "source" else "只影响 VoxAI。"))
            target = "app"
        if target == "priority":
            if value not in {"网站优先", "本机优先"} or (value == "网站优先" and kind not in before.sites):
                return Page("智能管家", "请选择「本机优先」；设置搜索网站后也可选择「网站优先」。")
            profile[kind + "_web_first"] = value == "网站优先"
            return Plan(CONFIG_KEY, old, profile, label, "网站优先" if kind in before.web_first else "本机优先", raw)
        from pathlib import Path
        old_name = Path(before.players[kind]).stem if before.players.get(kind) else "跟随系统"

        def plan(exe, name):
            after = {**profile, kind + "_player": exe}
            if _PLAYER_FIELDS[label][1] == "source":
                after[kind + "_web_first"] = False
            return Plan(CONFIG_KEY, old, after, label, old_name, name,
                        notice="仅限 VoxAI，不改 Windows 默认应用。", verify_exe=exe)

        if value in {"跟随系统", "系统默认", "恢复默认"}:
            return plan("", "跟随系统")
        if launcher is not None:
            paths = {}
            for match in launcher.find(raw, limit=6):
                if match.score >= .88:
                    exe = player_path(match.entry.target)
                    if exe is not None:
                        paths.setdefault(str(exe).casefold(), plan(str(exe), match.entry.name[:50]))
            plans = tuple(paths.values())
            if len(plans) == 1:
                return plans[0]
            if plans:
                return Choices(plans[:5])
        return Page("智能管家", "没有找到可作为默认项的已安装程序。可在页面选择确切的 .exe。")
