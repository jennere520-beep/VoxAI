"""Distinguish answering, opening, and media playback before app-name matching."""
from dataclasses import dataclass
import ctypes
import json
import os
import re
import unicodedata

from pathlib import Path
from urllib.parse import quote, urlsplit

from core.steward_defaults import browser_url, player_path


def phrase_key(value):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", str(value or "")).casefold())


_EXPLANATION = re.compile(
    r"^(?:为什么|为何|什么是|如何|怎么|怎样|教我(?:如何|怎么)|告诉我(?:如何|怎么)|解释|如果我|举个例子|假如|不要|别)")


def text_only_request(text):
    return bool((_EXPLANATION.match(text) or re.match(r"^(?:写(?:一份|一段)|只(?:输出|给我)|列出如何)", text)) and
                re.search(r"打开|访问|查找|播放|开启|关闭|设置|启动|执行", text))


def request_text(value):
    text = str(value or "").strip(" ，,。！？!?")
    if _EXPLANATION.match(text):
        return text
    text = re.sub(r"^(?:(?:请问|请|麻烦你|麻烦|能不能|能否|可不可以|可以|能|帮我|帮忙|给我)\s*){1,6}",
                  "", text)
    text = re.sub(r"(?:可以吗|行吗|好吗|好不好|一下吧|吧|吗)$", "", text).strip()
    text = re.sub(r"^((?:打开|关闭|启动|退出|运行))一下\s*", r"\1", text)
    backward = re.fullmatch(r"把(.{1,100}?)(打开|关掉|关闭|播放)(?:一下)?", text)
    if backward:
        return backward.group(2) + backward.group(1)
    return text


def bare_confirmation(value):
    compact = re.sub(r"[\s，,。！!]+", "", str(value or ""))
    return bool(re.fullmatch(r"(?:我)?(?:确认|确定)(?:要)?(?:退出|关闭|关掉|执行|取消)?(?:了|吧)?", compact))


def app_close_target(value):
    """Extract a single concrete window target without treating questions as actions."""
    raw = str(value or "").strip()
    if bare_confirmation(raw) or re.search(r"先别|不要|不用|别关|不想|怎么|如何|为什么|能不能关闭|只能|不能关闭|"
                 r"[；;]|然后|接着|同时|的话|是否已经|是否关闭|关了没", raw):
        return ""
    text = request_text(raw)
    text = re.sub(r"^(?:已经)?(?:用完了|用好了|不需要它了)[，,。\s]+", "", text)
    text = re.sub(r"^(?:先|请你|请|麻烦你|麻烦|帮我|给我|把|你)+\s*", "", text)
    match = re.fullmatch(r"(?:关闭|关掉|关上|关|退出)(?:一下|了)?\s*(.{1,60}?)(?:一下)?", text)
    if match is None:
        match = re.fullmatch(r"(.{1,60}?)(?:帮我|请你|请)?(?:关掉|关闭|退出)(?:一下)?", text)
    if match is None:
        return ""
    name = match[1].strip().strip("‘’“”\"")
    if re.search(r"[。！？?!，,<>/\\]|自动|问候|推送|提醒|播报|悬浮|专注|计时|热点|语音|识别|模式|"
                 r"声音|音量|麦克风|程序设置|播放|全部|所有|计算机|电脑$|程序吗$|^它$", name):
        return ""
    target = re.sub(r"(?:客户端|软件|应用|程序|窗口)$", "", name).strip()
    return "" if target in {"我", "你", "助手", "管家", "对话", "聊天", "确认", "确定", "现在", "待机"} else target


