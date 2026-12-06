"""Offline, data-driven knowledge for resolving installed Windows apps.

The knowledge layer never launches paths.  It only maps trusted catalog
entries to product identities/categories and interprets spoken app queries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from core.app_launcher_impl import normalize_app_name


@dataclass(frozen=True)
class CategorySpec:
    category_id: str
    label: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class ProductSpec:
    product_id: str
    canonical_name: str
    vendor: str
    categories: tuple[str, ...]
    aliases: tuple[str, ...]
    identifiers: tuple[str, ...]


@dataclass(frozen=True)
class AppDescriptor:
    entry: object
    product_id: str = ""
    canonical_name: str = ""
    vendor: str = ""
    categories: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    search_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class QueryResolution:
    kind: str
    normalized: str
    label: str = ""
    product_ids: tuple[str, ...] = ()
    category_id: str = ""
    vendor: str = ""


def _category(category_id: str, label: str, *aliases: str) -> CategorySpec:
    return CategorySpec(category_id, label, tuple(dict.fromkeys((label,) + aliases)))


CATEGORIES = (
    _category("screen_recording", "录屏软件", "录屏", "屏幕录制", "录制屏幕", "录像软件"),
    _category("live_streaming", "直播软件", "直播", "推流", "直播伴侣"),
    _category("browser", "浏览器", "上网软件", "网页浏览器"),
    _category("image_editing", "图片编辑软件", "修图软件", "p图软件", "图片处理", "修照片"),
    _category("video_editing", "视频剪辑软件", "剪辑软件", "视频编辑", "剪视频"),
    _category("office_document", "文档软件", "写文档", "文字处理", "办公文档"),
    _category("spreadsheet", "表格软件", "电子表格", "做表格"),
    _category("presentation", "演示文稿软件", "ppt软件", "做ppt", "幻灯片"),
    _category("meeting", "会议软件", "视频会议", "开会软件"),
    _category("chat", "聊天软件", "通讯软件", "即时通讯"),
    _category("music", "音乐软件", "听歌软件", "音乐播放器", "播放音乐"),
    _category("media_player", "视频播放器", "播放器", "看视频软件", "媒体播放器"),
    _category("development", "编程软件", "开发工具", "代码编辑器", "ide", "写代码"),
    _category("terminal", "终端软件", "终端", "命令行工具"),
    _category("download", "下载软件", "下载器", "下载工具"),
    _category("torrent_download", "bt下载软件", "bt下载", "种子下载"),
    _category("cloud_storage", "网盘", "云盘", "云存储"),
    _category("compression", "压缩软件", "解压软件", "压缩工具", "解压工具"),
    _category("remote_desktop", "远程控制软件", "远程软件", "远程桌面"),
    _category("screenshot", "截图软件", "截屏工具", "截图工具"),
    _category("pdf", "pdf软件", "pdf阅读器", "pdf编辑器"),
    _category("notes", "笔记软件", "记事软件", "笔记工具"),
    _category("database", "数据库工具", "数据库软件", "数据库客户端"),
    _category("design", "设计软件", "ui设计", "矢量设计"),
    _category("modeling", "建模软件", "三维软件", "3d软件"),
    _category("cad", "cad软件", "工程制图", "cad看图"),
    _category("game_platform", "游戏平台", "游戏启动器", "游戏商店"),
    _category("security", "安全软件", "杀毒软件", "电脑管家"),
    _category("desktop_pet", "桌宠软件", "桌面宠物", "桌宠", "虚拟宠物"),
    _category("file_search", "文件搜索软件", "找文件软件", "本地搜索"),
    _category("email", "邮箱软件", "邮件客户端", "邮件软件"),
    _category("mind_map", "思维导图软件", "思维导图", "脑图软件"),
)

CATEGORY_BY_ID = {item.category_id: item for item in CATEGORIES}
CATEGORY_ALIAS_MAP = {
    normalize_app_name(alias): item.category_id
    for item in CATEGORIES for alias in item.aliases
}


def _product(product_id: str, canonical_name: str, vendor: str,
             categories: Iterable[str], aliases: Iterable[str],
             identifiers: Iterable[str]) -> ProductSpec:
    return ProductSpec(
        product_id, canonical_name, vendor, tuple(categories),
        tuple(dict.fromkeys((canonical_name, *aliases))),
        tuple(dict.fromkeys((canonical_name, *identifiers))))


PRODUCTS = (
    _product("adobe.photoshop", "Adobe Photoshop", "Adobe", ("image_editing",),
             ("PS", "Photoshop", "Adobe PS"), ("photoshop", "photoshopbeta")),
    _product("adobe.premiere_pro", "Adobe Premiere Pro", "Adobe", ("video_editing",),
             ("PR", "Premiere", "Premiere Pro"), ("adobepremierepro", "premierepro")),
    _product("adobe.after_effects", "Adobe After Effects", "Adobe", ("video_editing", "design"),
             ("AE", "After Effects"), ("aftereffects", "adobeaftereffects")),
    _product("adobe.illustrator", "Adobe Illustrator", "Adobe", ("design",),
             ("AI", "Illustrator"), ("illustrator", "adobeillustrator")),
    _product("adobe.lightroom", "Adobe Lightroom", "Adobe", ("image_editing",),
             ("LR", "Lightroom"), ("lightroom", "lightroomclassic")),
    _product("adobe.acrobat", "Adobe Acrobat", "Adobe", ("pdf",),
             ("Acrobat", "Adobe PDF"), ("acrobat", "acrobatreader", "acrord32")),
    _product("tonec.idm", "Internet Download Manager", "Tonec", ("download",),
             ("IDM", "Internet下载器", "Internet Download Manager"),
             ("internetdownloadmanager", "idman", "idman64")),
    _product("xunlei.thunder", "迅雷", "迅雷", ("download", "torrent_download"),
             ("迅雷下载", "Thunder"), ("迅雷", "thunder", "thunderstart")),
    _product("agalwood.motrix", "Motrix", "Motrix", ("download", "torrent_download"),
             ("Motrix下载器",), ("motrix",)),
    _product("qbittorrent.qbittorrent", "qBittorrent", "qBittorrent", ("torrent_download", "download"),
             ("qBT", "QB下载"), ("qbittorrent",)),
    _product("kuwo.music", "酷我音乐", "酷我", ("music",),
             ("酷我", "Kuwo", "KWMusic"), ("酷我音乐", "kuwomusic", "kwmusic")),
    _product("kugou.music", "酷狗音乐", "酷狗", ("music",),
             ("酷狗", "Kugou"), ("酷狗音乐", "kugou", "kugoumusic")),
    _product("netease.cloudmusic", "网易云音乐", "网易", ("music",),
             ("网易云", "云音乐", "Cloud Music"), ("网易云音乐", "cloudmusic")),
    _product("tencent.qqmusic", "QQ音乐", "腾讯", ("music",),
             ("QQ Music", "扣扣音乐"), ("qq音乐", "qqmusic")),
    _product("spotify.spotify", "Spotify", "Spotify", ("music",),
             ("Spotify音乐",), ("spotify",)),
    _product("foobar.foobar2000", "foobar2000", "foobar2000", ("music", "media_player"),
             ("foobar",), ("foobar2000",)),
    _product("obs.obs_studio", "OBS Studio", "OBS Project", ("screen_recording", "live_streaming"),
             ("OBS", "OBS录屏"), ("obsstudio", "obs64", "obs32")),
    _product("techsmith.camtasia", "Camtasia", "TechSmith", ("screen_recording", "video_editing"),
             ("Camtasia录屏",), ("camtasia",)),
    _product("bandicam.bandicam", "Bandicam", "Bandicam", ("screen_recording",),
             ("班迪录屏",), ("bandicam", "bdcam")),
    _product("microsoft.snippingtool", "截图工具", "Microsoft", ("screenshot", "screen_recording"),
             ("Snipping Tool", "微软截图"), ("snippingtool", "screenclip")),
    _product("snipaste.snipaste", "Snipaste", "Snipaste", ("screenshot",),
             ("Snipaste截图",), ("snipaste",)),
    _product("google.chrome", "Google Chrome", "Google", ("browser",),
             ("Chrome", "谷歌浏览器"), ("googlechrome", "chrome")),
    _product("microsoft.edge", "Microsoft Edge", "Microsoft", ("browser",),
             ("Edge", "微软浏览器"), ("microsoftedge", "msedge")),
    _product("mozilla.firefox", "Mozilla Firefox", "Mozilla", ("browser",),
             ("Firefox", "火狐", "火狐浏览器"), ("mozillafirefox", "firefox")),
    _product("huorong.security", "火绒安全软件", "火绒", ("security",),
             ("火绒", "火绒安全", "Huorong", "Huo Rong"),
             ("火绒安全软件", "火绒安全", "huorong", "hipsdaemon", "sysdiag")),
    _product("bongocat.bongocat", "BongoCat", "BongoCat", ("desktop_pet",),
             ("Bongo Cat", "Bongo", "邦戈猫", "邦哥猫", "猫咪键盘"),
             ("bongocat", "bongocatmver", "bongocatver")),
    _product("alibaba.quark", "夸克", "阿里巴巴", ("browser", "cloud_storage"),
             ("夸克浏览器", "夸克网盘"), ("夸克", "quark")),
    _product("tencent.wechat", "微信", "腾讯", ("chat",),
             ("WeChat", "微信电脑版"), ("微信", "wechat", "wechatappex")),
    _product("tencent.qq", "QQ", "腾讯", ("chat",),
             ("腾讯QQ", "扣扣"), ("腾讯qq", "qq", "qqnt")),
    _product("alibaba.dingtalk", "钉钉", "阿里巴巴", ("chat", "meeting"),
             ("DingTalk",), ("钉钉", "dingtalk")),
    _product("bytedance.feishu", "飞书", "字节跳动", ("chat", "meeting"),
             ("Feishu", "Lark"), ("飞书", "feishu", "lark")),
    _product("tencent.meeting", "腾讯会议", "腾讯", ("meeting",),
             ("Tencent Meeting", "会议"), ("腾讯会议", "wemeet")),
    _product("microsoft.teams", "Microsoft Teams", "Microsoft", ("chat", "meeting"),
             ("Teams", "微软会议"), ("microsoftteams", "msteams")),
    _product("zoom.zoom", "Zoom", "Zoom", ("meeting",),
             ("Zoom会议",), ("zoom",)),
    _product("microsoft.word", "Microsoft Word", "Microsoft", ("office_document",),
             ("Word", "微软文档"), ("microsoftword", "winword")),
    _product("microsoft.excel", "Microsoft Excel", "Microsoft", ("spreadsheet",),
             ("Excel", "微软表格"), ("microsoftexcel", "excel")),
    _product("microsoft.powerpoint", "Microsoft PowerPoint", "Microsoft", ("presentation",),
             ("PPT", "PowerPoint"), ("microsoftpowerpoint", "powerpnt")),
    _product("kingsoft.wps", "WPS Office", "金山", ("office_document", "spreadsheet", "presentation", "pdf"),
             ("WPS", "金山办公"), ("wpsoffice", "wps", "et", "wpp")),
    _product("microsoft.vscode", "Visual Studio Code", "Microsoft", ("development",),
             ("VS Code", "VSCODE", "Code编辑器"), ("visualstudiocode", "code")),
    _product("microsoft.visualstudio", "Microsoft Visual Studio", "Microsoft", ("development",),
             ("Visual Studio", "VS"), ("visualstudio", "devenv")),
    _product("jetbrains.pycharm", "PyCharm", "JetBrains", ("development",),
             ("派查姆",), ("pycharm", "pycharm64")),
    _product("jetbrains.idea", "IntelliJ IDEA", "JetBrains", ("development",),
             ("IDEA", "IntelliJ"), ("intellijidea", "idea", "idea64")),
    _product("videolan.vlc", "VLC media player", "VideoLAN", ("media_player",),
             ("VLC",), ("vlcmediaplayer", "vlc")),
    _product("kakao.potplayer", "PotPlayer", "Kakao", ("media_player",),
             ("Pot播放器",), ("potplayer", "potplayermini64")),
    _product("bytedance.capcut", "剪映专业版", "字节跳动", ("video_editing",),
             ("剪映", "CapCut"), ("剪映专业版", "capcut", "jianyingpro")),
    _product("blackmagic.resolve", "DaVinci Resolve", "Blackmagic Design", ("video_editing",),
             ("达芬奇", "Resolve"), ("davinciresolve", "resolve")),
    _product("gnu.gimp", "GIMP", "GNU", ("image_editing",),
             ("GIMP修图",), ("gimp",)),
    _product("krita.krita", "Krita", "Krita Foundation", ("image_editing", "design"),
             ("Krita绘画",), ("krita",)),
    _product("7zip.7zip", "7-Zip", "7-Zip", ("compression",),
             ("7Z", "七字压缩"), ("7zip", "7zfm")),
    _product("rarlab.winrar", "WinRAR", "RARLAB", ("compression",),
             ("RAR",), ("winrar",)),
    _product("bandisoft.bandizip", "Bandizip", "Bandisoft", ("compression",),
             ("Bandizip压缩",), ("bandizip",)),
    _product("baidu.netdisk", "百度网盘", "百度", ("cloud_storage",),
             ("百度云",), ("百度网盘", "baidunetdisk", "baiduyunguanjia")),
    _product("alibaba.aliyundrive", "阿里云盘", "阿里巴巴", ("cloud_storage",),
             ("阿里盘",), ("阿里云盘", "aliyundrive")),
    _product("microsoft.onedrive", "Microsoft OneDrive", "Microsoft", ("cloud_storage",),
             ("OneDrive", "微软网盘"), ("microsoftonedrive", "onedrive")),
    _product("todesk.todesk", "ToDesk", "ToDesk", ("remote_desktop",),
             ("ToDesk远程",), ("todesk",)),
    _product("oray.sunlogin", "向日葵远程控制", "贝锐", ("remote_desktop",),
             ("向日葵", "Sunlogin"), ("向日葵远程控制", "sunloginclient")),
    _product("anydesk.anydesk", "AnyDesk", "AnyDesk", ("remote_desktop",),
             ("AnyDesk远程",), ("anydesk",)),
    _product("valve.steam", "Steam", "Valve", ("game_platform",),
             ("Steam平台",), ("steam",)),
    _product("epic.launcher", "Epic Games Launcher", "Epic Games", ("game_platform",),
             ("Epic", "Epic平台"), ("epicgameslauncher", "epicgames")),
    _product("tencent.wegame", "WeGame", "腾讯", ("game_platform",),
             ("腾讯游戏平台",), ("wegame",)),
    _product("voidtools.everything", "Everything", "voidtools", ("file_search",),
             ("Everything搜索", "文件秒搜"), ("everything",)),
    _product("microsoft.outlook", "Microsoft Outlook", "Microsoft", ("email",),
             ("Outlook",), ("microsoftoutlook", "outlook")),
    _product("tencent.foxmail", "Foxmail", "腾讯", ("email",),
             ("Foxmail邮箱",), ("foxmail",)),
    _product("obsidian.obsidian", "Obsidian", "Obsidian", ("notes",),
             ("黑曜石笔记",), ("obsidian",)),
    _product("microsoft.onenote", "Microsoft OneNote", "Microsoft", ("notes",),
             ("OneNote",), ("microsoftonenote", "onenote")),
    _product("xmind.xmind", "XMind", "XMind", ("mind_map",),
             ("XMind脑图",), ("xmind",)),
    _product("blender.blender", "Blender", "Blender Foundation", ("modeling",),
             ("Blender建模",), ("blender",)),
    _product("autodesk.autocad", "AutoCAD", "Autodesk", ("cad",),
             ("CAD", "Auto CAD"), ("autocad", "acad")),
)

PRODUCT_BY_ID = {item.product_id: item for item in PRODUCTS}
PRODUCT_ALIAS_MAP: dict[str, tuple[str, ...]] = {}
for _item in PRODUCTS:
    for _alias in _item.aliases:
        _key = normalize_app_name(_alias)
        if not _key:
            continue
        PRODUCT_ALIAS_MAP[_key] = tuple(dict.fromkeys(
            PRODUCT_ALIAS_MAP.get(_key, ()) + (_item.product_id,)))

VENDOR_ALIASES = {
    "adobe": "Adobe", "奥多比": "Adobe",
    "微软": "Microsoft", "microsoft": "Microsoft",
    "腾讯": "腾讯", "tencent": "腾讯",
    "网易": "网易", "netease": "网易",
    "阿里": "阿里巴巴", "阿里巴巴": "阿里巴巴",
    "字节": "字节跳动", "字节跳动": "字节跳动",
    "谷歌": "Google", "google": "Google",
    "jetbrains": "JetBrains", "金山": "金山",
}

_LEADING_PARTICLES = (
    "请帮我", "麻烦帮我", "帮我", "给我", "请", "麻烦", "我想要",
    "我想", "我要", "找一个", "找一款", "找个", "找", "打开",
    "启动", "运行", "唤起", "开启", "进入", "用一下", "用",
)
_GENERIC_PARTICLES = (
    "一个", "一款", "那个", "这个", "最新版", "最新的", "旧版",
    "电脑上的", "电脑里", "本机的", "能", "可以", "用来", "的",
)


def category_label(category_id: str) -> str:
    item = CATEGORY_BY_ID.get(str(category_id or ""))
    return item.label if item else str(category_id or "")


def category_id_for(value: str) -> str:
    normalized = normalize_app_name(value)
    if normalized in CATEGORY_BY_ID:
        return normalized
    return CATEGORY_ALIAS_MAP.get(normalized, "")


def _clean_query(source: str) -> str:
    value = normalize_app_name(source)
    changed = True
    while changed and value:
        changed = False
        for phrase in _LEADING_PARTICLES + _GENERIC_PARTICLES:
            token = normalize_app_name(phrase)
            if token and value.startswith(token):
                value = value[len(token):]
                changed = True
                break
    for phrase in ("软件", "程序", "客户端", "应用", "app"):
        token = normalize_app_name(phrase)
        if token and value.endswith(token):
            value = value[:-len(token)]
    return value


def resolve_query(source: str) -> QueryResolution:
    cleaned = _clean_query(source)
    if not cleaned:
        return QueryResolution("name", "")

    direct_products = PRODUCT_ALIAS_MAP.get(cleaned, ())
    if direct_products:
        label = PRODUCT_BY_ID[direct_products[0]].canonical_name
        if len(direct_products) > 1:
            label = " / ".join(PRODUCT_BY_ID[item].canonical_name
                               for item in direct_products)
        return QueryResolution("product", cleaned, label,
                               product_ids=direct_products)

    vendor = ""
    for alias, canonical in VENDOR_ALIASES.items():
        if normalize_app_name(alias) in cleaned:
            vendor = canonical
            break

    category_matches = []
    for alias, category_id in CATEGORY_ALIAS_MAP.items():
        if alias and alias in cleaned:
            category_matches.append((len(alias), category_id))
    if category_matches:
        category_id = max(category_matches)[1]
        return QueryResolution(
            "category", cleaned, category_label(category_id),
            category_id=category_id, vendor=vendor)

    # Accept a known product alias surrounded by harmless query modifiers.
    contained = []
    for alias, product_ids in PRODUCT_ALIAS_MAP.items():
        if len(alias) >= 3 and alias in cleaned:
            contained.extend(product_ids)
    contained = list(dict.fromkeys(contained))
    if contained:
        label = PRODUCT_BY_ID[contained[0]].canonical_name
        return QueryResolution("product", cleaned, label,
                               product_ids=tuple(contained), vendor=vendor)
    return QueryResolution("name", cleaned, vendor=vendor)


def _version_strings(path: str) -> tuple[str, ...]:
    target = Path(str(path or ""))
    if target.suffix.casefold() != ".exe" or not target.is_file():
        return ()
    try:
        import win32api
        translations = win32api.GetFileVersionInfo(
            str(target), r"\VarFileInfo\Translation")
        values = []
        for language, codepage in translations[:2]:
            prefix = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\"
            for key in ("ProductName", "FileDescription", "CompanyName"):
                try:
                    value = str(win32api.GetFileVersionInfo(
                        str(target), prefix + key) or "").strip()
                except Exception:
                    value = ""
                if value:
                    values.append(value)
        return tuple(dict.fromkeys(values))
    except Exception:
        return ()


_GENERIC_CATEGORY_TERMS = {
    "screen_recording": ("录屏", "screenrecorder", "screencapture", "capture", "recording"),
    "live_streaming": ("直播", "streaming", "streamlabs", "live"),
    "browser": ("browser", "浏览器", "chrome", "firefox", "edge"),
    "image_editing": ("修图", "图片编辑", "photoeditor", "imageeditor", "photoshop"),
    "video_editing": ("视频编辑", "剪辑", "videoeditor", "premiere", "resolve", "capcut"),
    "music": ("音乐", "music", "audio player", "audioplayer"),
    "media_player": ("media player", "mediaplayer", "视频播放器", "player"),
    "development": ("ide", "代码编辑", "codeeditor", "developer", "studio"),
    "download": ("下载", "downloadmanager", "downloader"),
    "cloud_storage": ("网盘", "云盘", "cloud drive", "clouddrive"),
    "compression": ("压缩", "解压", "archiver", "zip"),
    "remote_desktop": ("远程控制", "remote desktop", "remotedesktop"),
    "screenshot": ("截图", "snipping", "screenshot"),
    "pdf": ("pdf", "acrobat"),
    "notes": ("笔记", "notes", "markdown"),
    "database": ("database", "数据库", "sqlclient"),
    "game_platform": ("game launcher", "gamelauncher", "游戏平台"),
    "file_search": ("文件搜索", "filesearch"),
    "email": ("mail", "邮箱", "email"),
    "mind_map": ("思维导图", "mindmap"),
}


def _identify_product(forms: tuple[str, ...]) -> Optional[ProductSpec]:
    best = None
    best_score = 0.0
    for product in PRODUCTS:
        terms = tuple(normalize_app_name(item) for item in product.identifiers)
        score = 0.0
        for form in forms:
            if not form:
                continue
            for term in terms:
                if not term:
                    continue
                if form == term:
                    score = max(score, 1.0)
                elif len(term) >= 4 and term in form:
                    score = max(score, 0.90 + min(0.08, len(term) / max(1, len(form)) * 0.08))
                elif (len(form) >= 5 and form in term and
                      len(form) / max(1, len(term)) >= 0.78):
                    score = max(score, 0.86)
        if score > best_score:
            best, best_score = product, score
    return best if best_score >= 0.84 else None


def describe_entry(entry, inspect_file: bool = False) -> AppDescriptor:
    raw_values = [
        str(getattr(entry, "name", "") or ""),
        Path(str(getattr(entry, "target", "") or "")).stem,
        str(getattr(entry, "description", "") or ""),
    ]
    if inspect_file:
        raw_values.extend(_version_strings(str(getattr(entry, "target", "") or "")))
    raw_values.extend(str(item) for item in getattr(entry, "aliases", ()) or ())
    forms = tuple(dict.fromkeys(
        normalize_app_name(value) for value in raw_values
        if normalize_app_name(value)))

    explicit_product = str(getattr(entry, "product_id", "") or "").strip()
    product = PRODUCT_BY_ID.get(explicit_product) or _identify_product(forms)
    categories = []
    aliases = list(getattr(entry, "aliases", ()) or ())
    vendor = str(getattr(entry, "vendor", "") or "").strip()
    canonical = str(getattr(entry, "name", "") or "").strip()
    product_id = ""
    if product is not None:
        product_id = product.product_id
        canonical = product.canonical_name
        vendor = vendor or product.vendor
        categories.extend(product.categories)
        aliases.extend(product.aliases)

    for raw_category in getattr(entry, "categories", ()) or ():
        resolved = category_id_for(str(raw_category))
        if resolved:
            categories.append(resolved)

    combined = " ".join(raw_values).casefold()
    normalized_combined = normalize_app_name(combined)
    for category_id, terms in _GENERIC_CATEGORY_TERMS.items():
        if any(normalize_app_name(term) in normalized_combined
               for term in terms if normalize_app_name(term)):
            categories.append(category_id)

    aliases = tuple(dict.fromkeys(str(item).strip() for item in aliases if str(item).strip()))
    search_terms = tuple(dict.fromkeys(forms + tuple(
        normalize_app_name(item) for item in aliases if normalize_app_name(item))))
    return AppDescriptor(
        entry=entry, product_id=product_id, canonical_name=canonical,
        vendor=vendor, categories=tuple(dict.fromkeys(categories)),
        aliases=aliases, search_terms=search_terms)


def serialize_descriptor(descriptor: AppDescriptor) -> dict:
    return {
        "product_id": descriptor.product_id,
        "canonical_name": descriptor.canonical_name,
        "vendor": descriptor.vendor,
        "categories": list(descriptor.categories),
        "aliases": list(descriptor.aliases),
        "search_terms": list(descriptor.search_terms),
    }


def descriptor_from_payload(entry, payload: dict) -> AppDescriptor:
    return AppDescriptor(
        entry=entry,
        product_id=str(payload.get("product_id") or ""),
        canonical_name=str(payload.get("canonical_name") or getattr(entry, "name", "")),
        vendor=str(payload.get("vendor") or ""),
        categories=tuple(str(item) for item in payload.get("categories") or ()),
        aliases=tuple(str(item) for item in payload.get("aliases") or ()),
        search_terms=tuple(str(item) for item in payload.get("search_terms") or ()),
    )
