"""Use only a validated Windows music session; never send global media keys."""
import hashlib
import json
from queue import Empty, Queue
import re
import subprocess
import sys
from threading import Thread
import time
from pathlib import Path

from core.steward_defaults import player_path
from utils.paths import get_project_root


KNOWN_MUSIC = {"kwmusic", "cloudmusic", "qqmusic", "kugou", "spotify", "foobar2000", "aimp", "music.ui"}
KNOWN_VIDEO = {"iqiyi", "qyclient", "youku", "tencentvideo", "qqlive", "potplayer", "potplayer64", "mpc-hc", "mpc-hc64"}


def bridge_executable():
    root = (Path(sys._MEIPASS) / "media_runtime" if getattr(sys, "frozen", False)
            else get_project_root() / "release/media_runtime")
    exe = root / "MediaBridge.exe"
    try:
        meta = json.loads((root / "runtime_manifest.json").read_text("utf-8"))
        if exe.is_file() and not exe.is_symlink() and hashlib.sha256(exe.read_bytes()).hexdigest() == meta["sha256"]:
            return exe
    except (OSError, ValueError, KeyError):
        pass
    return None


def _bridge(action, session_id=""):
    if (exe := bridge_executable()) is None:
        return {}
    try:
        args = [str(exe), action] + ([session_id] if session_id else [])
        result = subprocess.run(args, capture_output=True, timeout=3, shell=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(result.stdout.decode("utf-8"))
        return data if isinstance(data, dict) and data.get("ok") is True and not result.returncode else {}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {}


def _tokens(value):
    return set(re.findall(r"[a-z0-9.]+", value.casefold())) | {Path(value).stem.casefold()}


def control_music(action, preferred="", cancelled=lambda: False):
    if action not in {"shuffle", "play", "pause", "stop", "next", "previous"} or cancelled():
        return {}
    if preferred and not player_path(preferred):
        return {}
    expected = Path(preferred).stem.casefold() if preferred else ""
    sessions = _bridge("inspect").get("sessions", [])
    matches = []
    for session in sessions:
        value = session.get("id", "") if isinstance(session, dict) else ""
        if not _valid_session_id(value) or session.get("kind") == "video":
            continue
        if (expected and (expected in _tokens(value) or expected + ".exe" in _tokens(value))) or (
                not expected and _tokens(value) & KNOWN_MUSIC):
            matches.append(session)
    if len(matches) != 1 or cancelled():
        return {}
    session = matches[0]
    if action == "shuffle" and not session.get("can_shuffle"):
        return {}
    return _bridge(action, session["id"])


def _valid_session_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 1024 and not any(ord(c) < 32 for c in value)


def active_media_domains():
    domains = set()
    for item in _bridge("inspect").get("sessions", ()):
        if not isinstance(item, dict) or item.get("playing") is not True or not _valid_session_id(item.get("id")):
            continue
        tokens = _tokens(item["id"])
        kind = item.get("kind")
        domains.add("video" if kind == "video" or (kind == "unknown" and tokens & KNOWN_VIDEO)
                    else "music" if kind == "audio" or tokens & KNOWN_MUSIC else "unknown")
    return domains


def control_video(action, preferred="", cancelled=lambda: False):
    if action not in {"stop", "pause"} or cancelled():
        return {"state": "cancelled"}
    expected = Path(preferred).stem.casefold() if preferred and player_path(preferred) else ""
    selected = []
    for item in _bridge("inspect").get("sessions", ()):
        if not isinstance(item, dict) or item.get("playing") is not True or not _valid_session_id(item.get("id")):
            continue
        tokens = _tokens(item["id"])
        # Browsers and hybrid players are eligible only when Windows identifies video.
        kind = item.get("kind")
        known = kind == "unknown" and bool(tokens & KNOWN_VIDEO)
        if kind == "video" or known:
            selected.append((item["id"], known, expected in tokens or expected + ".exe" in tokens))
    if not selected:
        return {"state": "unavailable"}
    if len(selected) != 1:
        selected = [item for item in selected if item[2]]
    if len(selected) != 1:
        return {"state": "ambiguous"}
    if cancelled():
        return {"state": "cancelled"}
    session_id, known, _preferred = selected[0]
    result = _bridge("video-" + action + ("-known" if known else ""), session_id)
    if result.get("accepted") is True and result.get("settled") is True:
        return {"state": "paused" if result.get("operation") == "pause" else "stopped"}
    return {"state": "unconfirmed"}


def music_runtime():
    root = (Path(sys._MEIPASS) / "vox_music" if getattr(sys, "frozen", False)
            else get_project_root() / "release/vox_music")
    exe = root / "VoxMusic.exe"
    try:
        meta = json.loads((root / "runtime_manifest.json").read_text("utf-8"))
        if exe.is_file() and not exe.is_symlink() and hashlib.sha256(exe.read_bytes()).hexdigest() == meta["sha256"]:
            return exe
    except (OSError, ValueError, KeyError):
        pass
    return None


def player_audio(runtime, executable):
    path = player_path(executable)
    if path is None:
        return {}
    # Some launchers start a same-named, strictly verified bin child.
    child = player_path(str(path.parent / "bin" / path.name)) or path
    try:
        result = subprocess.run([str(runtime), "meter", str(path), str(child)],
                                capture_output=True, timeout=.7, check=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(result.stdout)
        return data if isinstance(data, dict) and data.get("render_endpoints", 0) > 0 else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def local_music(runtime, path, cancelled):
    try:
        process = subprocess.Popen([str(runtime), "play", str(path)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None
    messages = Queue(maxsize=1)
    Thread(target=lambda: messages.put(process.stdout.readline(32)), daemon=True).start()
    started = False
    try:
        deadline = time.monotonic() + 4.1
        while not cancelled() and time.monotonic() < deadline:
            try:
                started = messages.get(timeout=.05).strip() == b"playing" and not cancelled()
                if started:
                    return process
                break
            except Empty:
                continue
    finally:
        if not started:
            stop_local_music(process)
    return None


def local_music_command(process, command):
    if process is None or process.poll() is not None:
        return False
    try:
        process.stdin.write(command)
        process.stdin.flush()
        return True
    except OSError:
        return False


def stop_local_music(process):
    if process is not None:
        try:
            process.stdin.close()
        except OSError:
            pass
        # Usually exits within one polling interval; no subprocess persists.
        try:
            process.wait(timeout=.20)
        except subprocess.TimeoutExpired:
            try:
                process.terminate()
                process.wait(timeout=.25)
            except (OSError, subprocess.TimeoutExpired):
                pass
