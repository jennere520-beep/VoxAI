"""Deterministic V4 local commands for F7 and desktop-pet actions."""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.app_launcher import AppLauncher, LaunchDecision
from core.companion_service import CompanionService
from core.reminder_messages import choose_memory_variant, timer_completion_variants


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
              "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_DURATION_RE = re.compile(
    r"(?P<number>\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百]+)\s*"
    r"(?P<unit>秒钟?|分钟?|小时|钟头)")


@dataclass(frozen=True)
class TimerRecord:
    timer_id: int
    kind: str
    label: str
    end_at: float
    created_at: float

    @property
    def remaining_seconds(self) -> int:
        return max(0, int(round(self.end_at - time.time())))


@dataclass(frozen=True)
class LocalCommandResult:
    handled: bool
    text: str = ""
    action: str = ""
    notification_only: bool = True
    payload: Optional[object] = None


def _chinese_number(text: str) -> float:
    if text.isdigit():
        return float(text)
    try:
        return float(text)
    except ValueError:
        pass
    if text in _CN_DIGITS:
        return float(_CN_DIGITS[text])
    total, current = 0, 0
    for char in text:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
    return float(total + current)


def parse_duration_seconds(text: str) -> Optional[int]:
    """Parse a spoken Chinese duration, including 一/两/十/半小时."""
    total = 0.0
    for match in _DURATION_RE.finditer(str(text or "")):
        value = _chinese_number(match.group("number"))
        unit = match.group("unit")
        total += value * (3600 if unit in {"小时", "钟头"}
                          else 60 if unit.startswith("分") else 1)
    if "半小时" in text or "半个小时" in text or "半钟头" in text:
        total += 1800
    if "一个半小时" in text or "一小时半" in text:
        # The generic parser already counted 一小时; only add the half here.
        if total < 3600:
            total += 3600
        total += 1800
    return int(round(total)) if total > 0 else None


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}小时")
    if minutes:
        parts.append(f"{minutes}分钟")
    if secs or not parts:
        parts.append(f"{secs}秒")
    return "".join(parts)


class TimerService:
    MAX_COUNTDOWN_SECONDS = 7 * 24 * 3600
    MAX_FOCUS_SECONDS = 12 * 3600

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                "create table if not exists timers ("
                "id integer primary key autoincrement, kind text not null, "
                "label text not null, end_at real not null, created_at real not null, "
                "status text not null default 'active')")

    def _connect(self):
        connection = sqlite3.connect(str(self.db_path), timeout=5.0)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _from_row(row) -> TimerRecord:
        return TimerRecord(int(row["id"]), str(row["kind"]), str(row["label"]),
                           float(row["end_at"]), float(row["created_at"]))

    def create(self, seconds: int, kind: str = "countdown", label: str = "") -> TimerRecord:
        seconds = int(seconds)
        maximum = self.MAX_FOCUS_SECONDS if kind == "focus" else self.MAX_COUNTDOWN_SECONDS
        if seconds <= 0 or seconds > maximum:
            raise ValueError("duration out of range")
        now = time.time()
        with self._connect() as connection:
            cursor = connection.execute(
                "insert into timers(kind,label,end_at,created_at,status) values(?,?,?,?, 'active')",
                (kind, str(label or "").strip(), now + seconds, now),
            )
            timer_id = int(cursor.lastrowid)
        return TimerRecord(timer_id, kind, str(label or "").strip(), now + seconds, now)

    def active(self) -> tuple:
        now = time.time()
        with self._connect() as connection:
            rows = connection.execute(
                "select id,kind,label,end_at,created_at from timers "
                "where status='active' and end_at>? order by end_at", (now,)).fetchall()
        return tuple(self._from_row(row) for row in rows)

    def collect_due(self, now: Optional[float] = None) -> tuple:
        current = time.time() if now is None else float(now)
        with self._connect() as connection:
            rows = connection.execute(
                "select id,kind,label,end_at,created_at from timers "
                "where status='active' and end_at<=? order by end_at", (current,)).fetchall()
            ids = [int(row["id"]) for row in rows]
            if ids:
                connection.executemany(
                    "update timers set status='fired' where id=? and status='active'",
                    [(timer_id,) for timer_id in ids],
                )
        return tuple(self._from_row(row) for row in rows)

    def cancel(self, timer_id: Optional[int] = None) -> int:
        with self._connect() as connection:
            if timer_id is None:
                cursor = connection.execute(
                    "update timers set status='cancelled' where status='active'")
            else:
                cursor = connection.execute(
                    "update timers set status='cancelled' where status='active' and id=?",
                    (int(timer_id),),
                )
            return int(cursor.rowcount)


