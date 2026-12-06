"""Resolve exact Kuwo catalog records and hand off to the installed PC client."""
import ast
import base64
import binascii
import ctypes
from html import unescape
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata

import requests

from core.steward_defaults import player_path


_HOST = "https://www.kuwo.cn"
_ID = r"[1-9][0-9]{0,11}"
_SEARCH_LIMIT = 512 * 1024
_FIELDS = ("play", "num", "musicrid0", "name0", "artist0", "album0", "artistid0", "albumid0")


def _name(value):
    return " ".join(unicodedata.normalize("NFKC", unescape(str(value or ""))).casefold().split())


def _artist_name(value):
    # Normalize spacing after dotted initials, e.g. G.E.M. 邓紫棋.
    return re.sub(r"^((?:[a-z]\.){2,})\s+", r"\1", _name(value))


def _get(session, path, deadline, **params):
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ""
        timeout = min(1.5, remaining)
        with session.get(_HOST + path, params=params, stream=True, allow_redirects=False,
                         timeout=(timeout, timeout)) as response:
            if response.status_code != 200:
                return ""
            data = bytearray()
            for block in response.iter_content(16 * 1024):
                if len(data) + len(block) > _SEARCH_LIMIT or time.monotonic() > deadline:
                    return ""
                data.extend(block)
            return data.decode("utf-8", errors="replace")
    except (requests.RequestException, OSError):
        return ""


def _rows(session, keyword, kind, deadline):
    raw = _get(session, "/search/searchMusicBykeyWord", deadline,
               all=keyword, ft=kind, pn=0, rn=25 if kind == "music" else 8, encoding="utf8", rformat="json")
    try:
        data = ast.literal_eval(raw)
        rows = data.get("abslist") if isinstance(data, dict) else None
    except (SyntaxError, ValueError, RecursionError):
        return ()
    return tuple(row for row in rows if isinstance(row, dict)) if isinstance(rows, list) else ()


def _artist_tracks(html, title):
    # Only actual song-list item markers, not text from arbitrary scripts.
    rows = re.finditer(r'<li\s+class="singBox"[^>]{0,300}\bmid="(' + _ID + r')"[^>]*>(.*?)</li>',
                       html, re.S)
    ids = set()
    for match in rows:
        song = re.search(r'<span\s+class="songName(?:\s+[^"]*)?"[^>]*>([^<]{1,300})</span>', match[2])
        if song and _name(song[1]) == _name(title):
            ids.add(match[1])
    return ids


def _decode_gb18030(value):
    try:
        return value.decode("gb18030")
    except (ImportError, LookupError):
        # The existing frozen Windows distribution omits _codecs_cn. Use
        # Windows' GB18030 code page directly instead of changing the runtime.
        if os.name != "nt":
            raise
        if not value:
            return ""
        convert = ctypes.windll.kernel32.MultiByteToWideChar
        length = convert(54936, 8, value, len(value), None, 0)
        if not length:
            raise ValueError("Invalid GB18030")
        output = ctypes.create_unicode_buffer(length)
        if convert(54936, 8, value, len(value), output, length) != length:
            raise ValueError("Invalid GB18030")
        return output.value


def _single_track_link(link, rid, title, artist, artist_id):
    # Parse the official page's one-track launch data as literals. A bare "+"
    # is part of base64, not a query space. Never execute a page or pass its
    # arbitrary arguments, and never load a direct audio/streaming URL.
    if not link.startswith("kuwo://play/?") or len(link) > 2048:
        return None
    fields = {}
    for pair in link.removeprefix("kuwo://play/?").split("&"):
        key, sep, value = pair.partition("=")
        if (not sep or key not in (*_FIELDS, "playsource") or key in fields
                or not re.fullmatch(r"[A-Za-z0-9+/]{0,640}={0,2}", value)):
            return None
        fields[key] = value
    try:
        data = {key: _decode_gb18030(base64.b64decode(fields[key], validate=True)) for key in _FIELDS}
    except (KeyError, binascii.Error, ValueError, LookupError, ImportError):
        return None
    if (data["play"] != "1" or data["num"] != "1" or data["musicrid0"] != "MUSIC_" + rid
            or any(not re.fullmatch(r"[0-9]{0,12}", data[key]) for key in ("artistid0", "albumid0"))
            or _name(data["name0"]) != _name(title) or not _name(data["artist0"])
            or (artist and _artist_name(data["artist0"]) != _artist_name(artist))
            or (artist_id and data["artistid0"] != artist_id)):
        return None
    return "kuwo://play/?" + "&".join(f"{key}={fields[key]}" for key in (*_FIELDS, "playsource") if key in fields)


