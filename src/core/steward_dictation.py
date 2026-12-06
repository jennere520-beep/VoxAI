"""Local parse of explicit fill-the-current-text-field requests."""
import re
import unicodedata


_DEST = r"(?:到|在|进|入)?(?:当前|这个|那个)?(?:对[话画]框|聊天框|输入框|文本框)(?:里(?:面)?|中)?"
_PLEASE = r"(?:(?:请(?:你)?|麻烦(?:你)?|你|帮我|给我)\s*){0,4}"
_BODY = r"(?:(?:下面|以下|接下来|后面)的?)?(?:(?:这段|这些|这句|一段|一句)?(?:文字|内容|文本|话))"
_SEP = " \t，,：:。；;！!"
_BEFORE = tuple(re.compile(item) for item in (
    rf"^{_PLEASE}(?:在)?{_DEST}(?:给我|帮我)?(?:输入|填入|键入|打出|写入)(?:{_BODY})?",
    rf"^{_PLEASE}(?:把{_BODY})?(?:输入|填入|键入|打出|写入){_DEST}(?:{_BODY})?",
    rf"^{_PLEASE}(?:输入|填入|键入|打出|写入){_BODY}(?:{_DEST})?",
))
_AFTER = re.compile(
    rf"(?:\s*[,，。；;]\s*{_PLEASE}|(?:然后)?(?:你帮我|帮我|请你|麻烦你|给我))"
    rf"(?:把(?:上面|上述|刚才)?(?:的)?(?:这段|这句|这些)?(?:话|内容|文字|文本))?"
    rf"(?:输入|填入|键入|打出|写入){_DEST}(?:吧|一下)?[。！!.\s]*$")
_CANCEL = re.compile(r"^(?:算了|取消(?:输入|听写)?|停止输入|这次不输入)[。！!.\s]*$")
_REFER_BACK = r"(?:我)?(?:上面|上述|前面|刚才(?:说)?|刚刚(?:说)?)(?:的)?(?:那句|那段|这段|那些)?(?:话|内容|文字|文本)"
_PAST = re.compile(rf"^{_PLEASE}(?:(?:把|将){_REFER_BACK}(?:输入|填入|键入|写入){_DEST}|"
                   rf"(?:输入|填入|写入){_REFER_BACK}{_DEST})(?:吧|一下)?[。！!.\s]*$")


def literal_body(value):
    clean = str(value or "").strip()
    # One spoken line of data, never a key command. Treat literal newlines or
    # controls as spaces so paste cannot drive consoles or shortcut handling.
    clean = "".join(" " if unicodedata.category(ch) in {"Cc", "Zl", "Zp"} else ch for ch in clean)
    for start, end in (("“", "”"), ('"', '"'), ("「", "」"), ("『", "』")):
        if clean.startswith(start) and clean.rstrip("。！!. ").endswith(end):
            return clean.rstrip("。！!. ")[1:-1].strip()
    return clean


def parse_dictation(value):
    """Return (body or empty for next turn) only for a bounded explicit command."""
    text = str(value or "").strip()
    for pattern in _BEFORE:
        match = pattern.match(text)
        if match:
            tail = text[match.end():].lstrip()
            if tail.startswith(("吗", "么", "有什么", "是什么意思")) or tail in {"？", "?"}:
                return None
            return literal_body(tail.lstrip(_SEP))
    trailing = _AFTER.search(text)
    if trailing:
        body = literal_body(text[:trailing.start()].rstrip(" \t，,；;"))
        return body or None
    return None


def cancel_dictation(value):
    return bool(_CANCEL.fullmatch(str(value or "").strip()))


def refers_to_previous_dictation(value):
    return bool(_PAST.fullmatch(str(value or "").strip()))
