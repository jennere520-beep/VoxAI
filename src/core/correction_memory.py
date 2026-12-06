"""Scene-scoped, local speech-correction memory.

Only compact correction fragments are persisted.  Full transcripts and final
application output are deliberately never written to this database.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from utils.paths import ensure_dir

# 同音纠错拼音层：pypinyin 缺失时优雅降级（仅字面匹配，不影响主流程）
try:
    from pypinyin import lazy_pinyin as _lazy_pinyin
except Exception:  # pragma: no cover - 打包/降级环境
    _lazy_pinyin = None


def _pinyin_of(text: str) -> str:
    """音节分隔的拼音键（\\x01 分隔防连读歧义）；无 pypinyin 时返回空串"""
    if _lazy_pinyin is None:
        return ""
    try:
        return "\x01".join(s for s in _lazy_pinyin(text or "") if s)
    except Exception:
        return ""

class _ClosingConnection(sqlite3.Connection):
    """Commit/rollback like sqlite's context manager and always release the file."""
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


try:
    import win32crypt
except ImportError:  # pragma: no cover - source compatibility outside Windows
    win32crypt = None


def _protect(value: str) -> bytes:
    raw = (value or "").encode("utf-8")
    if win32crypt is None:
        return b"plain:" + raw
    protected = win32crypt.CryptProtectData(
        raw, "VoxAI correction memory", None, None, None, 0)
    if isinstance(protected, tuple):
        protected = protected[1]
    return b"dpapi:" + bytes(protected)


def _unprotect(value) -> str:
    blob = bytes(value or b"")
    if blob.startswith(b"plain:"):
        return blob[6:].decode("utf-8")
    if blob.startswith(b"dpapi:") and win32crypt is not None:
        plain = win32crypt.CryptUnprotectData(blob[6:], None, None, None, 0)
        if isinstance(plain, tuple):
            plain = plain[1]
        return bytes(plain).decode("utf-8")
    # r18 databases always carry a marker.  This final branch keeps hand-made
    # test databases readable without silently treating encrypted bytes as text.
    return blob.decode("utf-8")


def _ignorable(char: str) -> bool:
    category = unicodedata.category(char)
    return char.isspace() or category.startswith("P")


def normalize_fragment(text: str) -> str:
    chars = []
    for original in text or "":
        for char in unicodedata.normalize("NFKC", original).casefold():
            if not _ignorable(char):
                chars.append(char)
    return "".join(chars)


def normalize_with_map(text: str) -> Tuple[str, Tuple[int, ...]]:
    chars: List[str] = []
    positions: List[int] = []
    for index, original in enumerate(text or ""):
        for char in unicodedata.normalize("NFKC", original).casefold():
            if not _ignorable(char):
                chars.append(char)
                positions.append(index)
    return "".join(chars), tuple(positions)


@dataclass(frozen=True)
class CorrectionRule:
    id: int
    scope: str
    scene: str
    wrong: str
    corrected: str
    left_context: str = ""
    right_context: str = ""
    match_mode: str = "context"
    confirm_count: int = 1
    hit_count: int = 0
    enabled: bool = True
    updated_at: float = 0.0
    last_hit_at: float = 0.0
    # 场景亲和等级（查询期注入，不落库）：当前场景 2 / 通用 1 / 公共 0
    scene_rank: int = 0

    @property
    def key(self) -> str:
        return normalize_fragment(self.wrong)


@dataclass(frozen=True)
class CorrectionReplacement:
    rule_id: int
    start: int
    end: int
    wrong: str
    corrected: str
    scope: str
    scene: str


@dataclass(frozen=True)
class CorrectionConflict:
    start: int
    end: int
    wrong: str
    choices: Tuple[str, ...]


@dataclass(frozen=True)
class CorrectionResult:
    text: str
    replacements: Tuple[CorrectionReplacement, ...] = ()
    conflicts: Tuple[CorrectionConflict, ...] = ()


