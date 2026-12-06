"""Work/rest routines, life schedule and deterministic pet interaction."""
from __future__ import annotations

import json
import random
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.reminder_messages import choose_memory_variant, reminder_variants


DEFAULT_ROUTINES = (
    {"id": "work_start", "label": "上班", "time": "09:00", "enabled": False},
    {"id": "lunch", "label": "吃午饭", "time": "12:00", "enabled": False},
    {"id": "nap_start", "label": "午睡", "time": "13:00", "enabled": False},
    {"id": "nap_end", "label": "结束午睡", "time": "14:00", "enabled": False},
    {"id": "off_work", "label": "下班", "time": "18:00", "enabled": False},
    {"id": "sleep", "label": "睡觉", "time": "23:00", "enabled": False},
)


@dataclass(frozen=True)
class ReminderEvent:
    event_id: str
    kind: str
    label: str
    message: str


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def normalized_routines(value) -> list:
    saved = {}
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            routine_id = str(item.get("id") or "").strip()
            if routine_id:
                saved[routine_id] = item
    result = []
    for default in DEFAULT_ROUTINES:
        item = dict(default)
        item.update(saved.get(default["id"], {}))
        clock = str(item.get("time") or default["time"])
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
            clock = default["time"]
        item.update({"id": default["id"], "label": default["label"],
                     "time": clock, "enabled": bool(item.get("enabled", False))})
        result.append(item)
    return result


class CompanionService:
    """Generate bounded, non-LLM companion responses from user settings."""

    ROUTINE_ALIASES = {
        "上班": "work_start", "开工": "work_start",
        "午饭": "lunch", "吃饭": "lunch", "吃午饭": "lunch",
        "午睡": "nap_start", "结束午睡": "nap_end", "午休结束": "nap_end",
        "下班": "off_work", "睡觉": "sleep", "睡眠": "sleep",
    }

    def __init__(self, config):
        self.config = config
        self._variant_selector = None

    def mode(self) -> str:
        value = str(self.config.get("companion_mode", "normal"))
        return value if value in {"normal", "comfort", "roast"} else "normal"

    @staticmethod
    def mode_introduction(value: str) -> str:
        introductions = {
            "normal": "正常模式已就位～我是你的日常小搭档，会自然简洁地陪你计时、提醒休息和处理指令。",
            "comfort": "安抚模式抱抱你～我会把语气放轻，先照顾情绪，再温柔提醒你休息、吃饭和完成计划。",
            "roast": "吐槽模式上线～我会用不伤人的小吐槽催你专注和休息，嘴上调皮，办事照样靠谱。",
        }
        return introductions.get(str(value or ""), introductions["normal"])

    def location_for(self, kind: str) -> str:
        key = "companion_work_location" if kind in {
            "work_start", "lunch", "nap_start", "nap_end", "off_work", "work", "rest"
        } else "companion_home_location"
        return str(self.config.get(key, "") or "").strip()[:40]

    def location_presence(self) -> str:
        """Return only a coarse scene; base/V3 callers have no live presence."""
        return "unknown"

    def set_variant_selector(self, selector) -> None:
        """Attach a scheduler-backed selector without coupling copy to SQLite."""
        self._variant_selector = selector if callable(selector) else None

    def render(self, kind: str, label: str) -> str:
        mode = self.mode()
        presence = self.location_presence()
        choices = reminder_variants(kind, mode, presence, label)
        key = f"{kind}|{presence}|{mode}"
        if self._variant_selector is not None:
            return self._variant_selector(key, choices)
        return choose_memory_variant(key, choices)

    def interact(self, text: str) -> Optional[str]:
        source = str(text or "")
        if not any(word in source for word in (
                "我累了", "好累", "压力大", "安慰我", "陪陪我", "陪我",
                "吐槽一下", "吐槽我", "鼓励我", "不开心", "焦虑")):
            return None
        if self.mode() == "roast" or "吐槽" in source:
            return "可以累，但别把‘先刷五分钟’刷成一小时。先做最小的一步，然后去休息。"
        if self.mode() == "comfort" or any(word in source for word in ("压力", "安慰", "不开心", "焦虑")):
            return "我在。先慢慢呼吸一下，不必现在解决所有事情；告诉我下一件最小的事，我们一步一步来。"
        return "收到，先休息两分钟、喝口水。回来后只处理眼前最重要的一件事。"

    def configure_from_text(self, text: str) -> Optional[str]:
        source = str(text or "")
        match = re.search(
            r"(?:设置|修改|把)?(?P<label>上班|开工|午饭|吃午饭|吃饭|午睡|午休结束|结束午睡|下班|睡觉|睡眠)"
            r"(?:提醒|时间|作息)?(?:设置为|改为|到|是)?\s*(?P<hour>\d{1,2})"
            r"(?:点|:|：)(?P<minute>\d{1,2})?分?", source)
        if not match:
            return None
        hour = int(match.group("hour"))
        minute = int(match.group("minute") or 0)
        if hour > 23 or minute > 59:
            return "时间格式不正确，请使用0点到23点59分。"
        label = match.group("label")
        routine_id = self.ROUTINE_ALIASES[label]
        routines = normalized_routines(self.config.get("companion_routines", []))
        for item in routines:
            if item["id"] == routine_id:
                item["time"] = f"{hour:02d}:{minute:02d}"
                item["enabled"] = True
                display = item["label"]
                break
        self.config.set("companion_routines", routines)
        self.config.set("automatic_greetings_enabled", True)
        return f"已把{display}问候设置为{hour:02d}:{minute:02d}，自动问候已开启。"

    def describe_routines(self) -> str:
        enabled = [item for item in normalized_routines(
            self.config.get("companion_routines", [])) if item["enabled"]]
        if not enabled:
            return "目前还没有启用作息问候，可以在总设置的“宠物助手”中配置。"
        prefix = ("自动问候总开关已关闭；已保留的单项设置："
                  if not self.config.get("automatic_greetings_enabled", True)
                  else "当前作息问候：")
        return prefix + "、".join(
            f"{item['label']}{item['time']}" for item in enabled) + "。"


