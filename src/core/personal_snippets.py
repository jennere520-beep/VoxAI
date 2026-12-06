"""Encrypted local quick-profile snippets used by deterministic F7 commands."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from core.correction_memory import (_ClosingConnection, _protect, _unprotect, normalize_fragment)
from utils.paths import ensure_dir


PRESET_ALIASES = {
    "姓名": ("姓名", "名字", "我的姓名", "我的名字"),
    "手机号": ("手机号", "手机号码", "电话", "电话号码", "我的手机号", "我的电话"),
    "邮箱": ("邮箱", "邮箱地址", "电子邮箱", "电子邮件", "我的邮箱", "我的邮箱地址"),
    "地址": ("地址", "联系地址", "收件地址", "我的地址"),
    "公司": ("公司", "公司名称", "单位", "单位名称", "我的公司"),
    "默认城市": ("默认城市", "所在城市", "我的城市", "城市"),
}
PRESET_LABELS = tuple(PRESET_ALIASES)


_COMMAND_RE = re.compile(
    r"^(?:请|麻烦|帮我|帮忙)?(?:输入|填写|填入|粘贴|打出|写入)(?:一下)?(?P<label>.+?)$"
)
_FORBIDDEN_RE = re.compile(
    r"(?:密码|口令|验证码|动态码|api\s*key|apikey|secret|token|访问令牌|私钥)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PersonalSnippet:
    id: int
    label: str
    value: str
    aliases: Tuple[str, ...]
    kind: str = "custom"
    updated_at: float = 0.0


@dataclass(frozen=True)
class SnippetResolution:
    status: str
    command: str
    label: str = ""
    value: str = ""
    choices: Tuple[str, ...] = ()

    @property
    def matched(self) -> bool:
        return self.status == "matched"


class PersonalSnippetStore:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or (ensure_dir("config") / "personal_snippets.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache: Optional[Tuple[PersonalSnippet, ...]] = None
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS snippets(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    label BLOB NOT NULL,
                    value BLOB NOT NULL,
                    aliases BLOB NOT NULL,
                    kind TEXT NOT NULL,
                    fingerprint TEXT NOT NULL UNIQUE,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
            """)

    @staticmethod
    def _fingerprint(label: str) -> str:
        return hashlib.sha256(normalize_fragment(label).encode("utf-8")).hexdigest()

    @staticmethod
    def _validate(label: str, value: str) -> None:
        if not label.strip() or not value.strip():
            raise ValueError("名称和值不能为空")
        if _FORBIDDEN_RE.search(label):
            raise ValueError("快捷资料不能保存密码、验证码、API Key 或访问令牌")
        if len(label) > 32 or len(value) > 500:
            raise ValueError("快捷资料名称或内容过长")

    def list_all(self) -> List[PersonalSnippet]:
        with self._lock:
            if self._cache is not None:
                return list(self._cache)
            with self._connect() as conn:
                rows = conn.execute("SELECT * FROM snippets ORDER BY updated_at DESC,id DESC").fetchall()
            values = []
            for row in rows:
                try:
                    aliases = tuple(json.loads(_unprotect(row["aliases"]) or "[]"))
                    values.append(PersonalSnippet(
                        int(row["id"]), _unprotect(row["label"]), _unprotect(row["value"]),
                        aliases, row["kind"], float(row["updated_at"])))
                except Exception:
                    continue
            self._cache = tuple(values)
            return list(values)

    def set(self, label: str, value: str, aliases: Iterable[str] = (),
            kind: str = "custom") -> int:
        label = (label or "").strip()
        value = (value or "").strip()
        self._validate(label, value)
        alias_values = []
        for item in tuple(PRESET_ALIASES.get(label, ())) + tuple(aliases or ()) + (label,):
            item = str(item).strip()
            if item and item not in alias_values:
                alias_values.append(item)
        fingerprint = self._fingerprint(label)
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM snippets WHERE fingerprint=?", (fingerprint,)).fetchone()
            payload = (_protect(label), _protect(value),
                       _protect(json.dumps(alias_values, ensure_ascii=False)),
                       "preset" if label in PRESET_ALIASES else (kind or "custom"), now)
            if row:
                snippet_id = int(row["id"])
                conn.execute(
                    "UPDATE snippets SET label=?,value=?,aliases=?,kind=?,updated_at=? WHERE id=?",
                    payload + (snippet_id,))
            else:
                cursor = conn.execute("""
                    INSERT INTO snippets(label,value,aliases,kind,fingerprint,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?)
                """, payload[:4] + (fingerprint, now, now))
                snippet_id = int(cursor.lastrowid)
            self._cache = None
            return snippet_id

    def delete(self, snippet_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM snippets WHERE id=?", (int(snippet_id),))
            self._cache = None
            return bool(cursor.rowcount)

    def default_city(self) -> str:
        for snippet in self.list_all():
            if normalize_fragment(snippet.label) == normalize_fragment("默认城市"):
                return snippet.value.strip()
        return ""

    def document_signature(self) -> str:
        """Read only the canonical personal-name preset, never other snippets or aliases."""
        with self._lock:
            try:
                with self._connect() as conn:
                    row = conn.execute("SELECT value FROM snippets WHERE fingerprint=? AND kind='preset'",
                                       (self._fingerprint("姓名"),)).fetchone()
            except sqlite3.Error:
                return ""
        if row is None:
            return ""
        try:
            value = _unprotect(row["value"]).strip()
            return value if len(value) <= 80 and value.isprintable() else ""
        except Exception:
            # A legacy/corrupt ciphertext must not be logged or used as a name.
            return ""

    @staticmethod
    def _command_label(command: str) -> Optional[str]:
        compact = re.sub(r"[\s，。；：？！、,.!?;:~～]+", "", command or "")
        match = _COMMAND_RE.match(compact)
        return match.group("label") if match else None

    def resolve(self, command: str) -> SnippetResolution:
        requested = self._command_label(command)
        if not requested:
            return SnippetResolution("not_command", command or "")
        requested_key = normalize_fragment(requested)
        matches = []
        for snippet in self.list_all():
            aliases = set(snippet.aliases) | set(PRESET_ALIASES.get(snippet.label, ())) | {snippet.label}
            if requested_key in {normalize_fragment(alias) for alias in aliases}:
                matches.append(snippet)
        if len(matches) == 1:
            item = matches[0]
            return SnippetResolution("matched", command, item.label, item.value)
        if len(matches) > 1:
            return SnippetResolution(
                "conflict", command, requested, choices=tuple(item.label for item in matches))
        known = {
            normalize_fragment(alias): label
            for label, aliases in PRESET_ALIASES.items() for alias in aliases
        }
        if requested_key in known:
            return SnippetResolution("missing", command, known[requested_key])
        return SnippetResolution("not_command", command or "")

    def close(self) -> None:
        self._cache = None

