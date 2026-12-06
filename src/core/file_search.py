"""Bounded, local-only file search by name, purpose, type and modified time."""
from __future__ import annotations

import ctypes
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
import os
from pathlib import Path
import re
import stat
import time
import unicodedata

from core.disk_inventory import _GUID, _identity, _linked_or_cloud, _safe_path


_KINDS = (
    ("表格", ("报销的表", "报销表", "表格", "电子表格", "工作簿", "excel"), (".xlsx", ".xls", ".xlsm", ".csv", ".tsv", ".ods")),
    ("文档", ("文档", "文稿", "word"), (".docx", ".doc", ".odt", ".rtf", ".md", ".txt", ".pdf")),
    ("演示", ("幻灯片", "演示文稿", "ppt"), (".pptx", ".ppt", ".odp")),
    ("图片", ("截图", "照片", "相片", "相册", "图片", "photo", "picture"),
     (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".heic", ".heif", ".tif", ".tiff",
      ".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".rw2", ".orf", ".pef")),
    ("录音", ("录音", "音频"), (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".wma")),
    ("视频", ("录屏", "视频"), (".mp4", ".mkv", ".avi", ".mov", ".webm")),
    ("文档", ("pdf",), (".pdf",)),
)
_EXTS = frozenset({ext for _, _, exts in _KINDS for ext in exts} | {".zip", ".7z"})
_OPENABLE = _EXTS - {".xls", ".xlsm", ".doc", ".ppt", ".zip", ".7z"}
_OMIT = frozenset({"windows", "program files", "program files (x86)", "appdata", "node_modules",
                   "__pycache__", "venv", "config", "credentials", "models", "_internal",
                   "system volume information", "$recycle.bin"})
_PURPOSE = (
    ("报销", ("报销", "报账", "费用", "发票", "差旅", "reimbursement", "expense")),
    ("会议", ("会议", "会议纪要", "例会", "周会", "meeting")),
    ("合同", ("合同", "协议", "contract", "agreement")),
    ("预算", ("预算", "经费", "budget")),
    ("方案", ("方案", "策划", "计划", "proposal")),
    ("简历", ("简历", "履历", "resume")),
    ("旅行", ("旅游", "旅行", "出行", "出游", "游玩", "旅程", "travel", "trip", "vacation")),
    ("攻略", ("攻略", "指南", "行程", "路线", "guide", "itinerary", "计划")),
    ("培训", ("培训", "学习", "讲义", "课程", "教材", "training", "tutorial")),
    ("婚礼", ("结婚", "婚礼", "婚纱", "婚宴", "wedding", "bridal")),
)


@dataclass(frozen=True)
class Query:
    name: str
    exts: frozenset
    modified: tuple | None
    time_label: str
    groups: tuple
    want_open: bool = False
    soft_time: bool = False
    requested_kind: str = ""
    folders_only: bool = False


@dataclass(frozen=True)
class Candidate:
    path: Path
    root: Path
    identity: tuple
    modified: float
    category: str
    reason: str
    score: float
    indexed: bool = False
    is_dir: bool = False
    source: str = "个人资料"


@dataclass(frozen=True)
class Results:
    candidates: tuple
    roots: tuple
    partial: bool = False
    engine: str = "目录扫描"
    note: str = ""
    other_candidates: tuple = ()


def _clean(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[^\w\u3400-\u9fff]+|_", "", normalized)


def _time_range(source, now):
    match = re.search(r"大前天|前天|昨天|今天|上周|本周|这周|去年|今年|上个月|这个月|本月|最近[一二两三四五六七八九十0-9]{1,3}天", source)
    if not match:
        return source, None, ""
    word = match.group()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    period = re.match(r"凌晨|早上|上午|中午|下午|傍晚|晚上", source[match.end():])
    end_index = match.end() + (len(period.group()) if period else 0)
    label = source[match.start():end_index]
    if word in ("大前天", "前天", "昨天", "今天"):
        start -= timedelta(days={"大前天": 3, "前天": 2, "昨天": 1, "今天": 0}[word])
        begin, end = {"凌晨": (0, 6), "早上": (6, 10), "上午": (6, 12),
                      "中午": (11, 14), "下午": (12, 18), "傍晚": (17, 20),
                      "晚上": (18, 24)}.get(period.group() if period else "", (0, 24))
        lower, upper = start + timedelta(hours=begin), start + timedelta(hours=end)
    elif word in ("上周", "本周", "这周"):
        lower = start - timedelta(days=start.weekday() + (7 if word == "上周" else 0))
        upper = lower + timedelta(days=7)
    elif word in ("去年", "今年"):
        year = now.year - (word == "去年")
        lower, upper = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    elif word in ("上个月", "这个月", "本月"):
        lower = start.replace(day=1)
        if word == "上个月":
            lower = (lower - timedelta(days=1)).replace(day=1)
        upper = (lower.replace(day=28) + timedelta(days=4)).replace(day=1)
    else:
        n = word[2:-1]
        chinese = "零一二三四五六七八九"
        n = n.replace("两", "二")
        if n.isascii() and n.isdigit():
            days = int(n)
        elif "十" in n:
            left, _, right = n.partition("十")
            days = 10 * (chinese.find(left) if left in chinese and left else 1)
            days += chinese.find(right) if right and right in chinese else 0
        else:
            days = chinese.find(n)
        days = max(1, min(365, days))
        lower, upper = now - timedelta(days=days), now + timedelta(seconds=1)
    return source[:match.start()] + source[end_index:], (lower.timestamp(), upper.timestamp()), label


def parse_query(text, now=None):
    source = unicodedata.normalize("NFKC", str(text or "")).strip()
    if re.match(r"^(?:请|帮我|麻烦你|先|\s)*(?:别|不要|不用|如果|假如|如何|怎么|解释|翻译|复述)", source):
        return None
    source = re.sub(r"^(?:(?:请|帮我|帮忙|麻烦你|帮我想办法)\s*|在(?:本机|本地|电脑里|这台电脑上)\s*)+", "", source)
    if re.search(r"文件|文档|表格|照片|资料|目录", source):
        backward = re.fullmatch(r"(?:把|将)?(.{1,120}?)(?:帮我|请你|麻烦你)?(?:找一下|找出来|搜一下|查查)[。！？!?]?$", source)
        if backward:
            source = "找" + backward[1]
        elif re.search(r"(?:存在哪儿|存在哪|在哪儿|在哪里|在哪|放哪儿了)[。！？!?]?$", source):
            source = re.sub(r"(?:存在哪儿|存在哪|在哪儿|在哪里|在哪|放哪儿了)[。！？!?]?$", "", source)
            if not re.match(r"找|查|搜", source):
                source = "找" + source
    verb = re.match(r"^(找找|查找|查查|搜索|搜一下|找一下|找|打开(?:一下)?)\s*(.*)", source)
    if not verb:
        return None
    phrase = verb.group(2).strip(" ，,。！？!?")
    explicit = {"." + m.casefold() for m in re.findall(r"\.([A-Za-z][A-Za-z0-9]{0,11})(?![a-z0-9])", phrase)}
    # Explicit app searches must continue along the old launcher pipeline.
    if not explicit and re.search(r"软件|应用程序|应用|播放器|浏览器", phrase) and not re.search(r"文件|文档|表格|照片", phrase):
        return None
    lower = phrase.casefold()
    kinds = [(aliases, exts, max((len(a) for a in aliases if a in lower), default=0))
             for _, aliases, exts in _KINDS]
    kind = max(kinds, key=lambda item: item[2])
    exts = frozenset(explicit or (kind[1] if kind[2] else ()))
    # Productive suffix, not a catalogue of occasions: 毕业照/宝宝照/项目现场照...
    # Ordinary words such as 护照、驾照、营业执照 must remain document searches.
    compound_photo = (not explicit and not exts and bool(re.search(r".{2,}照(?:片)?$", phrase))
                      and not re.search(r"护照|驾照|执照|对照|参照|关照|照明", phrase))
    if compound_photo:
        exts = frozenset(_KINDS[3][2])
    requested_kind = next((label for label, _aliases, extensions in _KINDS
                           if exts and exts <= frozenset(extensions)), "")
    folders_only = bool(re.search(r"文件夹|(?:文件)?目录", phrase))
    is_open = verb.group(1).startswith("打开")
    if is_open and not exts and not re.search(r"文件|目录|文档|资料|报销表|合同", phrase):
        return None
    stem, date_window, time_label = _time_range(phrase, now or datetime.now())
    for ext in explicit:
        stem = re.sub(re.escape(ext), "", stem, flags=re.I)
    stem = re.sub(r"文件夹|文件目录|目录", "", stem)
    if compound_photo:
        stem = re.sub(r"照(?:片)?$", "", stem)
    if kind[2]:
        for token in sorted(kind[0], key=len, reverse=True):
            if token in ("报销表", "报销的表"):
                stem = stem.replace(token, "报销")
            else:
                stem = re.sub(re.escape(token), "", stem, flags=re.I)
    stem = re.sub(r"修改过的|修改的|改过的|改的|更新过的|更新的|那个|那份|那张|那一份|一个|一下|"
                  r"本机文件|文件|资料|相关的|有关的|用来|用于|名叫|名称是|叫做|名字有|"
                  r"我记得|印象中|好像|大概|可能|之前|写过的|写的|关于|那个东西", "", stem)
    captured = bool(date_window and requested_kind in {"图片", "视频", "录音"}
                    and re.search(r"(?:拍摄|拍|录制|录下)(?:过|的)", phrase))
    if requested_kind in {"图片", "视频", "录音"} and not explicit:
        stem = re.sub(r"以前|曾经|当时|的时候|时候", "", stem)
        stem = re.sub(r"(?:时)?(?:拍摄|拍|录制|录下|保存|下载)(?:过|的)?$", "", stem)
        stem = re.sub(r"^(?:的)?(?:拍摄|拍|录制|录下)(?:过|的)", "", stem)
    name = _clean(stem.strip("的"))
    groups = tuple((label, words) for label, words in _PURPOSE if any(word in name for word in words))
    if not name and not exts and not date_window and phrase not in ("", "文件", "本机文件"):
        return None
    soft = captured or bool(re.search(r"我记得|印象|好像|大概|可能|似乎", phrase))
    return Query(name, exts, date_window, time_label, groups, want_open=is_open, soft_time=soft,
                 requested_kind=requested_kind, folders_only=folders_only)


_KNOWN_FOLDERS = ("b4bfcc3a-db2c-424c-b029-7fe99a87c641",
                  "fdd39ad0-238f-46af-adb4-6c85480369c7",
                  "374de290-123f-4565-9164-39c4925e467b")
_VIDEOS_FOLDER = "18989b1d-99b5-455b-841c-ab7c74e4ddfc"
_MUSIC_FOLDER = "4bd8d571-6d19-48d3-be97-422220080e43"


def search_roots(custom=(), include_videos=False, include_music=False, *, music_only=False):
    roots = []
    if os.name == "nt":
        ids = ((_MUSIC_FOLDER,) if music_only else
               (*_KNOWN_FOLDERS, *((_VIDEOS_FOLDER,) if include_videos else ()),
                *((_MUSIC_FOLDER,) if include_music else ())))
        for value in ids:
            ptr = ctypes.c_wchar_p()
            try:
                guid = _GUID.parse(value)
                rc = ctypes.windll.shell32.SHGetKnownFolderPath(
                    ctypes.byref(guid), 0, None, ctypes.byref(ptr))
                if rc == 0 and ptr.value:
                    roots.append(Path(ptr.value))
            finally:
                if ctypes.cast(ptr, ctypes.c_void_p).value is not None:
                    ctypes.windll.ole32.CoTaskMemFree(ptr)
    if not roots:
        names = (("Music",) if music_only else
                 ("Desktop", "Documents", "Downloads", *(("Videos",) if include_videos else ()),
                  *(("Music",) if include_music else ())))
        roots = [Path.home() / name for name in names]
    roots.extend(Path(str(item)) for item in custom if isinstance(item, str))
    return tuple(dict.fromkeys(p for p in roots if is_search_root(p)))


def is_search_root(root):
    return (isinstance(root, Path) and root != Path(root.anchor) and root != Path.home()
            and not any(s.startswith(".") or s.casefold() in _OMIT for s in root.parts[1:])
            and _safe_path(root) and root.is_dir())


def _similarity(query, name, folder):
    if not query.name and not query.groups:
        return 0.8, "按条件筛选"
    if query.name and query.name == name:
        return 4.0, "文件名相同"
    if query.name and query.name in name:
        return 3.4, "文件名包含关键词"
    match_score = SequenceMatcher(None, query.name, name, autojunk=False).ratio()
    if len(query.name) >= 3 and match_score >= .70:
        return 1.9 + match_score, "近似文件名"
    if query.groups:
        hits = [(label, any(_clean(word) in name for word in aliases),
                 any(_clean(word) in folder for word in aliases)) for label, aliases in query.groups]
        covered = [label for label, n, f in hits if n or f]
        if covered and (hits[0][1] or hits[0][2]):
            in_name = sum(n for _label, n, _f in hits)
            score = 2.5 if len(hits) == 1 else 1.6 + 1.5 * len(covered) / len(hits)
            return score if in_name else score - .6, "用途/语义线索：" + "、".join(covered)
    # Filename fragments may be separated by dates, versions or extra words.
    # This works for arbitrary new names, without a filename catalogue.
    grams = set(query.name[i:i + 2] for i in range(max(0, len(query.name) - 1)))
    common = sum(part in name for part in grams)
    if grams and ((common >= 2 and common / len(grams) >= .25) or
                  (common >= 1 and common / len(grams) >= .5)):
        return 1.7 + common / len(grams), "文件名包含分散的相似关键词"
    if len(query.name) > 1 and query.name in folder:
        return 1.8, "目录名称相关"
    return 0.0, ""


def search(query, roots, cancelled=lambda: False, max_entries=40000, seconds=6, limit=5):
    roots = tuple(root for root in dict.fromkeys(roots) if is_search_root(root))
    if not (query.name or query.exts or query.modified):
        return Results((), roots)
    deadline = time.monotonic() + seconds
    queue = deque((root, root) for root in roots)
    visited = set()
    candidates = []
    scanned = 0
    partial = False
    while queue and not partial:
        if cancelled():
            return Results((), roots, True)
        if time.monotonic() > deadline:
            partial = True
            break
        folder, root = queue.popleft()
        if folder in visited or not _safe_path(folder):
            continue
        visited.add(folder)
        folder_hint = _clean(str(folder.relative_to(root))) if folder != root else _clean(root.name)
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if cancelled():
                        return Results((), roots, True)
                    scanned += 1
                    if scanned > max_entries or time.monotonic() > deadline:
                        partial = True
                        break
                    name = entry.name
                    if name.startswith((".", "~$")) or name.casefold() in _OMIT:
                        continue
                    path = folder / name
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if _linked_or_cloud(info) or stat.S_ISLNK(info.st_mode):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            queue.append((path, root))
                            score, reason = _similarity(query, _clean(path.name), folder_hint)
                            if (score and (query.name or query.groups)
                                    and (query.folders_only or query.requested_kind or not query.exts)):
                                candidates.append(Candidate(path, root, _identity(info), info.st_mtime,
                                    "文件夹", "目录线索 · " + reason, score, is_dir=True))
                                candidates.sort(key=lambda c: (-c.score, -c.modified, str(c.path).casefold()))
                                del candidates[limit:]
                            continue
                        if query.folders_only:
                            continue
                        ext = path.suffix.casefold()
                        if not stat.S_ISREG(info.st_mode) or ext not in (query.exts or _EXTS):
                            continue
                        if query.modified and not query.soft_time and not query.modified[0] <= info.st_mtime < query.modified[1]:
                            continue
                        score, reason = _similarity(query, _clean(path.stem), folder_hint)
                        if not score:
                            continue
                        actual = path.lstat()
                        if not stat.S_ISREG(actual.st_mode) or _linked_or_cloud(actual):
                            continue
                        reason = f"{reason} · {query.time_label}修改" if query.time_label else reason
                        category = next((kind for kind, _, exts in _KINDS if ext in exts), ext[1:].upper())
                        candidates.append(Candidate(path, root, _identity(actual), actual.st_mtime,
                                                    category, reason, score))
                        candidates.sort(key=lambda c: (-c.score, -c.modified, str(c.path).casefold()))
                        del candidates[limit:]
                    except OSError:
                        continue
        except OSError:
            continue
    return Results(tuple(candidates), roots, partial)


def candidate_valid(item):
    try:
        indexed_root = (item.indexed and item.root == Path(item.path.anchor) and _safe_path(item.root))
        if (not item.path.is_relative_to(item.root) or (not item.indexed and not item.is_dir and item.path.suffix.casefold() not in _EXTS)
                or not (is_search_root(item.root) or indexed_root) or not _safe_path(item.path)):
            return False
        info = item.path.lstat()
        correct_type = stat.S_ISDIR(info.st_mode) if item.is_dir else stat.S_ISREG(info.st_mode)
        identity = _identity(info)
        same = identity[:2] == item.identity[:2] if item.is_dir else identity == item.identity
        return correct_type and not _linked_or_cloud(info) and same
    except OSError:
        return False


def openable(item):
    return (item.is_dir or item.path.suffix.casefold() in _OPENABLE) and candidate_valid(item)


def ordinal(text):
    source = re.sub(r"[，,。、?？!！\s]", "", unicodedata.normalize("NFKC", str(text or "")))
    match = re.fullmatch(r"(?:我选|选|选择|打开|就要|要)?第?([0-9]{1,2}|[一二两三四五六七八九十])(?:个|项|条)?(?:吧)?", source)
    if not match:
        return None
    token = match.group(1)
    value = int(token) if token.isascii() and token.isdigit() else "零一二三四五六七八九十".index(token.replace("两", "二"))
    return value - 1 if value > 0 else None