class RoutineScheduler:
    """Persist daily de-duplication and alternating work/rest phases."""

    def __init__(self, config, db_path: Path):
        self.config = config
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                "create table if not exists routine_fires ("
                "event_id text not null, day text not null, fired_at real not null, "
                "primary key(event_id,day));"
                "create table if not exists assistant_state ("
                "key text primary key, value text not null);"
            )
        self.companion = CompanionService(config)
        self.attach_companion(self.companion)

    def _connect(self):
        connection = sqlite3.connect(
            str(self.db_path), timeout=5.0, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        return connection

    def _mark_daily_once(self, event_id: str, day: str, now: float) -> bool:
        try:
            with self._connect() as connection:
                connection.execute(
                    "insert into routine_fires(event_id,day,fired_at) values(?,?,?)",
                    (event_id, day, now))
            return True
        except sqlite3.IntegrityError:
            return False

    def _state(self, key: str):
        with self._connect() as connection:
            row = connection.execute(
                "select value from assistant_state where key=?", (key,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["value"])
        except (ValueError, TypeError):
            return None

    def _set_state(self, key: str, value) -> None:
        encoded = json.dumps(value, ensure_ascii=False)
        with self._connect() as connection:
            connection.execute(
                "insert into assistant_state(key,value) values(?,?) "
                "on conflict(key) do update set value=excluded.value", (key, encoded))

    def attach_companion(self, companion) -> None:
        """Use one companion instance and persist its anti-repeat history."""
        self.companion = companion
        setter = getattr(companion, "set_variant_selector", None)
        if callable(setter):
            setter(self._choose_message_variant)

    def _choose_message_variant(self, key: str, choices) -> str:
        values = tuple(choices)
        if not values:
            return ""
        state = self._state("reminder_variant_history") or {}
        if not isinstance(state, dict):
            state = {}
        raw_history = state.get(str(key), [])
        history = [
            int(index) for index in raw_history
            if isinstance(index, int) and 0 <= int(index) < len(values)]
        exact_recent = set(history[-10:])
        body_recent = {index % 6 for index in history[-4:]} if len(values) == 30 else set()
        candidates = [
            index for index in range(len(values))
            if index not in exact_recent and index % 6 not in body_recent]
        if not candidates:
            candidates = [
                index for index in range(len(values)) if index not in exact_recent]
        if not candidates:
            candidates = list(range(len(values)))
        selected = random.SystemRandom().choice(candidates)
        state[str(key)] = (history + [selected])[-12:]
        # There are currently fewer than one hundred scene/mode keys. Bound the
        # state anyway so future triggers cannot grow the local database forever.
        if len(state) > 120:
            state = dict(list(state.items())[-120:])
        self._set_state("reminder_variant_history", state)
        return values[selected]

    def _work_break_due(self, now: float) -> list:
        if not self.config.get("work_break_enabled", False):
            self._set_state("work_break", {})
            return []
        work_minutes = max(5, min(240, int(self.config.get("work_minutes", 45))))
        rest_minutes = max(1, min(60, int(self.config.get("rest_minutes", 10))))
        state = self._state("work_break") or {}
        phase = state.get("phase")
        end_at = float(state.get("end_at") or 0)
        if phase not in {"work", "rest"} or end_at <= 0:
            self._set_state("work_break", {"phase": "work", "end_at": now + work_minutes * 60})
            return []
        if now < end_at:
            return []
        next_phase = "rest" if phase == "work" else "work"
        duration = rest_minutes if next_phase == "rest" else work_minutes
        self._set_state("work_break", {"phase": next_phase, "end_at": now + duration * 60})
        message = self.companion.render(next_phase, "休息" if next_phase == "rest" else "工作")
        return [ReminderEvent(f"work-break-{int(now)}", next_phase, next_phase, message)]

    def proactive_allowed(self) -> bool:
        """Compatibility hook for activity-aware runtime schedulers."""
        return True

    def due(self, now: Optional[datetime] = None) -> tuple:
        current = now or datetime.now()
        timestamp = current.timestamp()
        events = self._work_break_due(timestamp)
        if (not self.config.get("automatic_greetings_enabled", True)
                or not self.proactive_allowed()):
            return tuple(events)
        minute_of_day = current.hour * 60 + current.minute
        for routine in normalized_routines(self.config.get("companion_routines", [])):
            if not routine["enabled"]:
                continue
            hour, minute = map(int, routine["time"].split(":"))
            scheduled = hour * 60 + minute
            # A ten-minute grace window catches laptop wake/startup without
            # replaying an old reminder much later in the day.
            if not (scheduled <= minute_of_day <= scheduled + 10):
                continue
            if not self._mark_daily_once(routine["id"], current.date().isoformat(), timestamp):
                continue
            events.append(ReminderEvent(
                f"routine-{routine['id']}-{current.date().isoformat()}",
                routine["id"], routine["label"],
                self.companion.render(routine["id"], routine["label"])))
        return tuple(events)
