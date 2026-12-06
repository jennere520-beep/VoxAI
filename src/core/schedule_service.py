"""Persistent voice-created schedules and Chinese date/time parsing."""
from __future__ import annotations

import calendar
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, time as clock_time, timedelta
from pathlib import Path
from typing import Optional


_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_NUMBER = r"[零〇一二两三四五六七八九十百]+"
_NUMBER = rf"(?:\d{{1,4}}|{_CN_NUMBER})"
_WEEKDAYS = {"一": 0, "二": 1, "三": 2, "四": 3,
             "五": 4, "六": 5, "日": 6, "天": 6}
_WEEKDAY_NAMES = "一二三四五六日"

_TIME_RE = re.compile(
    rf"(?P<period>凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|夜间)?\s*"
    rf"(?P<hour>{_NUMBER})\s*(?:点|时|[:：])\s*"
    rf"(?:(?P<half>半)|(?P<quarter>一刻|三刻)|(?P<minute>{_NUMBER})\s*分?)?")
_WEEKDAY_RE = re.compile(
    r"(?P<scope>本周|这周|下下周|下周)?(?:星期|礼拜|周)(?P<day>[一二三四五六日天])")
_FULL_DATE_RE = re.compile(
    rf"(?:(?P<year>{_NUMBER})年)?(?P<month>{_NUMBER})月(?P<day>{_NUMBER})(?:日|号)?")
_DAY_ONLY_RE = re.compile(rf"(?<!月)(?P<day>{_NUMBER})(?:日|号)")
_DAYS_LATER_RE = re.compile(rf"(?P<days>{_NUMBER})天后")
_DURATION_LATER_RE = re.compile(
    rf"(?:{_NUMBER})\s*(?:秒钟?|分钟?|小时|钟头)后")


class ScheduleParseError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedSchedule:
    title: str
    target_date: date
    target_time: Optional[clock_time]
    date_kind: str
    source_text: str
    time_inferred: bool = False

    @property
    def needs_time(self) -> bool:
        return self.target_time is None


@dataclass(frozen=True)
class ScheduleRecord:
    schedule_id: int
    title: str
    due_at: float
    created_at: float
    source_text: str = ""
    status: str = "active"

    @property
    def due_datetime(self) -> datetime:
        return datetime.fromtimestamp(self.due_at)


@dataclass(frozen=True)
class MemoRecord:
    memo_id: int
    content: str
    group_name: str
    created_at: float


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def chinese_integer(value: str) -> int:
    clean = str(value or "").strip()
    if clean.isdigit():
        return int(clean)
    if not clean:
        raise ValueError("empty number")
    if clean in _CN_DIGITS:
        return _CN_DIGITS[clean]
    total = 0
    section = 0
    digit = 0
    for char in clean:
        if char in _CN_DIGITS:
            digit = _CN_DIGITS[char]
        elif char == "十":
            section += (digit or 1) * 10
            digit = 0
        elif char == "百":
            section += (digit or 1) * 100
            digit = 0
        else:
            raise ValueError(f"unsupported Chinese number: {value}")
    total += section + digit
    return total


def parse_spoken_time(text: str) -> Optional[clock_time]:
    match = _TIME_RE.search(str(text or ""))
    if not match:
        return None
    hour = chinese_integer(match.group("hour"))
    if match.group("half"):
        minute = 30
    elif match.group("quarter"):
        minute = 15 if match.group("quarter") == "一刻" else 45
    elif match.group("minute"):
        minute = chinese_integer(match.group("minute"))
    else:
        minute = 0
    period = match.group("period") or ""
    if period in {"下午", "傍晚", "晚上", "夜里", "夜间"} and hour < 12:
        hour += 12
    elif period == "中午" and hour < 11:
        hour += 12
    elif period == "凌晨" and hour == 12:
        hour = 0
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ScheduleParseError("提醒时间超出有效范围。")
    return clock_time(hour, minute)


