"""Restricted desktop media adapters shared by explicit and default playback.

Never send a title to an arbitrary executable as if every player supported a
search command. Only reviewed client interfaces are used, without a shell.
"""
from dataclasses import dataclass
import base64
import json
from pathlib import Path
import re
import subprocess
import threading
import time
import unicodedata
from urllib.parse import quote

import requests

from core.steward_defaults import player_path
from core.steward_intents import reviewed_playback, youku_target


_CLIENTS = {
    "优酷": ("iku", "youku.exe", "https://so.youku.com/search_video/q_{query}"),
    "爱奇艺": ("iqiyi", "qyclient.exe", "https://so.iqiyi.com/so/q_{query}"),
}

_IQIYI_CATALOGS = ("https://www.iqiyi.com/playlist3951168153716502.html",
                   "https://www.iqiyi.com/playlist2653263812119402.html",
                   "https://www.iqiyi.com/playlist7357966508871502.html")
_CATALOG_LIMIT = 1024 * 1024
_CATALOG_CACHE = {}
_CATALOG_LOCK = threading.Lock()


@dataclass(frozen=True)
class IqiyiFilm:
    title: str
    tv_id: int
    page: str


def _film_key(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).strip("《》 \t").casefold().split())


def _iqiyi_tv_id(url):
    slug = re.fullmatch(r"(?:https?:)?//www\.iqiyi\.com/v_([a-z0-9]{6,16})\.html", str(url))
    if not slug:
        return 0
    # Public iQIYI player converts its own canonical v_... URLs to title IDs.
    value = int(slug[1], 36) ^ 0x75706971676c
    return (value + 900_000) * 100 if value < 900_000 else value


def iqiyi_catalog(html):
    """Read only public, exact full-length movie records, never scripts or trailers."""
    films = []
    decoder = json.JSONDecoder()
    for mark in re.finditer(r'\{\s*"sourceId"\s*:', html[:_CATALOG_LIMIT]):
        try:
            row = decoder.raw_decode(html, mark.start())[0]
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        title, page, tv_id = row.get("shortTitle"), row.get("playUrl"), row.get("tvId")
        length = row.get("durationSec")
        if (not isinstance(title, str) or not isinstance(page, str) or row.get("effective") is not True
                or row.get("channelId") != 1 or row.get("contentType") != 1
                or not isinstance(length, int) or length < 40 * 60
                or re.search(r"预告|片花|片段|解说|剪辑", title)
                or _film_key(title) != _film_key(row.get("albumName"))
                or not isinstance(tv_id, int) or not 1 <= tv_id < 10**17 or _iqiyi_tv_id(page) != tv_id):
            continue
        films.append(IqiyiFilm(title, tv_id, "https://" + page.split("//", 1)[1]))
    return tuple(films)


