"""Public V4 local-assistant API with corrected duration/SQLite handling."""
from __future__ import annotations

import re
import sqlite3

import core.local_assistant_impl as _impl
from core.local_assistant_impl import *  # noqa: F401,F403
from core.local_assistant_impl import TimerService as _TimerService


def parse_duration_seconds(text: str):
    """Parse additive durations without double-counting the spoken half hour."""
    source = str(text or "")
    total = 0.0
    number = r"([0-9]+|[零〇一二两三四五六七八九十百]+)"

    def mixed_hours(match):
        nonlocal total
        total += (_impl._chinese_number(match[1] or match[2]) + .5) * 3600
        return " "

    def quarter(match):
        nonlocal total
        total += _impl._chinese_number(match[1]) * 900
        return " "

    source = re.sub(rf"{number}个?半(?:小时|钟头)|{number}(?:小时|钟头)半", mixed_hours, source)
    source = re.sub(number + r"刻钟", quarter, source)
    for unit, seconds in ((r"半(?:个)?(?:小时|钟头)", 1800), (r"半分钟", 30)):
        source, count = re.subn(unit, " ", source)
        total += count * seconds
    for match in _impl._DURATION_RE.finditer(source):
        value = _impl._chinese_number(match.group("number"))
        unit = match.group("unit")
        total += value * (3600 if unit in {"小时", "钟头"}
                          else 60 if unit.startswith("分") else 1)
    return int(round(total)) if total > 0 else None


# LocalCommandRouter is implemented in the frozen implementation module; its
# global parser is deliberately replaced with the corrected public function.
_impl.parse_duration_seconds = parse_duration_seconds


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class TimerService(_TimerService):
    def _connect(self):
        connection = sqlite3.connect(
            str(self.db_path), timeout=5.0, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        return connection
