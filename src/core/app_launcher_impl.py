"""Local Windows application catalog, fuzzy matching and safe launching."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Iterable, Optional

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows development hosts
    winreg = None

try:
    from pypinyin import lazy_pinyin
except ImportError:  # pragma: no cover - optional enhancement
    lazy_pinyin = None


HIGH_CONFIDENCE = 0.86
MEDIUM_CONFIDENCE = 0.65
MINIMUM_GAP = 0.12
ALLOWED_SUFFIXES = frozenset({".exe", ".lnk"})
BLOCKED_SUFFIXES = frozenset({
    ".bat", ".cmd", ".com", ".cpl", ".hta", ".js", ".jse", ".msi",
    ".ps1", ".reg", ".scr", ".url", ".vbe", ".vbs", ".wsf", ".wsh",
})
SENSITIVE_NAMES = frozenset({
    "cmd", "命令提示符", "powershell", "windowspowershell", "注册表编辑器",
    "regedit", "任务管理器", "taskmgr", "计算机管理", "服务", "services",
})

_FILLER_RE = re.compile(
    r"^(?:请|麻烦|帮我|给我|可以|能不能|请你|小助手|宠物|萌宠)*"
    r"(?:打开|启动|运行|开启|进入|唤起)+")
_TRAILING_RE = re.compile(r"(?:这个)?(?:电脑)?(?:应用|程序|软件|客户端|app)$", re.I)
_NOISE_RE = re.compile(
    r"(?:[-_ ]?(?:快捷方式|shortcut|x64|x86|32bit|64bit|中文版|最新版))$", re.I)
_VERSION_RE = re.compile(r"(?:\s|[-_])v?\d+(?:\.\d+){0,3}$", re.I)


@dataclass(frozen=True)
class AppEntry:
    name: str
    target: str
    source: str = "manual"
    description: str = ""


@dataclass(frozen=True)
class AppMatch:
    entry: AppEntry
    score: float
    matched_name: str


@dataclass(frozen=True)
class LaunchDecision:
    status: str
    message: str
    query: str = ""
    match: Optional[AppMatch] = None
    choices: tuple = ()


def normalize_app_name(value: str) -> str:
    text = str(value or "").strip().casefold()
    text = text.replace("（", "(").replace("）", ")")
    text = _FILLER_RE.sub("", text)
    text = _TRAILING_RE.sub("", text).strip()
    text = _NOISE_RE.sub("", text).strip()
    text = _VERSION_RE.sub("", text).strip()
    return re.sub(r"[^0-9a-z\u3400-\u9fff]+", "", text)


def _phonetic_forms(value: str) -> tuple:
    normalized = normalize_app_name(value)
    if not normalized or lazy_pinyin is None or not re.search(r"[\u3400-\u9fff]", normalized):
        return (normalized,)
    syllables = lazy_pinyin(normalized, errors="ignore")
    full = "".join(syllables).casefold()
    initials = "".join(item[0] for item in syllables if item).casefold()
    return tuple(dict.fromkeys((normalized, full, initials)))


class AppCatalog:
    """Persistent catalog built only from trusted local Windows registrations."""

    def __init__(self, db_path: Optional[Path] = None, entries: Optional[Iterable[AppEntry]] = None):
        self.db_path = Path(db_path) if db_path is not None else None
        self._entries = list(entries or ())
        self._aliases = {}
        self._manual_alias_keys = set()
        if self.db_path is not None:
            self._init_database()
            if not self._entries:
                self._entries = self._load_entries()
            self._aliases = self._load_aliases()

    def _connect(self):
        connection = sqlite3.connect(str(self.db_path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_database(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                "create table if not exists apps ("
                "name text not null, target text not null, source text not null, "
                "description text not null default '', primary key(target));"
                "create table if not exists aliases ("
                "alias text primary key, target text not null, uses integer not null default 1);"
                "create table if not exists manual_aliases ("
                "alias text primary key, target text not null);"
                "create table if not exists meta (key text primary key, value text not null);"
            )

    def _load_entries(self):
        with self._connect() as connection:
            rows = connection.execute(
                "select name,target,source,description from apps order by name").fetchall()
        return [AppEntry(row["name"], row["target"], row["source"], row["description"])
                for row in rows]

    def _load_aliases(self):
        with self._connect() as connection:
            rows = connection.execute("select alias,target from aliases").fetchall()
            manual = connection.execute(
                "select alias,target from manual_aliases").fetchall()
        values = {row["alias"]: row["target"] for row in rows}
        values.update({row["alias"]: row["target"] for row in manual})
        return values

    def _replace_manual_aliases(self, entries: Iterable[AppEntry]) -> None:
        """Make the settings list authoritative, including deletions."""
        values = []
        for entry in entries:
            alias = normalize_app_name(entry.name)
            if alias:
                values.append((alias, str(entry.target)))
        if self.db_path is None:
            for alias in self._manual_alias_keys:
                self._aliases.pop(alias, None)
            self._manual_alias_keys = {alias for alias, _target in values}
            for alias, target in values:
                self._aliases[alias] = target
            return
        with self._connect() as connection:
            old_rows = connection.execute(
                "select alias from manual_aliases").fetchall()
            old_aliases = [row["alias"] for row in old_rows]
            connection.execute("delete from manual_aliases")
            if old_aliases:
                connection.executemany(
                    "delete from aliases where alias=?",
                    ((alias,) for alias in old_aliases))
            connection.executemany(
                "insert or replace into manual_aliases(alias,target) values(?,?)",
                values)
        self._aliases = self._load_aliases()

    @staticmethod
    def discover_start_menu() -> list:
        roots = []
        appdata = os.environ.get("APPDATA")
        programdata = os.environ.get("PROGRAMDATA")
        if appdata:
            roots.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        if programdata:
            roots.append(Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
        found = []
        for root in roots:
            if not root.is_dir():
                continue
            try:
                shortcuts = root.rglob("*.lnk")
                for shortcut in shortcuts:
                    if shortcut.is_file():
                        found.append(AppEntry(shortcut.stem, str(shortcut), "start_menu"))
            except OSError:
                continue
        return found

    @staticmethod
    def discover_app_paths() -> list:
        if winreg is None:
            return []
        found = []
        locations = (
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
        )
        for hive, base in locations:
            try:
                with winreg.OpenKey(hive, base) as key:
                    index = 0
                    while True:
                        try:
                            subkey_name = winreg.EnumKey(key, index)
                            index += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(key, subkey_name) as subkey:
                                target = str(winreg.QueryValue(subkey, None) or "").strip().strip('"')
                        except OSError:
                            continue
                        if target and Path(target).suffix.casefold() == ".exe":
                            found.append(AppEntry(Path(subkey_name).stem, target, "app_paths"))
            except OSError:
                continue
        return found

    def refresh(self, manual_entries: Optional[Iterable[AppEntry]] = None) -> int:
        manual_entries = list(manual_entries or ())
        entries = self.discover_start_menu() + self.discover_app_paths()
        entries.extend(manual_entries)
        unique = {}
        for entry in entries:
            target = str(entry.target).strip()
            suffix = Path(target).suffix.casefold()
            if not target or suffix not in ALLOWED_SUFFIXES or suffix in BLOCKED_SUFFIXES:
                continue
            unique[os.path.normcase(target)] = entry
        self._entries = sorted(unique.values(), key=lambda item: item.name.casefold())
        if self.db_path is not None:
            with self._connect() as connection:
                connection.execute("delete from apps")
                connection.executemany(
                    "insert into apps(name,target,source,description) values(?,?,?,?)",
                    [(item.name, item.target, item.source, item.description)
                     for item in self._entries],
                )
                connection.execute(
                    "insert or replace into meta(key,value) values('refreshed_at',?)",
                    (str(int(time.time())),),
                )
        self._replace_manual_aliases(manual_entries)
        return len(self._entries)

    @property
    def entries(self) -> tuple:
        return tuple(self._entries)

    def remember_alias(self, alias: str, entry: AppEntry) -> None:
        normalized = normalize_app_name(alias)
        if not normalized:
            return
        self._aliases[normalized] = entry.target
        if self.db_path is not None:
            with self._connect() as connection:
                connection.execute(
                    "insert into aliases(alias,target,uses) values(?,?,1) "
                    "on conflict(alias) do update set target=excluded.target, uses=uses+1",
                    (normalized, entry.target),
                )

    def aliases_for(self, entry: AppEntry) -> tuple:
        target = os.path.normcase(entry.target)
        return tuple(alias for alias, saved in self._aliases.items()
                     if os.path.normcase(saved) == target)


class AppLauncher:
    def __init__(self, catalog: AppCatalog, start_file=None, popen=None):
        self.catalog = catalog
        self._start_file = start_file or getattr(os, "startfile", None)
        self._popen = popen or subprocess.Popen
        self._pending = ()
        self._pending_query = ""

    @staticmethod
    def extract_query(text: str) -> str:
        return normalize_app_name(text)

    @staticmethod
    def _score(query: str, candidate: str) -> float:
        query_forms = _phonetic_forms(query)
        candidate_forms = _phonetic_forms(candidate)
        best = 0.0
        for left in query_forms:
            for right in candidate_forms:
                if not left or not right:
                    continue
                if left == right:
                    score = 1.0
                elif left in right or right in left:
                    ratio = min(len(left), len(right)) / max(len(left), len(right))
                    score = 0.73 + 0.22 * ratio
                else:
                    score = SequenceMatcher(None, left, right).ratio() * 0.92
                best = max(best, score)
        return min(1.0, best)

    def find(self, query: str, limit: int = 5) -> tuple:
        cleaned = self.extract_query(query)
        matches = []
        for entry in self.catalog.entries:
            names = [entry.name, Path(entry.target).stem, entry.description]
            names.extend(self.catalog.aliases_for(entry))
            scored = [(self._score(cleaned, name), name) for name in names if name]
            if not scored:
                continue
            score, matched_name = max(scored, key=lambda item: item[0])
            matches.append(AppMatch(entry, round(score, 4), matched_name))
        matches.sort(key=lambda item: (-item.score, len(item.entry.name), item.entry.name.casefold()))
        return tuple(matches[:max(1, limit)])

    @staticmethod
    def _target_allowed(entry: AppEntry) -> bool:
        target = str(entry.target).strip()
        if not target or "://" in target or target.startswith(("shell:", "ms-settings:")):
            return False
        suffix = Path(target).suffix.casefold()
        return suffix in ALLOWED_SUFFIXES and suffix not in BLOCKED_SUFFIXES

    @staticmethod
    def _sensitive(entry: AppEntry) -> bool:
        return normalize_app_name(entry.name) in {
            normalize_app_name(name) for name in SENSITIVE_NAMES
        }

    def _launch(self, match: AppMatch) -> LaunchDecision:
        entry = match.entry
        if not self._target_allowed(entry):
            return LaunchDecision("blocked", f"出于安全原因，不能启动“{entry.name}”。",
                                  match=match)
        try:
            if self._start_file is not None:
                self._start_file(entry.target)
            else:  # pragma: no cover - Windows always exposes os.startfile
                self._popen([entry.target], shell=False)
            return LaunchDecision("open", f"已打开“{entry.name}”。", match=match)
        except OSError as exc:
            return LaunchDecision("failed", f"“{entry.name}”启动失败：{exc}", match=match)

    def decide(self, text: str, execute: bool = True) -> LaunchDecision:
        query = self.extract_query(text)
        if not query:
            return LaunchDecision("not_found", "没有听清要打开哪个软件。")
        matches = self.find(query)
        if not matches or matches[0].score < MEDIUM_CONFIDENCE:
            return LaunchDecision("not_found", f"电脑中没有找到与“{query}”相似的软件。", query)
        best = matches[0]
        gap = best.score - (matches[1].score if len(matches) > 1 else 0.0)
        if self._sensitive(best.entry):
            self._pending, self._pending_query = (best,), query
            return LaunchDecision(
                "confirm", f"“{best.entry.name}”属于系统管理工具，请说“确认打开”后再启动。",
                query, best, (best,))
        if best.score >= HIGH_CONFIDENCE and gap >= MINIMUM_GAP:
            if not execute:
                return LaunchDecision("open", f"将打开“{best.entry.name}”。", query, best)
            return self._launch(best)
        choices = tuple(item for item in matches[:3] if item.score >= MEDIUM_CONFIDENCE)
        self._pending, self._pending_query = choices, query
        labels = "、".join(f"{index + 1}.{item.entry.name}" for index, item in enumerate(choices))
        return LaunchDecision("confirm", f"你可能想打开：{labels}。请说“第一个”或软件全名。",
                              query, best, choices)

    def confirm(self, text: str) -> LaunchDecision:
        if not self._pending:
            return LaunchDecision("not_found", "当前没有等待确认的软件。")
        normalized = normalize_app_name(text)
        ordinal = {"第一个": 0, "第1个": 0, "第1": 0, "一": 0,
                   "第二个": 1, "第2个": 1, "第2": 1, "二": 1,
                   "第三个": 2, "第3个": 2, "第3": 2, "三": 2}
        selected = None
        if "确认打开" in text or normalized in {"确认", "确定", "打开"}:
            selected = self._pending[0]
        else:
            for phrase, index in ordinal.items():
                if phrase in text and index < len(self._pending):
                    selected = self._pending[index]
                    break
            if selected is None:
                exact = [item for item in self._pending
                         if normalize_app_name(item.entry.name) == normalized]
                if exact:
                    selected = exact[0]
        if selected is None:
            return LaunchDecision("confirm", "没有对应到候选项，请说“第一个”或软件全名。",
                                  self._pending_query, choices=self._pending)
        query = self._pending_query
        self._pending, self._pending_query = (), ""
        self.catalog.remember_alias(query, selected.entry)
        return self._launch(selected)


def load_manual_bindings(path: Path) -> list:
    """Load user bindings without accepting command lines or script targets."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, list):
        return []
    entries = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        name, target = str(item.get("name") or "").strip(), str(item.get("target") or "").strip()
        if name and Path(target).suffix.casefold() in ALLOWED_SUFFIXES and "://" not in target:
            entries.append(AppEntry(name, target, "manual", str(item.get("description") or "")))
    return entries