@dataclass(frozen=True)
class CorrectionCandidate:
    wrong: str
    corrected: str
    scene: str
    left_context: str = ""
    right_context: str = ""
    match_mode: str = "context"


@dataclass(frozen=True)
class SavedCorrectionRule:
    rule_id: int
    wrong: str
    corrected: str
    scene: str
    created: bool
    confirm_count: int


@dataclass(frozen=True)
class CorrectionSaveResult:
    success: bool
    rules: Tuple[SavedCorrectionRule, ...] = ()
    error: str = ""

    @property
    def rule_ids(self) -> Tuple[int, ...]:
        return tuple(rule.rule_id for rule in self.rules)


@dataclass(frozen=True)
class CorrectionTrace:
    raw_transcript: str
    corrected_transcript: str
    processed_source: str
    final_output: str
    scene: str
    action: str
    correction_result: Optional[CorrectionResult] = None


class _AhoAutomaton:
    """Small pure-Python Aho-Corasick implementation cached per scene."""

    def __init__(self, patterns: Iterable[str]):
        self.goto: List[Dict[str, int]] = [{}]
        self.fail: List[int] = [0]
        self.output: List[List[str]] = [[]]
        for pattern in sorted(set(p for p in patterns if p)):
            state = 0
            for char in pattern:
                nxt = self.goto[state].get(char)
                if nxt is None:
                    nxt = len(self.goto)
                    self.goto[state][char] = nxt
                    self.goto.append({})
                    self.fail.append(0)
                    self.output.append([])
                state = nxt
            self.output[state].append(pattern)
        queue = deque(self.goto[0].values())
        while queue:
            state = queue.popleft()
            for char, nxt in self.goto[state].items():
                queue.append(nxt)
                fallback = self.fail[state]
                while fallback and char not in self.goto[fallback]:
                    fallback = self.fail[fallback]
                self.fail[nxt] = self.goto[fallback].get(char, 0)
                self.output[nxt].extend(self.output[self.fail[nxt]])

    def find(self, text: str):
        state = 0
        for index, char in enumerate(text):
            while state and char not in self.goto[state]:
                state = self.fail[state]
            state = self.goto[state].get(char, 0)
            for pattern in self.output[state]:
                yield index - len(pattern) + 1, index + 1, pattern


def _context_score(normalized: str, start: int, end: int, rule: CorrectionRule) -> float:
    scores = []
    left = normalize_fragment(rule.left_context)
    right = normalize_fragment(rule.right_context)
    if left:
        actual = normalized[max(0, start - len(left)):start]
        scores.append(SequenceMatcher(None, left, actual).ratio())
    if right:
        actual = normalized[end:end + len(right)]
        scores.append(SequenceMatcher(None, right, actual).ratio())
    return sum(scores) / len(scores) if scores else 0.0


def _ascii_word(value: str) -> bool:
    return bool(value) and all(ord(char) < 128 and (char.isalnum() or char == "_") for char in value)


