"""A signer's name, not a general memory/context provider. All lookups stay local."""
import re
import sqlite3


_MEMO_LABELS = ("文书署名", "本人姓名", "我的姓名", "我的名字")
_SEP = (":", "：", "是")
_NAME = re.compile(r"(?:[\u3400-\u9fff]{1,8}(?:·[\u3400-\u9fff]{1,8}){0,3}|"
                   r"[^\W\d_]+(?:[ ·’'\-][^\W\d_]+){0,5})")


def memo_signature_patterns():
    return tuple(prefix + sep + "%" for prefix in _MEMO_LABELS for sep in _SEP) + (
        "我的名字叫%", "我的姓名叫%")


def _usable(value):
    value = value.strip() if isinstance(value, str) else ""
    if (not value or len(value) > 48 or not _NAME.fullmatch(value)
            or value in {"姓名","本人姓名","申请人","待填写","某某","待确认"}
            or (" " not in value and "·" not in value and len(value) > 8
                and all("\u3400" <= ch <= "\u9fff" for ch in value))):
        return ""
    return value


def preferred_signature(snippets=None, memos=None):
    """Explicit encrypted quick profile wins. Never infer identity from ordinary diary text."""
    try:
        primary = snippets.document_signature() if snippets is not None else ""
        if primary:
            return _usable(primary)
        if memos is None:
            return ""
        rows = memos.document_signature_candidates(memo_signature_patterns())
        if len(rows) > 8:
            return ""  # Ambiguous history: ask the user to set one authoritative profile.
        names = set()
        for row in rows:
            match = re.fullmatch(r"(?:(?:文书署名|本人姓名|我的姓名|我的名字)(?:[:：是]|叫做?)|"
                                 r"(?:姓名|名字)[:：])(.+)", row.strip())
            name = _usable(match[1].strip().rstrip("。").strip()) if match else ""
            if not name:
                return ""
            names.add(name)
        return names.pop() if len(names) == 1 else ""
    except (AttributeError, OSError, ValueError, sqlite3.Error):
        return ""