def drive_root_request(value):
    """Resolve a complete local drive-root command, never a topic or a filename."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^(?:(?:不对|我说错了)[,，。\s]+)?(?:我说的是|我的意思是)\s*[,，]?\s*|"
                  r"^(?:不对|我说错了)[,，。\s]+", "", text, count=1)
    text = re.sub(r"\s+", "", request_text(text))
    m = re.fullmatch(r"(?:(?:用)?(?:文件|Windows)?资源管理器)?(?:打开|进入)(?:一下)?(?:本机|电脑的)?(.+?)(?:一下)?", text, re.I)
    if not m:
        return ""
    target = m[1]
    explicit = re.fullmatch(r"([a-z])(?:盘符?|磁盘)(?:的)?(?:文件夹|根目录|目录)?|([a-z]):[/\\]?", target, re.I)
    if explicit:
        return (explicit[1] or explicit[2]).upper()
    # Mandarin ASR can write dì pán as 地盘 or 第盘. Apply this only
    # to an exact drive-root target, never to 地盘规划.xlsx or 地盘项目.
    if re.fullmatch(r"(?:地盘|第盘|弟盘|迪盘)(?:的)?(?:文件夹|根目录|目录)?", target):
        return "D"
    return ""


def _local_drive_mounted(root):
    # Check the drive mask/drive type without enumerating contents or touching a mapped network share.
    kernel = ctypes.windll.kernel32
    return bool(kernel.GetLogicalDrives() & (1 << (ord(root[0]) - ord("A")))) and kernel.GetDriveTypeW(root) in {2, 3, 5, 6}


def open_drive_root(letter, cancelled=lambda: False):
    if not isinstance(letter, str) or not re.fullmatch(r"[A-Z]", letter) or cancelled():
        return "没有打开任何目录。"
    root = letter + ":\\"
    if os.name != "nt":
        return "盘符指令只在 Windows 上可用。"
    try:
        if not _local_drive_mounted(root):
            return f"没有检测到本机 {letter} 盘，请检查盘符或磁盘是否已连接。"
        if cancelled():
            return "已取消，没有打开目录。"
        os.startfile(root)
    except OSError:
        return f"无法打开 {root}，请检查磁盘是否就绪。"
    return f"已请求资源管理器打开 {root}。"


_WINDOWS_SETTINGS = {"bluetooth": ("ms-settings:bluetooth", "Windows 的蓝牙和设备页面"),
                     "windows_settings": ("ms-settings:", "Windows 系统设置")}

_DESKTOP = r"(?:返回|回到|回|切回|切到|切换(?:到|至)|显示|进入|转到)(?:(?:windows|电脑|系统)的?)?桌面"
_WINDOWS = r"(?:所有|全部|每个|各个)(?:已打开的|打开的|应用|软件|程序)?窗口"
_TASKBAR = r"(?:到|进(?:入)?|至|收(?:到|进))任务栏"
_PRESENT = re.compile(rf"(?:先)?(?:{_DESKTOP}|(?:(?:把|将|让)?(?:(?:当前|电脑上|屏幕上|桌面上)的?)?{_WINDOWS}(?:都|全部|统统)?"
                      rf"(?:(?:进入|设置为|设为)?最小化(?:{_TASKBAR})?|{_TASKBAR}|收起来|收起)|(?:最小化|把窗口最小化到任务栏)(?:当前的?)?{_WINDOWS})"
                      rf"(?:(?:然后|再|接着|并且?|就)?{_DESKTOP})?)(?:一下)?")
_KEYS = {
    "win+d": ("desktop", "toggle"), "win+m": ("desktop", "show"), "win+shift+m": ("desktop", "restore"),
    "win+e": ("desktop", "explorer"), "win+i": ("windows_page", "windows_settings"),
    "ctrl+shift+esc": ("desktop", "task_manager"), "win+shift+s": ("desktop", "snipping_tool"),
}


def _shortcut_keys(value):
    text = unicodedata.normalize("NFKC", str(value or "")).strip(" 。！？!、，,?").casefold()
    text = re.sub(r"\s+", "", request_text(text))
    text = re.sub(r"^(?:(?:按下|按一下|按|使用|执行)(?:快捷键|组合键)?|快捷键|组合键)", "", text)
    text = re.sub(r"^(?:windows(?:徽标)?键?|微软键|win键)", "win", text).replace("control+", "ctrl+")
    return text if re.fullmatch(r"(?:win|ctrl|alt|shift)(?:\+(?:win|ctrl|alt|shift)){0,3}\+(?:[a-z0-9]|f(?:[1-9]|1[0-2])|tab|esc|delete|enter|up|down|left|right|↑|↓|←|→)", text) else ""


def desktop_shortcut_notice(value):
    key = _shortcut_keys(value)
    if not key or key in _KEYS:
        return ""
    if key == "alt+f4":
        return "为避免关错窗口，我不盲发 Alt+F4。请用管家指令说「关闭＋软件名」，再确认窗口。"
    return "这个快捷键暂未接入，没有发送按键。可以直接说想做的操作，例如「显示桌面」或「打开任务管理器」。"


def _desktop_request(value):
    if shortcut := _KEYS.get(_shortcut_keys(value)):
        return shortcut
    raw = unicodedata.normalize("NFKC", str(value or "")).strip(" 、。！?？!，,　")
    text = re.sub(r"[\s，,。、；;]", "", request_text(raw)).casefold()
    if _PRESENT.fullmatch(text):
        return "desktop", "show"
    if re.fullmatch(rf"(?:(?:恢复|还原)(?:(?:刚才|刚刚|上次)(?:被|的)?|所有被)?(?:最小化的)?{_WINDOWS}|(?:恢复|还原)(?:刚才|刚刚|上次)?(?:被)?最小化(?:的)?窗口|(?:撤销|取消)(?:刚才|上次)?(?:批量|全部)?最小化)(?:一下)?", text):
        return "desktop", "restore"
    active = re.fullmatch(r"(?:把|将)?(?:(最小化|最大化|还原|恢复)(?:当前|活动|前台)(?:的)?窗口|(?:当前|活动|前台)(?:的)?窗口(最小化|最大化|还原|恢复))(?:一下)?", text)
    if active:
        return "desktop", {"最小化": "minimize_current", "最大化": "maximize_current",
                           "还原": "restore_current", "恢复": "restore_current"}[active[1] or active[2]]
    for pattern, target in ((r"(?:打开|启动|调出|呼出)(?:windows|文件)?(?:资源管理器|文件管理器)", "explorer"),
                            (r"(?:打开|启动|调出|呼出)(?:windows|系统)?任务管理器", "task_manager"),
                            (r"(?:打开|启动|调出|呼出)(?:windows|系统)?(?:截图工具|截屏工具|截图界面)", "snipping_tool")):
        if re.fullmatch(pattern, text):
            return "desktop", target
    return None


def local_navigation_request(value):
    if desktop := _desktop_request(value):
        return desktop
    if letter := drive_root_request(value):
        return "drive_root", letter
    text = request_text(unicodedata.normalize("NFKC", str(value or "")))
    text = re.sub(r"\s+", "", text)
    if re.fullmatch(r"(?:打开|进入?|显示|查看)(?:一下)?(?:Windows|系统的?|电脑的?)?蓝牙(?:和设备|与设备|连接|配对)?(?:设置|界面|页面|窗口)?", text, re.I):
        return "windows_page", "bluetooth"
    if re.fullmatch(r"(?:打开|进入|显示)(?:一下)?(?:Windows(?:系统)?|电脑(?:的|系统)?|系统)设置(?:界面|页面|窗口)?", text, re.I):
        return "windows_page", "windows_settings"
    return None


def app_settings_request(value):
    value = re.sub(r"\s+", "", request_text(value)).casefold()
    return value in {"打开voxai设置", "打开软件设置", "打开本软件设置", "打开本应用设置", "打开设置"}


def settings_close_request(value):
    text = re.sub(r"\s+", "", request_text(value)).casefold()
    match = re.fullmatch(r"(?:关闭|关掉|退出)(?:一下)?(voxai|本软件|本应用|软件|windows(?:系统)?|系统|电脑(?:的|系统)?)?设置(?:界面|页面|窗口)?", text)
    if not match:
        return ""
    scope = match[1] or ""
    return ("current" if not scope else "voxai" if scope in {"voxai", "本软件", "本应用", "软件"} else "windows")


def steward_capability_answer(value, *, continuous=False, commands=True):
    """Read-only self-description; never interprets an explanation as permission to act."""
    raw = unicodedata.normalize("NFKC", str(value or "")).strip()
    compact = re.sub(r"[\s，,。！？!?]", "", raw)
    if re.match(r"^(?:翻译|整理|复述|写|朗读|记录|例如|比如|假如|如果)", compact):
        return ""
    generic = bool(re.fullmatch(r"(?:你|管家|助手)?(?:还)?(?:能|可以|会)(?:做什么|做哪些|干什么|帮我做什么)(?:吗)?|你有哪些功能", compact))
    closing_topic = bool(re.search(r"(?:关闭|关掉|退出)(?:软件|应用|程序|窗口|设置)|只能打开(?:软件|应用|程序|设置)", compact))
    question = bool(re.match(r"^(?:你(?:是|能|可|会|只|为?什么|不是|到底)|(?:智能)?管家(?:是|能|可|会|只)|为什么|怎么|如何|能(?:不|否))", compact)
                    and (re.search(r"吗$|是不是|只能|不能|能不能|为什么|怎么|如何|能否|可不可以", compact) or "?" in raw))
    if not generic and not (closing_topic and question):
        return ""
    if not commands:
        return "当前本机指令已关闭，所以我不会替你开关程序。你可以在设置中开启本机指令。"
    if generic:
        return ("我可以聊天，也能帮你显示桌面、调整活动窗口、打开本机位置或设置页面。F7 管家还支持查找文件、打开或正常关闭应用、计时和提醒。"
                "需要确认的操作会先给你选项，不会擅自强制结束程序。")
    return ("不是只能打开。你可以让我关闭设置窗口；如果不清楚是哪个，我会让你选择。"
            + ("关其他应用请用 F7 说「关闭＋应用名」，选定窗口后我会请求正常关闭。" if continuous else
               "要关其他应用，直接说「关闭＋应用名」，选定窗口后我会请求正常关闭。")
            + "如果有未保存内容，请在原应用提示里处理；我不会强制结束进程。")


def navigate_local(action, target, cancelled=lambda: False):
    if action == "desktop":
        from core.steward_system import desktop_execute
        return desktop_execute(target, cancelled)
    if action == "drive_root":
        return open_drive_root(target, cancelled)
    if action != "windows_page" or target not in _WINDOWS_SETTINGS or cancelled():
        return "没有打开任何页面。"
    if os.name != "nt":
        return "此设置页只在 Windows 上可用。"
    uri, label = _WINDOWS_SETTINGS[target]
    try:
        os.startfile(uri)
    except OSError:
        return f"无法打开{label}，没有更改系统设置。"
    return f"已请求打开{label}，没有更改设置。"


_HOMES = {
    "百度": "https://www.baidu.com/", "baidu": "https://www.baidu.com/",
    "爱奇艺": "https://www.iqiyi.com/", "iqiyi": "https://www.iqiyi.com/",
    "优酷": "https://www.youku.com/", "youku": "https://www.youku.com/",
    "腾讯视频": "https://v.qq.com/",
    "哔哩哔哩": "https://www.bilibili.com/", "b站": "https://www.bilibili.com/",
}


@dataclass(frozen=True)
class Website:
    verb: str
    url: str = ""


def website_request(text):
    if _EXPLANATION.match(text):
        return None
    command = re.fullmatch(r"(?:用浏览器)?(?:打开|访问|前往|进入|去)(?:一下)?\s*(.+)", text)
    query = command.group(1) if command else text
    if command is None and re.fullmatch(r"把.{1,47}?(?:的网址|网址|链接|官网)(?:发|发给|给)我", query):
        query = query[1:]
    query = re.sub(r"^(?:给我|告诉我|显示|输出|查看|查一下|查查|我想知道|发我)\s*", "", query)
    query = re.sub(r"(?:是什么|是什么来着|是多少|是哪个|发给我|给我)$", "", query)
    urls = query.strip(" 《》“”\"")
    if command and re.match(r"(?:https?://|www\.|[A-Za-z]+:(?:/|\S))", urls, flags=re.I):
        url = "https://" + urls if urls.casefold().startswith("www.") else urls
        return Website("open", url if browser_url(url) else "")
    matched = re.fullmatch(r"(?:网站|网址|官网)?\s*(.{1,45}?)(?:的)?(?:网站链接|官网链接|的网址|网站|网址|官网|网页|链接)", query)
    if matched:
        url = _HOMES.get(phrase_key(matched.group(1)), "")
        return Website("open" if command else "link", url)
    if command and (text.startswith("用浏览器") or query.startswith(("网站", "网址", "官网"))):
        name = re.sub(r"^(?:网站|网址|官网)\s*", "", query)
        return Website("open", _HOMES.get(phrase_key(name), ""))
    return None


_PLAY_ALIASES = {
    "爱奇艺": ("爱奇艺", "https://so.iqiyi.com/so/q_{query}"),
    "iqiyi": ("爱奇艺", "https://so.iqiyi.com/so/q_{query}"),
    "腾讯视频": ("腾讯视频", "https://v.qq.com/x/search/?q={query}"),
    "优酷": ("优酷", "https://so.youku.com/search_video/q_{query}"),
    "youku": ("优酷", "https://so.youku.com/search_video/q_{query}"),
}
# Reviewed official full-film pages, not guessed URLs or search snippets.
_VERIFIED = {("优酷", "星际穿越"): "https://v.youku.com/v_show/id_XODkzNzA4ODM2.html"}


def reviewed_playback(name, title):
    return _VERIFIED.get((name, title), "")


@dataclass(frozen=True)
class YoukuTarget:
    uri: str
    web: str
    direct: bool


def youku_target(url):
    if not browser_url(url):
        return None
    info = urlsplit(url)
    film = re.fullmatch(r"/v_show/id_(X[A-Za-z0-9=]{6,64})\.html", info.path)
    if info.hostname == "v.youku.com" and film and url in _VERIFIED.values():
        return YoukuTarget("iku://play?vid=" + film.group(1), url, True)
    if info.hostname == "so.youku.com" and info.path.startswith("/search_video/q_"):
        return YoukuTarget("iku://explorer?host=" + quote(url, safe=""), url, False)
    return None


def installed_youku():
    """Use the installed vendor-registered protocol, never a fuzzy executable."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "iku") as protocol:
            winreg.QueryValueEx(protocol, "URL Protocol")
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"iku\shell\open\command") as opened:
            command, _kind = winreg.QueryValueEx(opened, None)
        match = re.fullmatch(r'\s*(?:"([^"]+)"|([^\s"]+))\s+(?:"%1"|%1)\s*', command)
        if not match:
            return None
        exe = match.group(1) or match.group(2)
        if Path(exe).name.casefold() != "youku.exe":
            return None
        return player_path(exe)
    except (ImportError, OSError, TypeError):
        return None