class CorrectionMatcher:
    def __init__(self, rules: Sequence[CorrectionRule]):
        self.rules = tuple(rule for rule in rules if rule.enabled and rule.key)
        self.by_key: Dict[str, List[CorrectionRule]] = {}
        for rule in self.rules:
            self.by_key.setdefault(rule.key, []).append(rule)
        self.automaton = _AhoAutomaton(self.by_key)
        # 同音层：规则 wrong 的拼音键 → 规则（音节分隔，防连读歧义）
        self.by_pinyin: Dict[str, List[CorrectionRule]] = {}
        if _lazy_pinyin is not None:
            for rule in self.rules:
                pk = _pinyin_of(rule.key)
                if pk:
                    self.by_pinyin.setdefault(pk, []).append(rule)
        self.pinyin_automaton = (
            _AhoAutomaton(self.by_pinyin) if self.by_pinyin else None)

    @staticmethod
    def _word_boundary(text: str, start: int, end: int, key: str) -> bool:
        if not _ascii_word(key):
            return True
        before = text[start - 1] if start > 0 else ""
        after = text[end] if end < len(text) else ""
        return not (before and before.isascii() and (before.isalnum() or before == "_")) \
            and not (after and after.isascii() and (after.isalnum() or after == "_"))

    def apply(self, text: str, homophone: bool = True) -> CorrectionResult:
        if not text or not self.rules:
            return CorrectionResult(text or "")
        normalized, positions = normalize_with_map(text)
        if not normalized:
            return CorrectionResult(text)

        matches = []
        conflicts: List[CorrectionConflict] = []
        for norm_start, norm_end, key in self.automaton.find(normalized):
            start = positions[norm_start]
            end = positions[norm_end - 1] + 1
            if not self._word_boundary(text, start, end, key):
                continue
            rules = self.by_key[key]
            scored = [(rule, _context_score(normalized, norm_start, norm_end, rule))
                      for rule in rules]
            corrected_values = {rule.corrected for rule, _score in scored}
            if len(corrected_values) > 1:
                ranked = sorted(scored, key=lambda item: (
                    item[1], item[0].scene_rank, item[0].confirm_count,
                    item[0].updated_at), reverse=True)
                if ranked[0][1] < 0.55 or (
                        len(ranked) > 1 and ranked[0][1] - ranked[1][1] < 0.15):
                    conflicts.append(CorrectionConflict(
                        start, end, text[start:end], tuple(sorted(corrected_values))))
                    continue
                rule, score = ranked[0]
            else:
                rule, score = max(scored, key=lambda item: (
                    item[0].scene_rank, item[1], item[0].confirm_count,
                    item[0].updated_at))

            if rule.match_mode == "context" and len(key) <= 2 and score < 0.45:
                continue
            priority = (rule.scene_rank, len(key), score,
                        rule.confirm_count, rule.updated_at)
            matches.append((priority, start, end, rule))

        # 同音层：精确匹配零命中才走。文本逐字转拼音与规则拼音键对齐，
        # 命中音节段映射回原字符段替换；门槛高于精确层，防同音误伤
        if (homophone and self.pinyin_automaton is not None
                and not matches and not conflicts):
            joined_parts = []
            for ch in normalized:
                if "\u4e00" <= ch <= "\u9fff":
                    joined_parts.append(_lazy_pinyin(ch)[0])
                else:
                    joined_parts.append(ch)
            joined = "\x01".join(joined_parts)
            for j_start, j_end, pkey in self.pinyin_automaton.find(joined):
                # joined 偏移 → 音节下标（数分隔符）；音节与字符一一对应
                c_start = joined.count("\x01", 0, j_start)
                c_end = joined.count("\x01", 0, j_end) + 1
                if c_end > len(normalized):
                    continue
                start = positions[c_start]
                end = positions[c_end - 1] + 1
                if not self._word_boundary(text, start, end, pkey):
                    continue
                rules = self.by_pinyin[pkey]
                scored = [(rule, _context_score(normalized, c_start, c_end, rule))
                          for rule in rules]
                corrected_values = {rule.corrected for rule, _score in scored}
                if len(corrected_values) > 1:
                    ranked = sorted(scored, key=lambda item: (
                        item[1], item[0].scene_rank, item[0].confirm_count,
                        item[0].updated_at), reverse=True)
                    if ranked[0][1] < 0.55 or (
                            len(ranked) > 1 and ranked[0][1] - ranked[1][1] < 0.15):
                        conflicts.append(CorrectionConflict(
                            start, end, text[start:end],
                            tuple(sorted(corrected_values))))
                        continue
                    rule, score = ranked[0]
                else:
                    rule, score = max(scored, key=lambda item: (
                        item[0].scene_rank, item[1], item[0].confirm_count,
                        item[0].updated_at))
                # 同音层门槛：任意位置需 ≥3 字规则；context 需上下文相似度 ≥0.55
                if rule.match_mode == "anywhere":
                    if len(rule.key) < 3:
                        continue
                elif score < 0.55:
                    continue
                priority = (rule.scene_rank, len(rule.key), score,
                            rule.confirm_count, rule.updated_at)
                matches.append((priority, start, end, rule))

        selected = []
        occupied: List[Tuple[int, int]] = []
        for priority, start, end, rule in sorted(matches, key=lambda item: item[0], reverse=True):
            if any(start < other_end and end > other_start for other_start, other_end in occupied):
                continue
            occupied.append((start, end))
            selected.append((start, end, rule))

        output = text
        replacements: List[CorrectionReplacement] = []
        for start, end, rule in sorted(selected, key=lambda item: item[0], reverse=True):
            wrong = output[start:end]
            output = output[:start] + rule.corrected + output[end:]
            replacements.append(CorrectionReplacement(
                rule.id, start, end, wrong, rule.corrected, rule.scope, rule.scene))
        replacements.reverse()
        return CorrectionResult(output, tuple(replacements), tuple(conflicts))


