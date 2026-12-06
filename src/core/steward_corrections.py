"""Opt-in, bounded local corrections. Never learns from model or tool results."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import unicodedata

from core.steward_dialogue import is_cancel, non_action
from core.steward_intents import drive_root_request, local_navigation_request


LIMIT = 64
_RISK = re.compile(r"密码|密钥|验证码|授权|删除|清空|格式化|卸载|绕过|转账|发(?:送|布)|付费|安装|关机|重启|脚本|命令行|终端")
_BAD = re.compile(r"[\x00-\x1f\\/:*?<>|;&`$]")
_LABEL = r"[\w +.()（）·《》\-]{1,60}"
_OPEN = re.compile(r"^(?:(?:请|帮我|给我|用资源管理器)\s*)*(?:打开|启动|进入)")
_LEARN = re.compile(r"^(?:请)?(?:以后我说|记住我说|记住这个说法[，,:：]?我说)\s*(.+?)\s*[,，]?(?:就(?:帮我)?|意思是|指的是)\s*(.+)$")
_FIX = re.compile(r"^(?:(?:不对|不是这个|刚才理解错了|你理解错了|你听错了)[，,。 ]*(?:我说的?是|我的意思是|应该是|应该|是|改成)?|纠正[：:，,]?)\s*(.+)$")
_RESERVED = re.compile(r"^(?:确认|记住|不对|纠正|查看(?:修正|管家修正)|忘记修正|删除修正|(?:开始|停止|结束|开启|关闭|退出|进入)(?:连续|对话|聊天|聆听|语音|本地唤醒))")


def display(text):
    return unicodedata.normalize("NFKC", str(text or "")).strip(" \t。，,！？!?「」『』\"“”")


def alias_key(text):
    text = display(text)
    if not 2 <= len(text) <= 72 or text in {"打开", "打开软件", "打开文件", "找文件", "播放", "放首歌", "确认"}:
        return ""
    if _BAD.search(text) or _RISK.search(text) or _RESERVED.search(text) or is_cancel(text) or non_action(text):
        return ""
    return re.sub(r"\s+", "", text).casefold()


def target_command(value, previous=""):
    text = display(value)
    letter = drive_root_request(text)
    if not letter and _OPEN.match(display(previous)):
        letter = drive_root_request("打开" + text)
    if letter:
        return "打开" + letter + "盘"
    nav = local_navigation_request(text)
    if nav is None and _OPEN.match(display(previous)):
        nav = local_navigation_request("打开" + text)
    if nav and nav[0] == "windows_page":
        return "打开蓝牙设置" if nav[1] == "bluetooth" else "打开系统设置"
    if _BAD.search(text) or _RISK.search(text) or non_action(text):
        return ""
    app = re.fullmatch(r"(?:打开|启动)(?:本机)?(?:软件|应用(?:程序)?)\s*(" + _LABEL + ")", text)
    if app and app[1].strip():
        return "打开软件 " + app[1].strip()
    file = re.fullmatch(r"(?:查找|搜索|找)(?:本机)?(?:文件|文档)\s*(" + _LABEL + ")", text)
    if file and file[1].strip():
        return "找文件 " + file[1].strip()
    return ""


@dataclass(frozen=True)
class Correction:
    original: str
    command: str

    @property
    def key(self):
        return alias_key(self.original)


def correction_request(text, last=""):
    """Return None for a normal utterance, False for an invalid correction."""
    text = display(text)
    explicit = _LEARN.fullmatch(text)
    contextual = _FIX.fullmatch(text) if not explicit else None
    if explicit:
        original, target = explicit.groups()
    elif contextual:
        original, target = last, contextual[1]
    else:
        return None
    original = display(original)
    action = target_command(target, original)
    return Correction(original, action) if alias_key(original) and action else False


class CorrectionStore:
    def __init__(self, path):
        self.path = Path(path)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=.45)

    def entries(self):
        if not self.path.is_file():
            return ()
        with closing(self._connect()) as db:
            rows = db.execute("SELECT original, command FROM corrections ORDER BY rowid LIMIT ?", (LIMIT,)).fetchall()
        return tuple(Correction(a, c) for a, c in rows if alias_key(a) and target_command(c) == c)

    def get(self, text):
        key = alias_key(text)
        if not key or not self.path.is_file():
            return None
        with closing(self._connect()) as db:
            row = db.execute("SELECT original, command FROM corrections WHERE phrase=?", (key,)).fetchone()
        if row and alias_key(row[0]) == key and target_command(row[1]) == row[1]:
            return Correction(*row)
        return None

    def save_confirmed(self, rule, expected):
        if not isinstance(rule, Correction) or not rule.key or target_command(rule.command) != rule.command:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS corrections (phrase TEXT PRIMARY KEY, original TEXT NOT NULL, command TEXT NOT NULL)")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT command FROM corrections WHERE phrase=?", (rule.key,)).fetchone()
            if (row[0] if row else None) != expected or (row is None and db.execute("SELECT count(*) FROM corrections").fetchone()[0] >= LIMIT):
                return False
            db.execute("INSERT INTO corrections VALUES (?, ?, ?) ON CONFLICT(phrase) DO UPDATE SET original=excluded.original, command=excluded.command",
                       (rule.key, rule.original, rule.command))
        return True

    def forget_confirmed(self, rule):
        if not isinstance(rule, Correction) or not self.path.is_file():
            return False
        with closing(self._connect()) as db, db:
            return db.execute("DELETE FROM corrections WHERE phrase=? AND command=?", (rule.key, rule.command)).rowcount == 1
