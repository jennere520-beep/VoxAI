"""Local facts about civil dates. Do not interpret material to dictate or send."""
from datetime import date, timedelta
import re
import unicodedata

from core.schedule_service import chinese_integer


_N = r"[0-9零〇一二两三四五六七八九十]{1,3}"
_Y = r"(?:[0-9]{4}|[零〇一二三四五六七八九]{4})"
_DAY = rf"(?:(?:{_Y}年|今年|明年|去年)?(?:{_N}月)?{_N}[日号]|(?:{_Y}年|今年|明年|去年)?{_N}月{_N}|\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}})"
CALENDAR_EXPRESSION = rf"(?:大前天|前天|昨天|今天|今日|明天|后天|大后天|现在|{_DAY})"
_Q = re.compile(rf"(?:请问(?:一下)?|麻烦(?:你)?(?:告诉我|查一下)?|告诉我|我想(?:知道|问(?:一下)?)|帮我(?:查(?:一下)?|算(?:一下)?))?[,，]?"
                rf"(?P<when>{CALENDAR_EXPRESSION})?[,，]?(?:(?:的?日期)(?:是)?多少|(?:的?日期)?(?:是|在)?(?:几月几[日号]|几[日号]|(?:星期|周|礼拜)几|什么日期|多少[日号]))"
                rf"(?:[，, ]*(?:是)?(?:星期|周|礼拜)几)?(?:呢|啊|呀|来着|了)?")
_WK = "一二三四五六日"
_REL = {"大前天":-3,"前天":-2,"昨天":-1,"今天":0,"今日":0,"现在":0,"明天":1,"后天":2,"大后天":3}
_DIGITS = str.maketrans("零〇一二三四五六七八九","00123456789")

class CalendarAnswer(str):
    """No online lookup/synthesis is needed for this system-clock fact."""


def resolve_calendar_day(expression, *, today):
    when = unicodedata.normalize("NFKC", expression.strip())
    if when in _REL:
        return today + timedelta(days=_REL[when])
    if re.fullmatch(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", when):
        return date(*(int(v) for v in re.split(r"[-/.]", when)))
    match = re.fullmatch(rf"(?:(?P<year>{_Y})年|(?P<relative>今年|明年|去年))?(?:(?P<month>{_N})月)?(?P<day>{_N})[日号]?", when)
    if not match:
        raise ValueError("Unsupported civil date")
    year = (int(match["year"].translate(_DIGITS)) if match["year"] else
            today.year + {"明年":1, "去年":-1}.get(match["relative"], 0))
    month = chinese_integer(match["month"]) if match["month"] else today.month
    return date(year, month, chinese_integer(match["day"]))


def calendar_answer(text, *, today=None):
    value = unicodedata.normalize("NFKC", str(text or "")).strip(" \t\r\n。.!！？?，,")
    value = re.sub(r"\s+", "", value)
    # Only full calendar questions; do not consume '提醒我今天几号开会' or titles.
    q = _Q.fullmatch(value)
    if not q:
        return None
    anchor = today or date.today()
    try:
        day = resolve_calendar_day(q["when"] or "今天", today=anchor)
    except (ValueError, OverflowError):
        return CalendarAnswer("这个日期不存在，请确认年月日。")
    return CalendarAnswer(f"{day.year}年{day.month}月{day.day}日，星期{_WK[day.weekday()]}。")
