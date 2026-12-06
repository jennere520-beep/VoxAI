"""VoxAI-only playback/browser choices and safe website search templates."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, urlsplit

from core.disk_inventory import _safe_path


CONFIG_KEY = "steward_media_defaults"
PLAYER_LABELS = {"movie": "视频播放器", "music": "音乐播放器", "browser": "网页浏览器"}
SITE_LABELS = {"movie": "电影", "music": "音乐", "resource": "其他资源"}
_BLOCKED_PROGRAMS = frozenset({
    "cmd", "powershell", "pwsh", "wscript", "cscript", "mshta", "rundll32", "regsvr32",
    "regedit", "reg", "python", "pythonw", "py", "node", "bash", "wsl", "conhost",
    "winget", "msiexec", "explorer", "voxai",
})


def browser_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2500:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in value) or "\\" in value:
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
        return (parts.scheme == "https" and value.startswith("https://")
                and bool(parts.hostname) and not parts.username and not parts.password
                and "@" not in parts.netloc and "%" not in parts.netloc
                and (port is None or 1 <= port <= 65535))
    except ValueError:
        return False


def validate_template(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if (len(text) > 1500 or text.count("{query}") != 1
            or "{" in text.replace("{query}", "") or "}" in text.replace("{query}", "")
            or not browser_url(text.replace("{query}", "VoxAITest"))):
        raise ValueError("请输入 HTTPS 搜索地址，且在关键词位置放一个 {query}。")
    if "{query}" in urlsplit(text).netloc:
        raise ValueError("{query} 必须在搜索路径或参数中，不能放在网站域名里。")
    if re.search(r"(?:[?&#;])(?:api[_-]?key|access[_-]?token|token|password|passwd|secret|authorization)=",
                 text, re.I):
        raise ValueError("搜索网址不能包含密钥、登录令牌或密码。")
    return text


@dataclass(frozen=True)
class SearchSite:
    kind: str
    name: str
    template: str

    def url(self, query):
        value = str(query or "").strip()
        if not 1 <= len(value) <= 160 or any(ord(c) < 32 for c in value):
            return ""
        output = self.template.replace("{query}", quote(value, safe=""))
        return output if browser_url(output) else ""

    def aliases(self):
        host = urlsplit(self.template).hostname or ""
        label = SITE_LABELS[self.kind]
        aliases = (self.name, host, "默认" + label + "站", label + "站", label + "网站", "默认" + label + "网站")
        if self.kind == "resource":
            aliases += ("资源站", "资源网站", "默认资源站", "默认资源网站")
        return frozenset(re.sub(r"\s+", "", word).casefold() for word in aliases if word)


class MediaDefaults:
    def __init__(self, settings=None):
        settings = settings if isinstance(settings, dict) else {}
        self.players = {}
        self.sites = {}
        self.web_first = set()
        for kind in PLAYER_LABELS:
            path = settings.get(kind + "_player", "")
            if isinstance(path, str) and len(path) <= 1024:
                self.players[kind] = path
        for kind, label in SITE_LABELS.items():
            try:
                template = validate_template(settings.get(kind + "_url"))
            except ValueError:
                template = ""
            if template:
                raw = settings.get(kind + "_site_name", "")
                name = raw.strip()[:32] if isinstance(raw, str) else ""
                host = urlsplit(template).hostname or ""
                self.sites[kind] = SearchSite(kind, name or host or label + "网站", template)
                if settings.get(kind + "_web_first") is True:
                    self.web_first.add(kind)

    def named(self, name):
        key = re.sub(r"\s+", "", name).casefold()
        return tuple(site for site in self.sites.values() if key in site.aliases())


def player_path(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1024:
        return None
    path = Path(value)
    normalized = path.stem.casefold()
    if (path.suffix.casefold() != ".exe" or normalized in _BLOCKED_PROGRAMS
            or re.fullmatch(r"(?:python[w]?|node)\d+(?:\.\d+)*", normalized)
            or not _safe_path(path) or not path.is_file()):
        return None
    return path


def open_target(target, selected="", *, fallback_to_system=True):
    """Open through an explicitly chosen executable, or the system association.

    Return True only if a configured app failed and the system opened instead.
    Targets must already have been validated as an authorized file or HTTPS URL.
    """
    if selected:
        executable = player_path(selected)
        if executable:
            try:
                subprocess.Popen([str(executable), str(target)], shell=False, cwd=str(executable.parent))
                return False
            except OSError:
                pass
        if not fallback_to_system:
            raise OSError("Explicit app unavailable")
    os.startfile(str(target))
    return bool(selected)