def infer_default_time(text: str, date_kind: str = "none") -> Optional[clock_time]:
    """Fill a predictable clock only when the user supplied a period or date."""
    source = str(text or "")
    period_defaults = (
        (("凌晨",), clock_time(0, 0)),
        (("清晨", "早晨", "早上"), clock_time(7, 0)),
        (("上午",), clock_time(9, 0)),
        (("中午",), clock_time(12, 0)),
        (("下午",), clock_time(14, 0)),
        (("傍晚",), clock_time(18, 0)),
        (("晚上", "夜里", "夜间"), clock_time(20, 0)),
    )
    for phrases, value in period_defaults:
        if any(phrase in source for phrase in phrases):
            return value
    if date_kind != "none":
        return clock_time(8, 0)
    return None


def _valid_date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise ScheduleParseError("日期无效，请换一个有效日期。") from exc


def parse_spoken_date(text: str, now: datetime) -> tuple[date, str]:
    source = str(text or "")
    relative = (("大后天", 3), ("后天", 2), ("明天", 1), ("今天", 0))
    for phrase, days in relative:
        if phrase in source:
            return now.date() + timedelta(days=days), "relative"
    later = _DAYS_LATER_RE.search(source)
    if later:
        days = chinese_integer(later.group("days"))
        if not 0 <= days <= 3650:
            raise ScheduleParseError("日程日期超出支持范围。")
        return now.date() + timedelta(days=days), "relative"

    weekday = _WEEKDAY_RE.search(source)
    if weekday:
        target = _WEEKDAYS[weekday.group("day")]
        current = now.weekday()
        scope = weekday.group("scope") or ""
        if scope == "下周":
            days = 7 - current + target
        elif scope == "下下周":
            days = 14 - current + target
        else:
            days = (target - current) % 7
        return now.date() + timedelta(days=days), "weekday_nearest"

    full = _FULL_DATE_RE.search(source)
    if full:
        year = chinese_integer(full.group("year")) if full.group("year") else now.year
        month = chinese_integer(full.group("month"))
        day = chinese_integer(full.group("day"))
        target = _valid_date(year, month, day)
        if not full.group("year") and target < now.date():
            target = _valid_date(year + 1, month, day)
        return target, "calendar"

    day_only = _DAY_ONLY_RE.search(source)
    if day_only:
        day = chinese_integer(day_only.group("day"))
        year, month = now.year, now.month
        if day > calendar.monthrange(year, month)[1]:
            raise ScheduleParseError("这个月没有该日期。")
        target = date(year, month, day)
        if target < now.date():
            month += 1
            if month == 13:
                month, year = 1, year + 1
            target = _valid_date(year, month, day)
        return target, "calendar"
    return now.date(), "none"


def _strip_schedule_words(text: str) -> str:
    clean = str(text or "")
    clean = _TIME_RE.sub(" ", clean)
    clean = _WEEKDAY_RE.sub(" ", clean)
    clean = _FULL_DATE_RE.sub(" ", clean)
    clean = _DAY_ONLY_RE.sub(" ", clean)
    clean = _DAYS_LATER_RE.sub(" ", clean)
    clean = re.sub(r"今天|明天|后天|大后天", " ", clean)
    clean = re.sub(r"凌晨|清晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里|夜间", " ", clean)
    clean = re.sub(
        r"(?:请|麻烦)?(?:帮我)?(?:添加|新建|创建|记录|记下|记个|记一下)?"
        r"(?:一个|一条)?(?:备忘录|备忘|日程|提醒)(?:事项)?", " ", clean)
    clean = re.sub(r"(?:到时候)?提醒(?:一下)?我?", " ", clean)
    clean = re.sub(r"^(?:在|于|请|帮我|要|到时候)+", "", clean.strip())
    clean = re.sub(r"(?:的)?(?:日程|备忘|提醒)(?:事项)?$", "", clean.strip())
    clean = re.sub(r"[，。！？、；：,.!?;:\s]+", " ", clean).strip()
    return clean[:120]


def extract_schedule_title(text: str) -> str:
    source = str(text or "")
    for marker in ("提醒我", "提醒一下我", "提醒一下"):
        if marker in source:
            tail = _strip_schedule_words(source.split(marker, 1)[1])
            if tail:
                return tail
    return _strip_schedule_words(source)