class CorrectionLearner:
    MAX_FRAGMENT = 24

    @staticmethod
    def _expand_small_replacement(before: str, after: str,
                                  i1: int, i2: int, j1: int, j2: int):
        """Keep a reusable spoken phrase around a one/two-character ASR delta."""
        wrong = before[i1:i2]
        corrected = after[j1:j2]
        if not wrong or not corrected or max(len(wrong), len(corrected)) > 2:
            return i1, i2, j1, j2
        if not any("\u4e00" <= char <= "\u9fff" for char in wrong + corrected):
            return i1, i2, j1, j2
        stop = set("，。！？；：、,.!?;:\n\r\t 的了着过在是和与及把被将")
        left = 0
        while left < 4 and i1 > left and j1 > left:
            bchar, achar = before[i1 - left - 1], after[j1 - left - 1]
            if bchar != achar or bchar in stop or not ("\u4e00" <= bchar <= "\u9fff"):
                break
            left += 1
        right = 0
        while right < 2 and i2 + right < len(before) and j2 + right < len(after):
            bchar, achar = before[i2 + right], after[j2 + right]
            if bchar != achar or bchar in stop or not ("\u4e00" <= bchar <= "\u9fff"):
                break
            right += 1
        return i1 - left, i2 + right, j1 - left, j2 + right

    @classmethod
    def extract(cls, before: str, after: str, scene: str) -> List[CorrectionCandidate]:
        before = before or ""
        after = after or ""
        if not before or not after or before == after:
            return []
        matcher = SequenceMatcher(None, before, after, autojunk=False)
        candidates: List[CorrectionCandidate] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "replace":
                continue
            i1, i2, j1, j2 = cls._expand_small_replacement(
                before, after, i1, i2, j1, j2)
            wrong = before[i1:i2].strip()
            corrected = after[j1:j2].strip()
            wrong_key = normalize_fragment(wrong)
            corrected_key = normalize_fragment(corrected)
            if (not wrong_key or not corrected_key or wrong_key == corrected_key
                    or len(wrong_key) > cls.MAX_FRAGMENT
                    or len(corrected_key) > cls.MAX_FRAGMENT):
                continue
            left = before[max(0, i1 - 8):i1]
            right = before[i2:i2 + 8]
            mode = "anywhere" if len(wrong_key) >= 3 else "context"
            candidate = CorrectionCandidate(
                wrong, corrected, scene or "通用", left, right, mode)
            if candidate not in candidates:
                candidates.append(candidate)
        return candidates