def resolve_track(session, title, artist, cancelled):
    deadline = time.monotonic() + 5.5
    if not _name(title) or cancelled():
        return None
    keyword = " ".join(part for part in (artist, title) if part)
    ids = {m[1] for row in _rows(session, keyword, "music", deadline)
           if _name(row.get("SONGNAME")) == _name(title)
           and (not artist or _artist_name(row.get("ARTIST")) == _artist_name(artist))
           and (m := re.fullmatch("MUSIC_(" + _ID + ")", str(row.get("MUSICRID", ""))))}
    artist_id = ""
    canonical_artist = artist
    # The general search can omit the original recording while returning DJ
    # edits and covers. Look it up in the exact singer's official song list.
    if not ids and artist and not cancelled():
        artists = {(str(row["ARTISTID"]), official) for row in _rows(session, artist, "artist", deadline)
                   if (official := _artist_name(row.get("ARTIST")))
                   and re.fullmatch(_ID, str(row.get("ARTISTID", "")))
                   and _artist_name(artist) in {official, _artist_name(row.get("AARTIST")),
                                               re.sub(r"^(?:[a-z]\.){2,}(?=[\u3400-\u9fff])", "", official)}}
        if len(artists) != 1:
            return None
        artist_id, canonical_artist = next(iter(artists))
        if cancelled():
            return None
        catalog = _get(session, "/newh5/artist/artistDetail", deadline, id=artist_id)
        ids = _artist_tracks(catalog, title)
    if len(ids) != 1 or cancelled():
        return None
    rid = next(iter(ids))
    page = _get(session, "/play_detail/" + rid, deadline)
    links = {match for link in re.findall(r'<iframe\s+src="(kuwo://play/\?[^"<>]{1,2035})"', page)
             if (match := _single_track_link(unescape(link), rid, title, canonical_artist, artist_id))}
    return next(iter(links)) if len(links) == 1 else None


def submit_track(executable, title, artist, cancelled):
    """Return submission state, not an unsupported claim that audio is playing."""
    selected = player_path(executable)
    if selected is None or selected.name.casefold() != "kwmusic.exe":
        return "unavailable"
    with requests.Session() as session:
        uri = resolve_track(session, title, artist, cancelled)
    if cancelled():
        return "cancelled"
    if uri is None:
        return "not_found"
    return "submitted" if _send(selected, uri) else "unavailable"


def _send(executable, uri):
    try:
        proc = subprocess.Popen([str(executable), uri], shell=False, cwd=str(executable.parent),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return proc.poll() in (None, 0)
    except OSError:
        return False


def _running_installation(executable):
    """Require an existing process from this exact configured installation."""
    if sys.platform != "win32":
        return False
    try:
        import win32process
        from core.steward_windows import _identity
    except ImportError:
        return False
    try:
        root = executable.resolve(strict=True)
        # The older vendor launcher transfers playback to a bin child.
        child = root.parent / "bin" / root.name
        allowed = {root}
        if child.is_file() and not child.is_symlink() and child.resolve() == child:
            allowed.add(child)
        for pid in win32process.EnumProcesses():
            if pid and (identity := _identity(pid)) and Path(identity[0]) in allowed:
                return True
    except (OSError, ValueError):
        pass
    return False


def control_track(executable, action, cancelled):
    # Kuwo's reviewed native playback control pauses without advancing or
    # changing queues. Stop means cease sound, not force-close the process.
    commands = {"pause": ("pause",), "stop": ("pause",), "play": ("continue",),
                "next": ("next",), "previous": ("previous",), "queue": ("all_order", "continue"),
                "queue_loop": ("all_circle", "continue"), "shuffle": ("all_random", "continue")}
    steps = commands.get(action)
    if not steps or cancelled():
        return False
    selected = player_path(executable)
    if selected is None or selected.name.casefold() != "kwmusic.exe" or not _running_installation(selected):
        return False
    return all(not cancelled() and _send(selected, "kuwo://openapi/playcontrol?cmd=" + cmd) for cmd in steps)
