"""User-confirmed normal close for one verified Windows application window."""
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import sys
import time

from core.app_launcher_impl import normalize_app_name
from core.disk_inventory import _safe_path


@dataclass(frozen=True)
class Window:
    handle: int
    pid: int
    image: str
    started: int
    caption: str
    host_pid: int = 0
    host_started: int = 0
    child: int = 0


def _identity(pid):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    api.OpenProcess.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    api.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    api.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    handle = api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(buffer))
        times = [wintypes.FILETIME() for _ in range(4)]
        if not api.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
            return None
        if not api.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
            return None
        return buffer.value, (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        api.CloseHandle(handle)


def _store_tool(path):
    store_root = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "WindowsApps"
    # Process identity is obtained from Windows, not from a launcher path. The
    # protected app store can deny directory listing to a normal user.
    package = (path.parent.parent == store_root and {
        "calculatorapp.exe": r"Microsoft\.WindowsCalculator_[\w.]+__8wekyb3d8bbwe",
        "notepad.exe": r"Microsoft\.WindowsNotepad_[\w.]+__8wekyb3d8bbwe",
        "mspaint.exe": r"Microsoft\.Paint_[\w.]+__8wekyb3d8bbwe",
    }.get(path.name.casefold()))
    return bool(package and re.fullmatch(package, path.parent.name, re.I))


def _allowed(image):
    path = Path(image)
    denied = {"explorer", "voxai", "taskmgr", "conhost", "cmd", "powershell", "pwsh",
              "windowsterminal", "mmc", "regedit", "systemsettings", "applicationframehost"}
    windir = Path(os.environ.get("WINDIR", "C:/Windows"))
    system_editor = path.stem.casefold() in {"notepad", "mspaint"} and path.parent in (
        windir, windir / "System32", windir / "SysWOW64")
    if _store_tool(path):
        return True
    return (path.stem.casefold() not in denied and (system_editor or not path.is_relative_to(windir))
            and path.suffix.casefold() == ".exe" and _safe_path(path))


def _snapshot(allowed=_allowed):
    if sys.platform != "win32":
        return ()
    try:
        import win32gui
        import win32process
        from pywintypes import error as WinError
    except ImportError:
        return ()
    found, processes = [], {}

    def identity(pid):
        if pid not in processes:
            processes[pid] = _identity(pid)
        return processes[pid]

    def collect(hwnd, _):
        try:
            if len(found) >= 160 or not win32gui.IsWindowVisible(hwnd):
                return True
            caption = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == os.getpid() or not pid:
                return True
            info = identity(pid)
            if info and allowed(info[0]) and caption:
                found.append(Window(hwnd, pid, *info, caption[:100]))
            elif (info and allowed is _allowed and _frame_host(info[0]) and
                  win32gui.GetClassName(hwnd) == "ApplicationFrameWindow"):
                children = {}

                def capture(child, _):
                    child_pid = win32process.GetWindowThreadProcessId(child)[1]
                    if child_pid and child_pid not in (pid, os.getpid()) and win32gui.IsWindowVisible(child):
                        child_info = identity(child_pid)
                        if child_info and _store_tool(Path(child_info[0])):
                            children[child_pid] = (child_info, child)
                    return True

                win32gui.EnumChildWindows(hwnd, capture, None)
                if len(children) == 1:
                    child_pid, (child_info, child) = next(iter(children.items()))
                    found.append(Window(hwnd, child_pid, *child_info, caption[:100], pid, info[1], child))
        except (OSError, WinError):
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return tuple(found)


def _frame_host(image):
    path = Path(image)
    return path == Path(os.environ.get("WINDIR", "C:/Windows")) / "System32" / "ApplicationFrameHost.exe" and _safe_path(path)


_LOW_RISK_CLIENTS = {
    "爱奇艺": frozenset({"qyclient", "iqiyi", "iqiyiclient"}),
    "优酷": frozenset({"youku"}),
    "腾讯视频": frozenset({"qqlive", "tencentvideo"}),
    "酷我音乐": frozenset({"kwmusic", "kuwomusic", "kwmusicpc"}),
    "网易云音乐": frozenset({"cloudmusic"}),
    "qq音乐": frozenset({"qqmusic"}),
    "酷狗音乐": frozenset({"kugou", "kugoumusic", "kugoumv"}),
    "potplayer": frozenset({"potplayer", "potplayer64", "potplayermini", "potplayermini64"}),
    "vlc": frozenset({"vlc"}),
    "spotify": frozenset({"spotify"}),
    "计算器": frozenset({"calculator", "calculatorapp", "calc"}),
}
_BROWSERS = frozenset({"msedge", "chrome", "firefox", "brave", "vivaldi", "opera"})


def _image_aliases(query, aliases):
    return next((images for name, images in aliases.items() if query == name or query in images), frozenset())


def remote_direct_close(name, window, utterance):
    """Only exact, known non-document clients may close without a PC prompt."""
    if not isinstance(window, Window) or window.host_pid:
        return False
    if re.search(r"[?？]|(?:吗|么|是否|能不能|可不可以|要不要|是不是|只问|先确认|需不需要)", utterance):
        return False
    path = Path(window.image)
    return path.suffix.casefold() == ".exe" and path.stem.casefold() in _image_aliases(
        normalize_app_name(name), _LOW_RISK_CLIENTS)


def close_candidates(name, launcher=None):
    query = normalize_app_name(name)
    if not query:
        return ()
    trusted = set()
    if launcher is not None:
        for result in launcher.find(name, limit=8):
            path = Path(result.entry.target)
            if path.suffix.casefold() == ".exe" and (
                    result.score >= .88 or normalize_app_name(result.matched_name) == query):
                trusted.add(path)
    low_risk = _image_aliases(query, _LOW_RISK_CLIENTS)
    names = low_risk or _image_aliases(query, {"记事本": {"notepad"}, "画图": {"mspaint", "paint"}})
    image_names = names | {query}

    def matches(item):
        image = Path(item.image)
        stem = normalize_app_name(image.stem)
        # A video page can contain the same title as an installed app. A
        # provider request is never permission to close the browser window.
        return (not (low_risk and stem in _BROWSERS) and (image in trusted or stem in image_names
                or (not low_risk and normalize_app_name(item.caption) == query)))

    candidates = tuple(item for item in _snapshot() if matches(item))
    return candidates[:5]


def _settings_image(image):
    path = Path(image)
    expected = Path(os.environ.get("WINDIR", "C:/Windows")) / "ImmersiveControlPanel" / "SystemSettings.exe"
    return path == expected and _safe_path(path)


def settings_windows():
    return _snapshot(_settings_image)[:3]


def request_close_settings(target):
    return _request_close(target, _settings_image)


def request_close(target):
    """Post only WM_CLOSE, after verifying the exact live instance again."""
    return _request_close(target, _allowed)


def close_verified(target, *, settings=False, timeout=2.0, unowned_only=False, cancelled=lambda: False):
    """Require disappearance of the specific HWND, not just a posted message."""
    request = request_close_settings if settings else request_close
    if cancelled() or not (_request_close(target, _settings_image if settings else _allowed,
                                          unowned_only=True, cancelled=cancelled)
                           if unowned_only else request(target)):
        return "rejected"
    import win32gui
    import win32process
    from pywintypes import error as WinError
    deadline = time.monotonic() + timeout
    while True:
        try:
            if not win32gui.IsWindow(target.handle):
                return "closed"
            if win32process.GetWindowThreadProcessId(target.handle)[1] != (target.host_pid or target.pid):
                return "closed"  # The exact HWND is gone; it has been reused.
        except (OSError, WinError):
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(.05)
    return "pending"


def _request_close(target, allowed, *, unowned_only=False, cancelled=lambda: False):
    if sys.platform != "win32" or not isinstance(target, Window):
        return False
    import win32gui
    import win32process
    from pywintypes import error as WinError
    try:
        if not win32gui.IsWindowVisible(target.handle):
            return False
        _, pid = win32process.GetWindowThreadProcessId(target.handle)
        if not pid or pid != (target.host_pid or target.pid) or pid == os.getpid():
            return False
        if _identity(target.pid) != (target.image, target.started) or not allowed(target.image):
            return False
        if target.host_pid:
            host = _identity(pid)
            if (not host or host[1] != target.host_started or not _frame_host(host[0]) or
                    not _store_tool(Path(target.image)) or win32gui.GetClassName(target.handle) != "ApplicationFrameWindow"
                    or not win32gui.IsChild(target.handle, target.child) or not win32gui.IsWindowVisible(target.child)
                    or win32process.GetWindowThreadProcessId(target.child)[1] != target.pid):
                return False
        if unowned_only and (target.host_pid or win32gui.GetWindow(target.handle, 4)
                             or not win32gui.IsWindowEnabled(target.handle)):
            return False
        if cancelled():
            return False
        win32gui.PostMessage(target.handle, 0x0010, 0, 0)
        return True
    except (OSError, WinError):
        return False


def request_window_state(operation, cancelled=lambda: False):
    action = {"minimize_current": 6, "maximize_current": 3, "restore_current": 9}.get(operation)
    if sys.platform != "win32" or action is None or cancelled():
        return False
    import win32gui
    import win32process
    from pywintypes import error as WinError
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd, 4):  # GW_OWNER
            return False
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        identity = _identity(pid) if pid and pid != os.getpid() else None
        if identity is None:
            return False
        path = Path(identity[0])
        explorer = (path == Path(os.environ.get("WINDIR", "C:/Windows")) / "explorer.exe"
                    and win32gui.GetClassName(hwnd) == "CabinetWClass" and _safe_path(path))
        if not (_allowed(path) or explorer):
            return False
        if (cancelled() or win32gui.GetForegroundWindow() != hwnd or
                win32process.GetWindowThreadProcessId(hwnd)[1] != pid or _identity(pid) != identity):
            return False
        show = ctypes.windll.user32.ShowWindowAsync
        show.argtypes = (wintypes.HWND, ctypes.c_int)
        show.restype = wintypes.BOOL
        return bool(show(hwnd, action))
    except (OSError, WinError):
        return False