class CorrectionMemoryStore:
    """Encrypted rule storage with a scene-aware in-memory matcher cache."""

    def __init__(self, db_path: Optional[Path] = None,
                 legacy_path: Optional[Path] = None):
        self.db_path = Path(db_path or (ensure_dir("config") / "correction_memory.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.legacy_path = Path(legacy_path or (self.db_path.parent / "memory.json"))
        self._lock = threading.RLock()
        self._revision = 0
        self._cache: Dict[str, Tuple[int, CorrectionMatcher]] = {}
        self._last_learned_ids: Tuple[int, ...] = ()
        # 同音纠错开关（设置页可关；关闭后仅字面匹配）
        self.homophone_enabled = True
        self._initialize()
        self._migrate_legacy()

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS rules(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL CHECK(scope IN ('scene','global')),
                    scene TEXT NOT NULL,
                    wrong BLOB NOT NULL,
                    corrected BLOB NOT NULL,
                    left_context BLOB NOT NULL,
                    right_context BLOB NOT NULL,
                    match_mode TEXT NOT NULL CHECK(match_mode IN ('context','anywhere')),
                    fingerprint TEXT NOT NULL UNIQUE,
                    confirm_count INTEGER NOT NULL DEFAULT 1,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_hit_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_rules_scope_scene ON rules(scope,scene,enabled);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)

    @staticmethod
    def _fingerprint(scope: str, scene: str, wrong: str, corrected: str,
                     match_mode: str) -> str:
        value = "\0".join((scope, scene, normalize_fragment(wrong),
                            normalize_fragment(corrected), match_mode))
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _invalidate(self) -> None:
        self._revision += 1
        self._cache.clear()

    def _migrate_legacy(self) -> None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM metadata WHERE key='legacy_memory_migrated'").fetchone()
            if row:
                return
        values = {}
        if self.legacy_path.exists():
            try:
                loaded = json.loads(self.legacy_path.read_text(encoding="utf-8") or "{}")
                if isinstance(loaded, dict):
                    values = loaded
            except (OSError, ValueError, TypeError):
                values = {}
        for wrong, corrected in values.items():
            self.add_rule(str(wrong), str(corrected), scope="global",
                          scene="*", match_mode="anywhere")
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                         ("legacy_memory_migrated", str(int(time.time()))))

    @staticmethod
    def _row_to_rule(row) -> Optional[CorrectionRule]:
        try:
            return CorrectionRule(
                id=int(row["id"]), scope=row["scope"], scene=row["scene"],
                wrong=_unprotect(row["wrong"]), corrected=_unprotect(row["corrected"]),
                left_context=_unprotect(row["left_context"]),
                right_context=_unprotect(row["right_context"]),
                match_mode=row["match_mode"], confirm_count=int(row["confirm_count"]),
                hit_count=int(row["hit_count"]), enabled=bool(row["enabled"]),
                updated_at=float(row["updated_at"]), last_hit_at=float(row["last_hit_at"]),
            )
        except Exception:
            return None

    def list_rules(self, scene: Optional[str] = None, include_disabled: bool = True) -> List[CorrectionRule]:
        sql = "SELECT * FROM rules"
        params: List[object] = []
        clauses = []
        if scene is not None:
            clauses.append("(scope='global' OR (scope='scene' AND scene=?))")
            params.append(scene)
        if not include_disabled:
            clauses.append("enabled=1")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC,id DESC"
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [rule for rule in (self._row_to_rule(row) for row in rows) if rule]

    def rules_for(self, scene: str) -> List[CorrectionRule]:
        """当前场景可用规则：公共库 + 当前场景 + 通用场景（兜底共享）。

        场景亲和 rank：当前场景 2 / 通用 1 / 公共 0，竞争同一片段时高 rank 优先。"""
        scene = scene or "通用"
        out: List[CorrectionRule] = []
        for rule in self.list_rules(None, include_disabled=False):
            if rule.scope == "global":
                out.append(replace(rule, scene_rank=0))
            elif rule.scene == scene:
                out.append(replace(rule, scene_rank=2))
            elif rule.scene == "通用":
                out.append(replace(rule, scene_rank=1))
        return out

    def matcher_for(self, scene: str) -> CorrectionMatcher:
        scene = scene or "通用"
        cached = self._cache.get(scene)
        if cached and cached[0] == self._revision:
            return cached[1]
        matcher = CorrectionMatcher(self.rules_for(scene))
        self._cache[scene] = (self._revision, matcher)
        return matcher

    def apply(self, text: str, scene: str) -> CorrectionResult:
        result = self.matcher_for(scene).apply(
            text, homophone=self.homophone_enabled)
        if result.replacements:
            self.mark_hits(replacement.rule_id for replacement in result.replacements)
        return result

    def add_rule(self, wrong: str, corrected: str, *, scope: str = "scene",
                 scene: str = "通用", left_context: str = "",
                 right_context: str = "", match_mode: str = "context") -> Optional[int]:
        wrong = (wrong or "").strip()
        corrected = (corrected or "").strip()
        if not normalize_fragment(wrong) or not normalize_fragment(corrected) or wrong == corrected:
            return None
        scope = "global" if scope == "global" else "scene"
        scene = "*" if scope == "global" else (scene or "通用")
        match_mode = "anywhere" if match_mode == "anywhere" else "context"
        fingerprint = self._fingerprint(scope, scene, wrong, corrected, match_mode)
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM rules WHERE fingerprint=?", (fingerprint,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE rules SET confirm_count=confirm_count+1,enabled=1,updated_at=? WHERE id=?",
                    (now, int(row["id"])))
                rule_id = int(row["id"])
            else:
                cursor = conn.execute("""
                    INSERT INTO rules(scope,scene,wrong,corrected,left_context,right_context,
                                      match_mode,fingerprint,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)
                """, (scope, scene, _protect(wrong), _protect(corrected),
                      _protect(left_context[-8:]), _protect(right_context[:8]),
                      match_mode, fingerprint, now, now))
                rule_id = int(cursor.lastrowid)
            self._invalidate()
            return rule_id

    def remember_candidates(self, candidates: Sequence[CorrectionCandidate],
                            scope: str = "scene") -> List[int]:
        result = self.remember_candidates_atomic(candidates, scope=scope)
        return list(result.rule_ids) if result.success else []

    def remember_candidates_atomic(
            self, candidates: Sequence[CorrectionCandidate],
            scope: str = "scene") -> CorrectionSaveResult:
        """Persist and verify every selected candidate in one transaction."""
        selected = tuple(candidates or ())
        if not selected:
            return CorrectionSaveResult(False, error="未选择任何可学习的修改点")
        target_scope = "global" if scope == "global" else "scene"
        connection = None
        saved: List[SavedCorrectionRule] = []
        try:
            with self._lock:
                connection = self._connect()
                connection.execute("BEGIN IMMEDIATE")
                for candidate in selected:
                    wrong = (candidate.wrong or "").strip()
                    corrected = (candidate.corrected or "").strip()
                    wrong_key = normalize_fragment(wrong)
                    corrected_key = normalize_fragment(corrected)
                    if (not wrong_key or not corrected_key
                            or wrong_key == corrected_key):
                        raise ValueError(f"无效修改点：{wrong} → {corrected}")
                    scene = ("*" if target_scope == "global" else
                             (candidate.scene or "通用"))
                    match_mode = ("anywhere" if candidate.match_mode == "anywhere"
                                  else "context")
                    fingerprint = self._fingerprint(
                        target_scope, scene, wrong, corrected, match_mode)
                    now = time.time()
                    existing = connection.execute(
                        "SELECT id FROM rules WHERE fingerprint=?", (fingerprint,)).fetchone()
                    created = existing is None
                    if existing:
                        rule_id = int(existing["id"])
                        connection.execute(
                            "UPDATE rules SET confirm_count=confirm_count+1,"
                            "enabled=1,updated_at=? WHERE id=?", (now, rule_id))
                    else:
                        cursor = connection.execute("""
                            INSERT INTO rules(
                                scope,scene,wrong,corrected,left_context,right_context,
                                match_mode,fingerprint,created_at,updated_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?)
                        """, (
                            target_scope, scene, _protect(wrong), _protect(corrected),
                            _protect(candidate.left_context[-8:]),
                            _protect(candidate.right_context[:8]), match_mode,
                            fingerprint, now, now,
                        ))
                        rule_id = int(cursor.lastrowid)
                    row = connection.execute(
                        "SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
                    verified = self._row_to_rule(row) if row else None
                    if (not verified
                            or normalize_fragment(verified.wrong) != wrong_key
                            or normalize_fragment(verified.corrected) != corrected_key
                            or verified.scope != target_scope
                            or verified.scene != scene
                            or verified.match_mode != match_mode):
                        raise RuntimeError(f"修改点写入后核验失败：{wrong} → {corrected}")
                    saved.append(SavedCorrectionRule(
                        rule_id, verified.wrong, verified.corrected,
                        verified.scene, created, verified.confirm_count))
                connection.commit()
                self._last_learned_ids = tuple(item.rule_id for item in saved)
                self._invalidate()
            return CorrectionSaveResult(True, tuple(saved))
        except Exception as exc:
            if connection is not None:
                try:
                    connection.rollback()
                except Exception:
                    pass
            return CorrectionSaveResult(False, error=str(exc) or "纠错规则保存失败")
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

    def undo_last_learning(self) -> int:
        ids, self._last_learned_ids = self._last_learned_ids, ()
        count = 0
        for rule_id in ids:
            count += int(self.remove(rule_id))
        return count

    def update_rule(self, rule_id: int, *, wrong: Optional[str] = None,
                    corrected: Optional[str] = None,
                    match_mode: Optional[str] = None,
                    scope: Optional[str] = None) -> Optional[int]:
        rule = next((item for item in self.list_rules() if item.id == int(rule_id)), None)
        if not rule:
            return None
        target_scope = scope or rule.scope
        new_id = self.add_rule(
            wrong if wrong is not None else rule.wrong,
            corrected if corrected is not None else rule.corrected,
            scope=target_scope,
            scene=rule.scene if target_scope != "global" else "*",
            left_context=rule.left_context,
            right_context=rule.right_context,
            match_mode=match_mode or rule.match_mode,
        )
        if new_id and new_id != rule.id:
            self.remove(rule.id)
        return new_id

    def mark_hits(self, rule_ids: Iterable[int]) -> None:
        counts: Dict[int, int] = {}
        for value in rule_ids:
            counts[int(value)] = counts.get(int(value), 0) + 1
        if not counts:
            return
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.executemany(
                "UPDATE rules SET hit_count=hit_count+?,last_hit_at=? WHERE id=?",
                [(count, now, rule_id) for rule_id, count in counts.items()])
            self._invalidate()

    def set_enabled(self, rule_id: int, enabled: bool) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("UPDATE rules SET enabled=?,updated_at=? WHERE id=?",
                                  (1 if enabled else 0, time.time(), int(rule_id)))
            changed = bool(cursor.rowcount)
            if changed:
                self._invalidate()
            return changed

    def remove(self, rule_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM rules WHERE id=?", (int(rule_id),))
            changed = bool(cursor.rowcount)
            if changed:
                self._invalidate()
            return changed

    def clear(self, scene: Optional[str] = None) -> None:
        with self._lock, self._connect() as conn:
            if scene is None:
                conn.execute("DELETE FROM rules")
            elif scene == "*":
                conn.execute("DELETE FROM rules WHERE scope='global'")
            else:
                conn.execute("DELETE FROM rules WHERE scope='scene' AND scene=?", (scene,))
            self._invalidate()

    def promote(self, rule_id: int) -> Optional[int]:
        rules = [rule for rule in self.list_rules() if rule.id == int(rule_id)]
        if not rules:
            return None
        rule = rules[0]
        new_id = self.add_rule(
            rule.wrong, rule.corrected, scope="global", scene="*",
            left_context=rule.left_context, right_context=rule.right_context,
            match_mode=rule.match_mode)
        if new_id:
            self.remove(rule.id)
        return new_id

    def close(self) -> None:
        # Connections are intentionally short-lived; this method keeps app cleanup uniform.
        self._cache.clear()

