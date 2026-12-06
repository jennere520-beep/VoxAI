"""Optional RemoteDesk bridge: local Win32 named pipe, never a network listener."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from collections import deque
import json
import re
import threading
import time
import unicodedata

MAX_FRAME = 16384
PREFIX = r"\\.\pipe\VoxAI.RemoteDesk.v1."
WAIT = .025
_STATUSES = {"completed", "accepted", "confirmation_required", "unavailable", "busy", "rejected", "failed"}
_ID = re.compile(r"[0-9a-f]{32}\Z")
_TIMER = r"(?:[0-9]{1,5}(?:\.[0-9]{1,2})?|[零〇一二两三四五六七八九十百]{1,7})\s*(?:秒钟?|分钟?|小时|钟头)"


def intent(text):
    """A few unambiguous local fast paths; a miss does not reject the request."""
    text = unicodedata.normalize("NFKC", text).strip().rstrip("。.!！").strip()
    timer = re.fullmatch(rf"(?:(?:请你?|帮我|给我|麻烦你?)\s*){{0,2}}(?:开始\s*|(?:设(?:置|定)?|定)(?:个|一个)?\s*)?"
                         rf"(?:(?:倒计时|计时)\s*({_TIMER})|({_TIMER})\s*(?:的\s*)?(?:倒计时|计时))(?:吧|一下)?", text)
    if timer:
        return "timer", "开始" + (timer[1] or timer[2]) + "倒计时"
    launch = re.fullmatch(r"(?:请\s*|帮我\s*)?(?:打开|启动)\s*([\w .+\-]{1,48})", text)
    if launch:
        name = launch[1].strip()
        if name.casefold() in {"记事本", "notepad", "notepad.exe"}:
            return "notepad", ""
        if name and not any(word in name for word in ("然后", "并且", "同时", "再打开")):
            return "app", name
    if music := _music_intent(text):
        return "music", music
    return None


def _music_intent(text):
    """Admit a single, explicitly musical intent and never a raw F7 command."""
    from core.steward_dialogue import MediaIntent, media_answer, music_request, non_action, playback_stop

    masked = re.sub(r'[《「“"]([^《》「」“”"]{1,100})[》」”"]', "〔标题〕", text)
    if (non_action(masked) or re.search(
            r"然后|并且|同时|接着再|(?:再|之后)(?:打开|关闭|播放|暂停|删除|启动)|"
            r"怎么|如何|请问|能不能(?:解释|告诉)|我只是|想知道|"
            r"电影|影视|视频|片子|影片|电视剧|截图|录音|翻译|上传|"
            r"文件|路径|删除|设置|安装|关机|执行|网址|[\\/;；<>|&]", masked)):
        return None
    local = re.match(r"^(?:在)?(?:本机|本地)\s*", text)
    source = text[local.end():] if local else text
    if re.fullmatch(r"(?:播放|放|听)本地(?:音乐|歌曲|歌)", source):
        return (MediaIntent("shuffle"), True, text)
    if stop := playback_stop(source):
        return (MediaIntent(stop[0]), False, text) if not local else None
    # Bare skip/pause/continue are accepted for music only. "播放《标题》"
    # without a song cue is still not enough to infer music over a movie.
    command = re.sub(r"^(?:(?:请|帮我|麻烦|给我|现在)\s*)+", "", source).strip()
    bare = media_answer(command)
    controls = {"play", "stop", "pause", "next", "previous"}
    if bare.action in controls:
        return (bare, False, text) if not local else None
    parsed = music_request(source)
    if parsed is None or parsed.action not in controls | {
            "shuffle", "title", "artist", "style", "queue", "queue_loop", "choose", "suggest"}:
        return None
    if any(re.search(r"[\\/;；<>|&]|https?[:：]|[a-zA-Z]:", field) for field in (parsed.target, parsed.artist)):
        return None
    if local and parsed.action not in {"shuffle", "title", "artist", "style"}:
        return None
    return parsed, bool(local), text


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def decode(data):
    req = json.loads(data.decode("utf-8", errors="strict"), object_pairs_hook=_object)
    if (not isinstance(req, dict) or type(req.get("protocol")) is not int
            or req["protocol"] != 1):
        raise ValueError("Unsupported protocol")
    if req.get("op") == "status" and set(req) == {"protocol", "op"}:
        return None, None
    if req.get("op") != "command" or set(req) != {"protocol", "op", "id", "text"}:
        raise ValueError("Invalid request")
    uid, text = req["id"], req["text"]
    if (not isinstance(uid, str) or not _ID.fullmatch(uid) or not isinstance(text, str)
            or not text.strip() or len(text) > 512
            or any(ch.isspace() and ch != " " or unicodedata.category(ch).startswith("C") for ch in text)):
        raise ValueError("Invalid id or text")
    return uid, text


def frame(result):
    body = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return len(body).to_bytes(4, "little") + body


def _win_api():
    k = c.WinDLL("kernel32", use_last_error=True)
    a = c.WinDLL("advapi32", use_last_error=True)
    for lib, name, restype, args in (
        (k, "GetCurrentProcess", w.HANDLE, []),
        (k, "CloseHandle", w.BOOL, [w.HANDLE]),
        (k, "LocalFree", w.HANDLE, [w.HANDLE]),
        (k, "ProcessIdToSessionId", w.BOOL, [w.DWORD, c.POINTER(w.DWORD)]),
        (k, "GetNamedPipeClientSessionId", w.BOOL, [w.HANDLE, c.POINTER(w.DWORD)]),
        (k, "CreateNamedPipeW", w.HANDLE, [w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.LPVOID]),
        (k, "ConnectNamedPipe", w.BOOL, [w.HANDLE, w.LPVOID]),
        (k, "DisconnectNamedPipe", w.BOOL, [w.HANDLE]),
        (k, "PeekNamedPipe", w.BOOL, [w.HANDLE, w.LPVOID, w.DWORD, w.LPVOID, w.LPVOID, w.LPVOID]),
        (k, "ReadFile", w.BOOL, [w.HANDLE, w.LPVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID]),
        (k, "WriteFile", w.BOOL, [w.HANDLE, w.LPCVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID]),
        (a, "OpenProcessToken", w.BOOL, [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)]),
        (a, "GetTokenInformation", w.BOOL, [w.HANDLE, c.c_int, w.LPVOID, w.DWORD, c.POINTER(w.DWORD)]),
        (a, "ConvertSidToStringSidW", w.BOOL, [w.LPVOID, c.POINTER(w.LPWSTR)]),
        (a, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
         [w.LPCWSTR, w.DWORD, c.POINTER(w.LPVOID), w.LPVOID]),
    ):
        func = getattr(lib, name)
        func.restype, func.argtypes = restype, args
    return k, a


class _Group(c.Structure):
    _fields_ = [("sid", w.LPVOID), ("attributes", w.DWORD)]


class _Groups(c.Structure):
    _fields_ = [("count", w.DWORD), ("first", _Group)]


class _Security(c.Structure):
    _fields_ = [("size", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]


def _identity(k, a):
    import os
    token, session = w.HANDLE(), w.DWORD()
    if not k.ProcessIdToSessionId(os.getpid(), c.byref(session)) or not session.value:
        raise OSError("Interactive session required")
    if not a.OpenProcessToken(k.GetCurrentProcess(), 8, c.byref(token)):  # TOKEN_QUERY
        raise c.WinError(c.get_last_error())

    def info(category):
        size = w.DWORD()
        a.GetTokenInformation(token, category, None, 0, c.byref(size))
        if not 1 <= size.value <= 1024 * 1024:
            raise OSError("Invalid token information")
        buf = c.create_string_buffer(size.value)
        if not a.GetTokenInformation(token, category, buf, len(buf), c.byref(size)):
            raise c.WinError(c.get_last_error())
        return buf

    def sid_string(ptr):
        out = w.LPWSTR()
        if not a.ConvertSidToStringSidW(ptr, c.byref(out)):
            raise c.WinError(c.get_last_error())
        try:
            return out.value
        finally:
            k.LocalFree(c.cast(out, w.HANDLE))

    try:
        user_buf = info(1)  # TokenUser
        user = sid_string(_Group.from_buffer(user_buf).sid)
        groups = info(2)  # TokenGroups
        count = _Groups.from_buffer(groups).count
        offset = _Groups.first.offset
        if count * c.sizeof(_Group) + offset > len(groups):
            raise OSError("Invalid token groups")
        entries = (_Group * count).from_buffer(groups, offset)
        logons = [sid_string(entry.sid) for entry in entries if (entry.attributes & 0xC0000000) == 0xC0000000]
        if len(logons) != 1 or not logons[0].startswith("S-1-5-5-"):
            raise OSError("Interactive Windows logon SID unavailable")
        return user, logons[0], session.value
    finally:
        k.CloseHandle(token)


def pipe_name():
    user, _, session = _identity(*_win_api())
    return f"{PREFIX}{user}.{session}"


class _Pipe:
    def __init__(self):
        self.k, a = _win_api()
        user, logon, self.session = _identity(self.k, a)
        descriptor = w.LPVOID()
        # Only the current logon SID. SYSTEM/admin may take ownership with
        # their OS privileges, but are not granted ordinary IPC access.
        if not a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                f"D:P(A;;0x0012019B;;;{logon})", 1, c.byref(descriptor), None):
            raise c.WinError(c.get_last_error())
        try:
            sec = _Security(c.sizeof(_Security), descriptor, False)
            self.handle = self.k.CreateNamedPipeW(
                f"{PREFIX}{user}.{self.session}", 3 | 0x00080000,
                0x00000008 | 0x00000001, 1, MAX_FRAME + 4, MAX_FRAME + 4, 0, c.byref(sec))
            error = c.get_last_error()
        finally:
            self.k.LocalFree(descriptor)
        if self.handle in (None, c.c_void_p(-1).value):
            raise c.WinError(error)

    def serve(self, stop, handler):
        k, h = self.k, self.handle
        try:
            while not stop.is_set():
                if not k.ConnectNamedPipe(h, None):
                    error = c.get_last_error()
                    if error == 232:
                        k.DisconnectNamedPipe(h)
                        continue
                    if error == 536:
                        stop.wait(WAIT)
                        continue
                    if error != 535:  # client connected before the server polled
                        raise c.WinError(error)
                try:
                    client_session = w.DWORD()
                    if not k.GetNamedPipeClientSessionId(h, c.byref(client_session)) or client_session.value != self.session:
                        continue
                    self._exchange(stop, handler)
                finally:
                    k.DisconnectNamedPipe(h)
        finally:
            k.CloseHandle(h)

    def _exchange(self, stop, handler):
        k, h = self.k, self.handle
        deadline = time.monotonic() + 1.4
        buf = bytearray()
        expected = 4
        n = w.DWORD()
        while not stop.is_set() and time.monotonic() < deadline:
            chunk = c.create_string_buffer(expected - len(buf))
            if k.ReadFile(h, chunk, len(chunk), c.byref(n), None) and n.value:
                buf.extend(chunk.raw[:n.value])
                if len(buf) < expected:
                    continue
                if expected == 4:
                    size = int.from_bytes(buf, "little")
                    if not 1 <= size <= MAX_FRAME:
                        return
                    expected = size + 4
                    continue
                break
            if c.get_last_error() != 232:  # ERROR_NO_DATA in nonblocking mode
                return
            stop.wait(WAIT)
        if expected == 4 or len(buf) != expected or stop.is_set():
            return
        data = frame(handler(bytes(buf[4:])))
        if stop.is_set() or not k.WriteFile(h, data, len(data), c.byref(n), None) or n.value != len(data):
            return
        # DisconnectNamedPipe discards unread data. Allow a bounded interval
        # for the client to read the entire frame and close its own handle.
        until = time.monotonic() + 1.5
        while not stop.is_set() and time.monotonic() < until and k.PeekNamedPipe(h, None, 0, None, None, None):
            stop.wait(WAIT)


class Receiver:
    """One manual opt-in per app run. The only execution is a GUI dispatch."""
    def __init__(self, dispatch):
        self.dispatch = dispatch
        self._lock = threading.Lock()
        self._stop = None
        self._thread = None
        self._state = "off"
        self._records = {}
        self._recent = deque()

    @property
    def state(self):
        with self._lock:
            return self._state

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            stop = threading.Event()
            self._stop, self._state = stop, "starting"
            self._thread = threading.Thread(target=self._run, args=(stop,), name="VoxAI-RemoteDesk-IPC", daemon=True)
            self._thread.start()
            return True

    def stop(self):
        with self._lock:
            if self._stop is not None:
                self._stop.set()
            self._state = "off"

    def _run(self, stop):
        try:
            pipe = _Pipe()
            with self._lock:
                if not stop.is_set():
                    self._state = "ready"
            pipe.serve(stop, lambda raw: self._receive(raw, stop))
        except (OSError, ValueError):
            with self._lock:
                if not stop.is_set():
                    self._state = "error"
                stop.set()

    def _receive(self, raw, stop):
        try:
            uid, text = decode(raw)
        except (ValueError, RecursionError):
            return {"protocol": 1, "status": "rejected", "message": "请求格式无效。"}
        if uid is None:
            return {"protocol": 1, "status": "ready" if not stop.is_set() else "unavailable"}
        epoch = time.monotonic()
        from hashlib import sha256
        stamp = sha256(text.encode("utf-8")).digest()
        ack = threading.Event()

        def current():
            return not stop.is_set() and time.monotonic() - epoch < 30

        def result(status, message):
            return {"id": uid, "status": status, "message": message}

        with self._lock:
            if uid in self._records:
                previous, response, previous_current, working = self._records[uid]
                if previous != stamp:
                    return result("rejected", "请求编号已使用。")
                if not previous_current() and (working or response["status"] == "confirmation_required"):
                    return result("unavailable", "旧请求已失效，没有再执行。")
                return response
            while self._recent and epoch - self._recent[0] >= 10:
                self._recent.popleft()
            if (len(self._recent) >= 8 or len(self._records) >= 4096
                    or any(entry[3] and entry[2]() for entry in self._records.values())):
                return result("busy", "电脑端请求较多，请稍后重试。")
            if not current():
                return result("unavailable", "电脑端接口已关闭。")
            self._recent.append(epoch)
            self._records[uid] = (stamp, result("accepted", "已接收，等待电脑端处理。"), current, True)

        def complete(status, message):
            if status not in _STATUSES:
                raise ValueError("Invalid status")
            with self._lock:
                previous = self._records[uid][1]["status"]
                if self._records[uid][3] or previous == "confirmation_required":
                    self._records[uid] = (stamp, result(status, message), current, False)
            ack.set()

        try:
            self.dispatch(text, current, complete)
        except Exception:
            complete("failed", "电脑端暂时无法处理。")
        ack.wait(1.2)
        with self._lock:
            return self._records[uid][1]