def _public_catalog(url):
    with requests.Session() as session:
        with session.get(url, timeout=(1.5, 1.6), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return ()
            buffer = bytearray()
            deadline = time.monotonic() + 1.8
            for block in response.iter_content(32_768):
                if len(buffer) + len(block) > _CATALOG_LIMIT or time.monotonic() > deadline:
                    return ()
                buffer.extend(block)
    return iqiyi_catalog(buffer.decode("utf-8", errors="replace"))


def resolve_iqiyi_film(title, cancelled=lambda: False):
    # The search page may return a client-rendered shell. Check public official
    # catalog data as a fallback; provider availability remains authoritative.
    key = _film_key(title)
    if not key:
        return None
    for url in ("https://www.iqiyi.com/so/q_" + quote(title, safe=""), *_IQIYI_CATALOGS):
        if cancelled():
            return None
        cached = url in _IQIYI_CATALOGS
        with _CATALOG_LOCK:
            expires, films = _CATALOG_CACHE.get(url, (0, ())) if cached else (0, ())
        if expires <= time.monotonic():
            try:
                films = _public_catalog(url)
            except (requests.RequestException, ValueError, OSError):
                films = ()
            if cached:
                with _CATALOG_LOCK:
                    _CATALOG_CACHE[url] = time.monotonic() + (600 if films else 20), films
        matches = {film for film in films if _film_key(film.title) == key}
        if matches:
            return next(iter(matches)) if len(matches) == 1 else None
    return None


@dataclass(frozen=True)
class ClientRequest:
    provider: str
    title: str
    play: bool = True
    executable: str = ""

    @property
    def web(self):
        if self.play:
            direct = reviewed_playback(self.provider, self.title)
            if direct:
                return direct
        return _CLIENTS[self.provider][2].replace("{query}", quote(self.title, safe=""))


def provider_for_player(value):
    """Classify an explicitly selected executable; availability is rechecked later."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        return ""
    name = Path(value).name.casefold()
    return next((label for label, (_scheme, exe, _url) in _CLIENTS.items() if name == exe), "")


def provider_for_site(site):
    from urllib.parse import urlsplit

    if site.kind != "movie":
        return ""
    host = urlsplit(site.template).hostname
    return {"so.youku.com": "优酷", "www.youku.com": "优酷",
            "so.iqiyi.com": "爱奇艺", "www.iqiyi.com": "爱奇艺"}.get(host, "")


def installed_client(provider):
    """Read an exact vendor protocol registration, including the iQIYI launcher."""
    if provider not in _CLIENTS:
        return None
    try:
        import winreg

        scheme, basename, _template = _CLIENTS[provider]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme) as registered:
            winreg.QueryValueEx(registered, "URL Protocol")
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, scheme + r"\shell\open\command") as opened:
            command, _kind = winreg.QueryValueEx(opened, None)
        # Do not execute arbitrary arguments from the registry. The only accepted
        # optional flag is the vendor's installed iQIYI protocol dispatcher.
        optional = r'(?:-ppstream\s+)?' if provider == "爱奇艺" else ""
        match = re.fullmatch(r'\s*(?:"([^"]+)"|([^\s"]+))\s+' + optional + r'(?:"%1"|%1)\s*',
                             command, flags=re.I)
        if match:
            exe = match.group(1) or match.group(2)
            if Path(exe).name.casefold() == basename:
                return player_path(exe)
    except (ImportError, OSError, TypeError):
        pass
    return None


def client_command(request, executable, *, film=None):
    """Construct only supported search/play commands, never model supplied flags."""
    if (not isinstance(request, ClientRequest) or request.provider not in _CLIENTS
            or not isinstance(request.title, str) or not 1 <= len(request.title) <= 160
            or request.title.startswith(("-", "/")) or "://" in request.title
            or any(ord(c) < 32 or c in '/\\<>|' for c in request.title)
            or provider_for_player(str(executable)) != request.provider):
        raise ValueError("Invalid media client request")
    if request.provider == "优酷":
        target = youku_target(request.web)
        if target is None:
            raise ValueError("Invalid Youku target")
        return [str(executable), target.uri], target.direct
    if (request.play and isinstance(film, IqiyiFilm) and _film_key(film.title) == _film_key(request.title)
            and 1 <= film.tv_id < 10**17 and _iqiyi_tv_id(film.page) == film.tv_id):
        return [str(executable), f"qisu://tvid={film.tv_id};vc=800_1"], True
    # The installed App.dll parser calls Base64Decode2Utf8W on the argument
    # AFTER /external_search. Plain Chinese silently decodes to an empty query
    # and only raises the main window. Encode UTF-8, not UTF-16 or a URL.
    keyword = base64.b64encode(request.title.encode("utf-8")).decode("ascii")
    return [str(executable), "/external_search", keyword], False


def launch_client(request, *, film=None):
    selected = request.executable
    executable = player_path(selected) if selected else installed_client(request.provider)
    if executable is None:
        raise OSError("Media client unavailable")
    argv, direct = client_command(request, executable, film=film)
    process = subprocess.Popen(argv, shell=False, cwd=str(executable.parent),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # A bootstrapper may exit successfully after handing off to an existing
    # client. A nonzero immediate exit, however, must not be called a success.
    code = process.poll()
    if code not in (None, 0):
        raise OSError("Media client rejected the request")
    return direct