def parse_schedule(text: str, now: Optional[datetime] = None,
                   title: str = "") -> ParsedSchedule:
    current = now or datetime.now()
    source = str(text or "").strip()
    target_date, date_kind = parse_spoken_date(source, current)
    target_time = parse_spoken_time(source)
    time_inferred = False
    if target_time is None:
        target_time = infer_default_time(source, date_kind)
        time_inferred = target_time is not None
    item_title = str(title or "").strip() or extract_schedule_title(source)
    return ParsedSchedule(
        item_title, target_date, target_time, date_kind, source, time_inferred)


def resolve_due(parsed: ParsedSchedule, now: Optional[datetime] = None) -> datetime:
    current = now or datetime.now()
    if parsed.target_time is None:
        raise ScheduleParseError("还需要一个具体提醒时间。")
    due = datetime.combine(parsed.target_date, parsed.target_time)
    if due <= current:
        if parsed.date_kind == "none":
            due += timedelta(days=1)
        elif parsed.date_kind == "weekday_nearest":
            due += timedelta(days=7)
        else:
            raise ScheduleParseError("这个时间已经过去了，请换一个未来时间。")
    if due > current + timedelta(days=3650):
        raise ScheduleParseError("日程最远支持十年以内。")
    return due


def format_schedule_time(value: datetime, now: Optional[datetime] = None) -> str:
    current = (now or datetime.now()).date()
    if value.date() == current:
        day = "今天"
    elif value.date() == current + timedelta(days=1):
        day = "明天"
    else:
        day = f"{value.month}月{value.day}日（周{_WEEKDAY_NAMES[value.weekday()]}）"
    return f"{day}{value:%H:%M}"