def provider_request(text):
    match = re.fullmatch(r"(?:使用|用|在)(.{1,45}?)(?:上|中|里)?\s*(播放|观看|看|搜索|搜|查找|找)\s*(.+)", text)
    if not match:
        return None
    raw_name, action, title = (item.strip() for item in match.groups())
    name = phrase_key(raw_name)
    lookup = re.sub(r"(?:客户端|播放器|软件|应用|网站|网页)$", "", name)
    if name in {"本机", "本地", "电脑"}:
        return None
    category = "music" if re.match(r"^(?:歌曲|音乐)", title) or re.search(
        r"酷我|酷狗|网易云|音乐|spotify|foobar|aimp", name) else "movie"
    return name, _PLAY_ALIASES.get(lookup), action, re.sub(r"^(?:电影|影片|歌曲|音乐)\s*", "", title), category


SAFE_ACTIONS = {
    "find_file": "找{name}", "open_file": "打开文件{name}", "open_app": "打开{name}",
    "close_app": "关闭{name}", "movie": "观看电影《{name}》", "movie_search": "搜索电影《{name}》",
    "music": "播放歌曲《{name}》",
}


def may_infer_action(text):
    return (not _EXPLANATION.match(text) and 5 <= len(text) <= 140
            and bool(re.match(r"^(?:我(?:现在)?想|我要|希望|准备|打算|给我来|来一|急着|想)", text)
                     or (re.search(r"电影|影片|片子", text) and re.search(r"看|播|放|搜|找", text)))
            and bool(re.search(r"电影|影片|音乐|歌曲|文件|应用|软件|文档|表格|客户端", text))
            and not re.search(r"设置|密码|密钥|删除|清理|关机|卸载|安装|付钱|发送|上传|脚本|命令|网址", text))


def interpreted_action(raw, source):
    try:
        data = json.loads(str(raw or "").strip())
        if not isinstance(data, dict) or set(data) != {"action", "target"}:
            return None
        action, name = data["action"], data["target"]
        if action in {"movie", "movie_search", "music"}:
            from core.steward_dialogue import music_request, song_reference
            if action != "music" and (song_reference(source) or music_request(source) is not None
                                       or re.search(r"歌曲|放歌|听歌|听音乐|音乐播放器", source)):
                return None
            if action == "music" and re.search(r"电影|影片|电视剧|纪录片|片源", source):
                return None
        if (action not in SAFE_ACTIONS or not isinstance(name, str) or not 1 <= len(name) <= 65
                or name not in source or any(token in name for token in "/\\\r\n<>|")
                or "://" in name):
            return None
        return SAFE_ACTIONS[action].format(name=name)
    except (ValueError, TypeError):
        return None