class LocalCommandRouter:
    """Route only explicit local intents; everything else falls back to V3 F7."""

    def __init__(self, config, timer_service: TimerService,
                 app_launcher: Optional[AppLauncher] = None):
        self.config = config
        self.timers = timer_service
        self.app_launcher = app_launcher

    @staticmethod
    def _timer_label(text: str) -> str:
        match = re.search(r"提醒我(?P<label>.+)$", text)
        if not match:
            return ""
        label = re.sub(r"[，。,.！!？?]+$", "", match.group("label").strip())
        return label[:80]

    def _route_timer(self, text: str) -> LocalCommandResult:
        compact = re.sub(r"\s+", "", text)
        if any(phrase in compact for phrase in ("取消计时", "取消倒计时", "停止计时", "结束专注")):
            count = self.timers.cancel()
            message = f"已取消{count}个计时任务。" if count else "当前没有正在进行的计时任务。"
            return LocalCommandResult(True, message, "timer_cancel")
        if any(phrase in compact for phrase in ("还有多久", "查看计时", "计时器列表", "专注多久")):
            active = self.timers.active()
            if not active:
                return LocalCommandResult(True, "当前没有正在进行的计时任务。", "timer_list")
            items = []
            for timer in active[:5]:
                name = "专注" if timer.kind == "focus" else (timer.label or "倒计时")
                items.append(f"{name}还剩{format_duration(timer.remaining_seconds)}")
            return LocalCommandResult(True, "；".join(items) + "。", "timer_list", payload=active)

        timer_words = ("倒计时", "计时器", "计时", "提醒我", "专注")
        if not any(word in compact for word in timer_words):
            return LocalCommandResult(False)
        seconds = parse_duration_seconds(compact)
        if seconds is None:
            return LocalCommandResult(True, "请告诉我时长，例如“专注25分钟”或“10分钟后提醒我喝水”。",
                                      "timer_invalid")
        kind = "focus" if "专注" in compact else "countdown"
        label = self._timer_label(compact)
        try:
            timer = self.timers.create(seconds, kind, label)
        except ValueError:
            maximum = "12小时" if kind == "focus" else "7天"
            return LocalCommandResult(True, f"时长超出范围，本次{kind == 'focus' and '专注' or '倒计时'}最长支持{maximum}。",
                                      "timer_invalid")
        if kind == "focus":
            message = f"已开始{format_duration(seconds)}专注。时间到我会提醒你休息。"
        elif label:
            message = f"好的，{format_duration(seconds)}后提醒你{label}。"
        else:
            message = f"已开始{format_duration(seconds)}倒计时。"
        return LocalCommandResult(True, message, "timer_start", payload=timer)

    def _route_mode(self, text: str) -> LocalCommandResult:
        modes = {"正常模式": "normal", "普通模式": "normal",
                 "安抚模式": "comfort", "吐槽模式": "roast"}
        for phrase, value in modes.items():
            if phrase in text and any(word in text for word in ("切换", "进入", "开启", "改成", "使用")):
                self.config.set("companion_mode", value)
                return LocalCommandResult(True, CompanionService.mode_introduction(value),
                                          "companion_mode", payload=value)
        return LocalCommandResult(False)

    def _route_app(self, text: str) -> LocalCommandResult:
        if self.app_launcher is None:
            return LocalCommandResult(False)
        if self.app_launcher._pending and (
                "确认打开" in text or re.search(r"第[一二三123]个", text)):
            decision = self.app_launcher.confirm(text)
            return LocalCommandResult(True, decision.message, "app_" + decision.status,
                                      payload=decision)
        if not re.search(r"(?:打开|启动|运行|唤起).+", text):
            return LocalCommandResult(False)
        # Do not let generic "开启" capture feature switches as application names.
        if any(feature in text for feature in ("专注", "倒计时", "模式", "提醒")):
            return LocalCommandResult(False)
        decision = self.app_launcher.decide(text)
        return LocalCommandResult(True, decision.message, "app_" + decision.status,
                                  payload=decision)

    def route(self, text: str) -> LocalCommandResult:
        if not self.config.get("local_commands_enabled", True):
            return LocalCommandResult(False)
        source = str(text or "").strip()
        if not source:
            return LocalCommandResult(False)
        for handler in (self._route_timer, self._route_mode, self._route_app):
            result = handler(source)
            if result.handled:
                return result
        return LocalCommandResult(False)

    @staticmethod
    def due_message(timer: TimerRecord, mode: str = "normal") -> str:
        choices = timer_completion_variants(timer, mode)
        key = "timer_focus" if timer.kind == "focus" else (
            "timer_label" if timer.label else "timer_countdown")
        return choose_memory_variant(f"{mode}|{key}", choices)