class ScheduleService:
    """Store durable schedule reminders in the shared assistant database."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                "create table if not exists schedules ("
                "id integer primary key autoincrement, title text not null, "
                "due_at real not null, created_at real not null, "
                "source_text text not null default '', status text not null default 'active')")

    def _connect(self):
        connection = sqlite3.connect(
            str(self.db_path), timeout=5.0, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _record(row) -> ScheduleRecord:
        return ScheduleRecord(
            int(row["id"]), str(row["title"]), float(row["due_at"]),
            float(row["created_at"]), str(row["source_text"] or ""),
            str(row["status"]) if "status" in row.keys() else "active")

    def create(self, title: str, due: datetime, source_text: str = "") -> ScheduleRecord:
        clean = str(title or "").strip()[:120]
        if not clean:
            raise ValueError("schedule title is required")
        created = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "insert into schedules(title,due_at,created_at,source_text,status) "
                "values(?,?,?,?, 'active')",
                (clean, due.timestamp(), created, str(source_text or "")[:300]))
            schedule_id = int(cursor.lastrowid)
        return ScheduleRecord(schedule_id, clean, due.timestamp(), created, source_text)

    def update(self, schedule_id: int, title: str,
               due: Optional[datetime] = None,
               source_text: Optional[str] = None,
               reactivate: bool = False) -> Optional[ScheduleRecord]:
        """Update one existing schedule in place without creating a duplicate.

        ``reactivate`` is explicit so editing the title of an executed schedule
        does not unexpectedly put an old reminder back into the pending list.
        The UI enables it only when the user deliberately chooses a new future
        date/time for a history item.
        """
        clean = str(title or "").strip()[:120]
        if not clean:
            raise ValueError("schedule title is required")
        if due is not None and not isinstance(due, datetime):
            raise TypeError("schedule due must be a datetime")
        with self._connect() as connection:
            existing = connection.execute(
                "select id,title,due_at,created_at,source_text,status "
                "from schedules where id=?", (int(schedule_id),)).fetchone()
            if existing is None:
                return None
            due_at = (due.timestamp() if due is not None
                      else float(existing["due_at"]))
            source = (str(existing["source_text"] or "")
                      if source_text is None else str(source_text or "")[:300])
            status = "active" if reactivate else str(existing["status"])
            connection.execute(
                "update schedules set title=?,due_at=?,source_text=?,status=? "
                "where id=?",
                (clean, due_at, source, status, int(schedule_id)))
            row = connection.execute(
                "select id,title,due_at,created_at,source_text,status "
                "from schedules where id=?", (int(schedule_id),)).fetchone()
        return self._record(row) if row is not None else None

    def active(self, limit: int = 20) -> tuple[ScheduleRecord, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "select id,title,due_at,created_at,source_text,status from schedules "
                "where status='active' order by due_at limit ?", (max(1, int(limit)),)).fetchall()
        return tuple(self._record(row) for row in rows)

    def find(self, start: datetime, end: datetime,
             title: str = "", limit: int = 20) -> tuple[ScheduleRecord, ...]:
        clean = str(title or "").strip()
        query = (
            "select id,title,due_at,created_at,source_text,status from schedules "
            "where status='active' and due_at>=? and due_at<?")
        values = [start.timestamp(), end.timestamp()]
        if clean:
            query += " and title like ?"
            values.append(f"%{clean}%")
        query += " order by due_at,id limit ?"
        values.append(max(1, int(limit)))
        with self._connect() as connection:
            rows = connection.execute(query, tuple(values)).fetchall()
        return tuple(self._record(row) for row in rows)

    def collect_due(self, now: Optional[float] = None) -> tuple[ScheduleRecord, ...]:
        current = time.time() if now is None else float(now)
        with self._connect() as connection:
            rows = connection.execute(
                "select id,title,due_at,created_at,source_text,status from schedules "
                "where status='active' and due_at<=? order by due_at", (current,)).fetchall()
            if rows:
                connection.executemany(
                    "update schedules set status='fired' where id=? and status='active'",
                    [(int(row["id"]),) for row in rows])
        return tuple(self._record(row) for row in rows)

    def snooze(self, schedule_id: int, hours: float,
               now: Optional[float] = None) -> Optional[ScheduleRecord]:
        """Reactivate one fired reminder at a later time without duplicating it."""
        delay = float(hours)
        if delay not in {0.5, 1.0, 1.5, 2.0}:
            raise ValueError("unsupported snooze duration")
        due_at = (time.time() if now is None else float(now)) + delay * 3600
        with self._connect() as connection:
            cursor = connection.execute(
                "update schedules set due_at=?,status='active' "
                "where id=? and status='fired'", (due_at, int(schedule_id)))
            if not cursor.rowcount:
                return None
            row = connection.execute(
                "select id,title,due_at,created_at,source_text,status "
                "from schedules where id=?", (int(schedule_id),)).fetchone()
        return self._record(row) if row is not None else None

    def history(self, limit: int = 200) -> tuple[ScheduleRecord, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "select id,title,due_at,created_at,source_text,status from schedules "
                "where status='fired' order by due_at desc limit ?",
                (max(1, int(limit)),)).fetchall()
        return tuple(self._record(row) for row in rows)

    def cancel(self, title: str = "") -> int:
        clean = str(title or "").strip()
        with self._connect() as connection:
            if clean:
                cursor = connection.execute(
                    "update schedules set status='cancelled' "
                    "where status='active' and title like ?", (f"%{clean}%",))
            else:
                cursor = connection.execute(
                    "update schedules set status='cancelled' where status='active'")
        return int(cursor.rowcount)

    def cancel_id(self, schedule_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "update schedules set status='cancelled' "
                "where status='active' and id=?", (int(schedule_id),))
        return bool(cursor.rowcount)

    def delete_permanent(self, schedule_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "delete from schedules where id=?", (int(schedule_id),))
        return bool(cursor.rowcount)

    def cancel_confirmed(self, records) -> int:
        """Apply exactly the previewed active rows, or none if any changed."""
        expected = tuple(records)
        if not expected or len(expected) > 1000 or len({r.schedule_id for r in expected}) != len(expected):
            return 0
        with self._connect() as connection:
            connection.execute("begin immediate")
            for record in expected:
                row = connection.execute("select id,title,due_at,created_at,source_text,status from schedules where id=?",
                                         (record.schedule_id,)).fetchone()
                if row is None or row["status"] != "active" or self._record(row) != record:
                    return 0
            connection.executemany("update schedules set status='cancelled' where id=? and status='active'",
                                   [(r.schedule_id,) for r in expected])
        return len(expected)


class MemoService:
    """Durable undated notes with safe, user-defined grouping."""

    DEFAULT_GROUPS = ("备忘", "创意", "工作", "生活")
    RESERVED_GROUP = "日程"

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                "create table if not exists memo_groups ("
                "name text primary key, created_at real not null, protected integer not null default 0);"
                "create table if not exists memo_items ("
                "id integer primary key autoincrement, content text not null, "
                "group_name text not null, created_at real not null);"
                "create index if not exists memo_items_group on memo_items(group_name,created_at);"
            )
            created = time.time()
            for name in self.DEFAULT_GROUPS:
                connection.execute(
                    "insert or ignore into memo_groups(name,created_at,protected) values(?,?,?)",
                    (name, created, 1 if name == "备忘" else 0))

    def _connect(self):
        connection = sqlite3.connect(
            str(self.db_path), timeout=5.0, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def normalize_group(value: str) -> str:
        clean = re.sub(r"[\\/:*?\"<>|\r\n]+", "", str(value or "").strip())
        clean = re.sub(r"\s+", " ", clean)[:24]
        return clean

    def groups(self, include_schedule: bool = True) -> tuple[str, ...]:
        with self._connect() as connection:
            rows = connection.execute(
                "select name from memo_groups order by protected desc,created_at,name").fetchall()
        names = tuple(str(row["name"]) for row in rows)
        return ((self.RESERVED_GROUP,) + names) if include_schedule else names

    def add_group(self, name: str) -> tuple[bool, str]:
        clean = self.normalize_group(name)
        if not clean:
            return False, "分组名称不能为空。"
        if clean == self.RESERVED_GROUP:
            return False, "“日程”是固定分组，不能重复创建。"
        with self._connect() as connection:
            cursor = connection.execute(
                "insert or ignore into memo_groups(name,created_at,protected) values(?,?,0)",
                (clean, time.time()))
        return bool(cursor.rowcount), clean

    def delete_group(self, name: str) -> tuple[bool, int]:
        clean = self.normalize_group(name)
        if not clean or clean in {self.RESERVED_GROUP, "备忘"}:
            return False, 0
        with self._connect() as connection:
            row = connection.execute(
                "select protected from memo_groups where name=?", (clean,)).fetchone()
            if not row or bool(row["protected"]):
                return False, 0
            moved = connection.execute(
                "update memo_items set group_name='备忘' where group_name=?", (clean,)).rowcount
            connection.execute("delete from memo_groups where name=?", (clean,))
        return True, int(moved)

    def group_revision(self, name: str):
        with self._connect() as connection:
            row = connection.execute("select created_at from memo_groups where name=? and protected=0", (name,)).fetchone()
        return float(row["created_at"]) if row else None

    def delete_confirmed_group(self, name, revision):
        with self._connect() as connection:
            connection.execute("begin immediate")
            row = connection.execute("select created_at from memo_groups where name=? and protected=0", (name,)).fetchone()
            if row is None or row["created_at"] != revision:
                return None
            moved = connection.execute("update memo_items set group_name='备忘' where group_name=?", (name,)).rowcount
            connection.execute("delete from memo_groups where name=?", (name,))
            return moved

    def delete_confirmed_memo(self, record):
        with self._connect() as connection:
            cursor = connection.execute("delete from memo_items where id=? and content=? and group_name=? and created_at=?",
                (record.memo_id, record.content, record.group_name, record.created_at))
            return bool(cursor.rowcount)

    def add(self, content: str, group_name: str = "备忘") -> MemoRecord:
        clean = re.sub(r"\s+", " ", str(content or "").strip())[:1000]
        if not clean:
            raise ValueError("memo content is required")
        group = self.normalize_group(group_name) or "备忘"
        if group == self.RESERVED_GROUP:
            group = "备忘"
        self.add_group(group)
        created = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "insert into memo_items(content,group_name,created_at) values(?,?,?)",
                (clean, group, created))
            memo_id = int(cursor.lastrowid)
        return MemoRecord(memo_id, clean, group, created)

    def update(self, memo_id: int, content: str,
               group_name: str = "备忘") -> Optional[MemoRecord]:
        """Edit one memo's content/group while preserving its identity/time."""
        clean = re.sub(r"\s+", " ", str(content or "").strip())[:1000]
        if not clean:
            raise ValueError("memo content is required")
        group = self.normalize_group(group_name)
        if not group or group == self.RESERVED_GROUP:
            raise ValueError("invalid memo group")
        self.add_group(group)
        with self._connect() as connection:
            cursor = connection.execute(
                "update memo_items set content=?,group_name=? where id=?",
                (clean, group, int(memo_id)))
            if not cursor.rowcount:
                return None
            row = connection.execute(
                "select id,content,group_name,created_at from memo_items "
                "where id=?", (int(memo_id),)).fetchone()
        if row is None:
            return None
        return MemoRecord(
            int(row["id"]), str(row["content"]), str(row["group_name"]),
            float(row["created_at"]))

    def document_signature_candidates(self, patterns):
        """Read only explicitly labelled profile notes, never pass diary text to a model."""
        if not patterns:
            return ()
        where = " or ".join("trim(content) like ?" for _ in patterns)
        with self._connect() as connection:
            # Short labels like “姓名” could be another person's, except in a
            # deliberately named personal profile group. Never read a whole diary.
            rows = connection.execute("select distinct trim(content) from memo_items where (" +
                where + ") or (group_name in ('个人资料','我的资料','个人信息','我的信息') and "
                "(trim(content) like '姓名：%' or trim(content) like '姓名:%' "
                "or trim(content) like '名字：%' or trim(content) like '名字:%')) limit 9", tuple(patterns)).fetchall()
        return tuple(row[0] for row in rows)

    def items(self, group_name: str = "", limit: int = 200) -> tuple[MemoRecord, ...]:
        group = self.normalize_group(group_name)
        with self._connect() as connection:
            if group:
                rows = connection.execute(
                    "select id,content,group_name,created_at from memo_items "
                    "where group_name=? order by created_at desc limit ?",
                    (group, max(1, int(limit)))).fetchall()
            else:
                rows = connection.execute(
                    "select id,content,group_name,created_at from memo_items "
                    "order by created_at desc limit ?", (max(1, int(limit)),)).fetchall()
        return tuple(MemoRecord(
            int(row["id"]), str(row["content"]), str(row["group_name"]),
            float(row["created_at"])) for row in rows)

    def move(self, memo_id: int, group_name: str) -> bool:
        group = self.normalize_group(group_name)
        if not group or group == self.RESERVED_GROUP:
            return False
        self.add_group(group)
        with self._connect() as connection:
            cursor = connection.execute(
                "update memo_items set group_name=? where id=?", (group, int(memo_id)))
        return bool(cursor.rowcount)

    def delete(self, memo_id: Optional[int] = None, content: str = "",
               group_name: str = "") -> int:
        with self._connect() as connection:
            if memo_id is not None:
                cursor = connection.execute(
                    "delete from memo_items where id=?", (int(memo_id),))
            else:
                conditions, values = [], []
                if content:
                    conditions.append("content like ?")
                    values.append(f"%{str(content).strip()}%")
                if group_name:
                    conditions.append("group_name=?")
                    values.append(self.normalize_group(group_name))
                if not conditions:
                    return 0
                cursor = connection.execute(
                    "delete from memo_items where " + " and ".join(conditions), tuple(values))
        return int(cursor.rowcount)


def looks_like_schedule(text: str) -> bool:
    source = str(text or "")
    if _DURATION_LATER_RE.search(source):
        return False
    if re.search(
            r"(?:上班|下班|午饭|吃饭|午睡|午休|睡觉|睡眠)"
            r"(?:提醒|时间|作息)?(?:设置为|改为|调整为|到|是)", source):
        return False
    strong = any(phrase in source for phrase in (
        "提醒我", "添加日程", "新建日程", "创建日程", "添加备忘",
        "新建备忘", "备忘录里", "帮我记一下", "帮我记个"))
    timed_reminder = "提醒" in source and (
        _TIME_RE.search(source) is not None or _WEEKDAY_RE.search(source) is not None or
        any(word in source for word in ("今天", "明天", "后天")))
    return strong or timed_reminder
