"""Version-scoped integration with Kuwo's public desktop search UI.

The installed client alone performs the network search and applies its normal
account/licensing policy. OCR works on bounded in-memory client crops only.
"""
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
import time
import unicodedata

from core.steward_defaults import player_path


SUPPORTED_BUILD = (8, 7, 7, 1)
_operation = Lock()


def key(value):
    return re.sub(r"[\s\u200b\u200e\ufeff]+", "", unicodedata.normalize("NFKC", str(value or "")).casefold())


def target(value, *, optional=False):
    return isinstance(value, str) and ((optional and not value) or (1 <= len(value) <= 80
           and bool(key(value)) and not any(ord(c) < 32 or c in "\\/<>|" for c in value)))


@dataclass(frozen=True)
class Word:
    text: str
    x: int
    y: int
    w: int
    h: int

    @property
    def cy(self):
        return self.y + self.h / 2


def _rows(words):
    rows = []
    for word in sorted(words, key=lambda w: w.cy):
        if rows and abs(rows[-1][0].cy - word.cy) <= max(4, min(rows[-1][0].h, word.h) * .55):
            rows[-1].append(word)
        else:
            rows.append([word])
    return [sorted(row, key=lambda w: w.x) for row in rows]


def _groups(row):
    groups = []
    for word in row:
        if groups and word.x <= groups[-1][-1].x + groups[-1][-1].w + max(4, word.h * .45):
            groups[-1].append(word)
        else:
            groups.append([word])
    return [(key(''.join(w.text for w in group)), group[0]) for group in groups]


def _table(words):
    rows = _rows(words)
    labels = [entry for row in rows for entry in _groups(row)]
    headings = []
    for label, name in labels:
        if label not in {"歌名", "歌曲名", "歌曲名称", "歌曲"}:
            continue
        tolerance = max(9, name.h * .8)
        for singer in (w for k, w in labels if k == "歌手" and abs(w.cy - name.cy) <= tolerance and w.x > name.x + 40):
            albums = [w for k, w in labels if k == "专辑" and abs(w.cy - name.cy) <= tolerance and w.x > singer.x + 25]
            if len(albums) == 1:
                headings.append((name, singer, albums[0].x))
            elif not albums and singer.x > name.x + 100:
                # Some themes render the album heading too faintly. The two
                # aligned name/artist headings still identify the song table.
                headings.append((name, singer, round(singer.x + .30 * (singer.x - name.x))))
    return (rows, *headings[0]) if len(headings) == 1 else None


def choose_row(words, title, artist):
    """Require a visible song table and a unique exact title/artist row."""
    if not (table := _table(words)):
        return "loading", None
    rows, name, singer, album_x = table
    found = []
    for row in rows:
        if row[0].cy <= name.cy + name.h:
            continue
        # Require placement under the real table headings; never select
        # advertisement banners, album names or the suggested-keyword bar.
        left = [w for w in row if name.x - name.h <= w.x < singer.x - name.h]
        right = [w for w in row if singer.x - singer.h <= w.x < album_x - singer.h]
        groups = [(label, word) for label, word in _groups(left) if label not in {"vip", "sq", "hq", "mv"}]
        if len(groups) > 1 and groups[0][0].isdigit() and groups[0][1].x < name.x:
            groups = groups[1:]
        if len(groups) == 1 and right:
            label, word = groups[0]
            singer_labels = ''.join(g for g, _ in _groups(right))
            asked = key(title)
            header_badge = label.startswith(asked) and label[len(asked):] in {"mv", "vip", "sq", "hq"}
            if (label == asked or header_badge) and (not artist or singer_labels == key(artist)):
                found.append((word.x + word.w // 2, int(word.cy)))
    if len(found) > 1:
        return "ambiguous", None
    return ("ready", found[0]) if found else ("not_found", None)


def _row_points(words):
    if not (table := _table(words)):
        return ()
    rows, name, singer, _ = table
    found = []
    for row in rows:
        if row[0].cy <= name.cy + 1.35 * name.h or not any(abs(w.x - singer.x) <= singer.h for w in row):
            continue
        y = int(next(w.cy for w in row if abs(w.x - singer.x) <= singer.h))
        if not found or y - found[-1][1] > 1.45 * name.h:
            found.append((name.x + max(8, name.h // 2), y))
    return tuple(found[:4])


def search_box(image):
    """Detect the narrow light input field by border/shape, not screen coords."""
    gray = image.convert("L")
    width, height = gray.size
    if width < 550 or height < 350:
        return None
    px = gray.load()
    x0, x1 = int(width * .12), int(width * .79)
    y1 = min(int(height * .27), 310)
    out = []
    for y in range(5, y1, 3):
        row = gray.crop((x0, y, x1, y + 1)).tobytes()
        for match in re.finditer(rb"[\xf0-\xff]{135,850}", row):
            left, right = match.start() + x0, match.end() + x0
            span = right - left
            if left <= x0 + 3 or right >= x1 - 3:
                continue
            xleft, xright = left + 5, right - 5
            top, bottom = y, y + 1
            while top > 1 and y - top < 100 and px[xleft, top - 1] >= 235 and px[xright, top - 1] >= 235:
                top -= 1
            while bottom < min(y + 100, y1) and px[xleft, bottom] >= 235 and px[xright, bottom] >= 235:
                bottom += 1
            depth = bottom - top
            if not (16 <= depth <= 90 and 7.1 <= span / depth <= 10.2):
                continue
            if any(px[x, top - 1] >= 232 or px[x, bottom] >= 232 for x in (left + span // 3, left + span // 2)):
                continue
            candidate = (left, top, right, bottom)
            if not any(max(abs(a - b) for a, b in zip(candidate, saved)) < 9 for saved in out):
                out.append(candidate)
    return out[0] if len(out) == 1 else None


def _result_area(image, box):
    gray = image.convert("L")
    r = gray.width
    bottom = min(int(gray.height * .90), gray.height - 1)
    for y in range(box[3] + 5, min(box[3] + 95, bottom - 30), 3):
        data = gray.crop((0, y, r, y + 1)).tobytes()
        for run in re.finditer(rb"[\xf5-\xff]+", data):
            if run.start() < box[0] < run.end() and run.end() - run.start() > .40 * r:
                return (run.start(), y, run.end(), bottom)
    return int(r * .085), box[3] + 5, r, bottom


def track_label(caption, title, artist):
    caption = str(caption or "").strip()
    if caption.startswith("酷我音乐 "):
        name = caption.removeprefix("酷我音乐 ").rstrip(" -")
    elif re.search(r"\s*-\s*酷我音乐$", caption):
        name = re.sub(r"\s*-\s*酷我音乐$", "", caption)
    else:
        return False
    actual = key(name)
    if artist:
        return actual == key(title + '-' + artist)
    return actual.startswith(key(title + '-')) and len(actual) > len(key(title + '-'))


def play_clock(words):
    for row in _rows(words):
        raw = key(''.join(w.text for w in row))
        match = re.search(r"(?<!\d)(\d{1,3}):([0-5]\d)/(\d{1,3}):([0-5]\d)(?!\d)", raw)
        if match:
            a, b, c, d = map(int, match.groups())
            elapsed, total = a * 60 + b, c * 60 + d
            if 0 <= elapsed < total:
                return elapsed, total
    return None


def _clock_area(image, box):
    left, _, right, _ = _result_area(image, box)
    span = right - left
    if span <= 100:
        return None
    gray = image.convert("L").load()
    samples = [left + round(span * (n / 20)) for n in range(3, 17)]
    old_rows, dark_rows = 0, 0
    for y in range(int(image.height * .47), int(image.height * .97), 3):
        light = sum(gray[x, y] >= 232 for x in samples) >= len(samples) * .7
        if light:
            if dark_rows >= 3:
                old_rows = 0
            old_rows += 1
            dark_rows = 0
        else:
            dark_rows += 1
            if old_rows >= 12 and dark_rows >= 6:
                edge = y - (dark_rows - 1) * 3
                depth = box[3] - box[1]
                a = left + round(span * .23)
                b = left + round(span * .62)
                return a, edge + 3, b, min(image.height - 1, edge + round(depth * 1.1))
    return None


class _GuiThread(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD)] + [
        (name, wintypes.HWND) for name in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("rectangle", wintypes.RECT)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("mouse", _MouseInput)]


class _Client:
    def __init__(self, selected, cancelled):
        import pywintypes
        import win32api
        import win32con
        import win32gui
        import win32process
        from PIL import ImageGrab

        self.api, self.gui, self.con, self.process = win32api, win32gui, win32con, win32process
        self.grab = ImageGrab.grab
        self.api_error = pywintypes.error
        self.selected, self.cancelled = selected, cancelled
        self.allowed = {str(selected).casefold()}
        # The official launcher also has a same-named bin child.
        child = player_path(str(selected.parent / "bin" / selected.name))
        if child:
            self.allowed.add(str(child).casefold())
        self.hwnd = 0
        self.debug = None
        self.user = ctypes.windll.user32
        self.user.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GuiThread)]
        self.user.GetGUIThreadInfo.restype = wintypes.BOOL
        self.send = self.user.SendMessageTimeoutW
        self.send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p,
                              wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        self.send.restype = wintypes.LPARAM

    def locate(self):
        available = []

        def scan(hwnd, _):
            if self.gui.GetClassName(hwnd).casefold() != "kwmusicmaindlg":
                return
            if self.owns(hwnd):
                available.append(hwnd)

        self.gui.EnumWindows(scan, None)
        return available[0] if len(available) == 1 else 0

    def owns(self, hwnd):
        try:
            _tid, pid = self.process.GetWindowThreadProcessId(hwnd)
            handle = self.api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            try:
                exe = self.process.GetModuleFileNameEx(handle, 0)
            finally:
                handle.Close()
            return str(Path(exe)).casefold() in self.allowed
        except (OSError, ValueError, self.api_error):
            return False

    def live(self):
        if self.cancelled() or not self.hwnd or not self.owns(self.hwnd) or self.gui.IsIconic(self.hwnd):
            return False
        front = self.gui.GetForegroundWindow()
        return front == self.hwnd or self._search_popup(front)

    def _search_popup(self, hwnd):
        return bool(hwnd and self.gui.GetClassName(hwnd).casefold() == "editparentwindow"
                    and self.gui.GetAncestor(hwnd, 3) == self.hwnd and self.owns(hwnd))

    def foreground(self):
        self.hwnd = self.locate()
        launched = False
        if (not self.hwnd or not self.gui.IsWindowVisible(self.hwnd)) and not self.cancelled():
            os.startfile(str(self.selected))
            launched = True
            for _ in range(20):
                if self.cancelled():
                    return False
                time.sleep(.15)
                self.hwnd = self.locate()
                if self.hwnd and self.gui.IsWindowVisible(self.hwnd):
                    break
        if not self.hwnd or self.cancelled():
            return False
        if self.gui.IsIconic(self.hwnd) or not self.gui.IsWindowVisible(self.hwnd):
            self.user.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
            self.user.ShowWindowAsync(self.hwnd, self.con.SW_RESTORE)
            for _ in range(12):
                if self.cancelled():
                    return False
                if not self.gui.IsIconic(self.hwnd) and self.gui.IsWindowVisible(self.hwnd):
                    break
                time.sleep(.05)
            if self.gui.IsIconic(self.hwnd):
                self.gui.PostMessage(self.hwnd, self.con.WM_SYSCOMMAND, self.con.SC_RESTORE, 0)
        if self.gui.GetForegroundWindow() != self.hwnd:
            try:
                self.gui.SetForegroundWindow(self.hwnd)
            except (OSError, self.api_error):
                pass  # Windows may deny activation; verify before any input.
        for attempt in range(2):
            for _ in range(10):
                if self.cancelled():
                    return False
                if self.live() and self.gui.IsWindowVisible(self.hwnd):
                    return True
                time.sleep(.05 if attempt == 0 else .10)
            if attempt == 0 and not launched and not self.cancelled():
                # A cold shell activation and an already open player both use
                # the vendor's normal launcher; don't force focus into it.
                os.startfile(str(self.selected))
        if self.debug is not None:
            front = self.gui.GetForegroundWindow()
            self.debug["foreground_state"] = {"main_visible": bool(self.gui.IsWindowVisible(self.hwnd)),
                                              "main_minimized": bool(self.gui.IsIconic(self.hwnd)),
                                              "same_foreground": bool(front == self.hwnd)}
        return False

    def picture(self):
        if not self.live() or not self.gui.IsWindowVisible(self.hwnd):
            return None
        _, _, width, height = self.gui.GetClientRect(self.hwnd)
        if not 550 <= width <= 6200 or not 350 <= height <= 4200:
            return None
        x, y = self.gui.ClientToScreen(self.hwnd, (0, 0))
        return self.grab(bbox=(x, y, x + width, y + height), all_screens=True), (x, y)

    def _hit(self, point):
        return self.live() and self.gui.GetAncestor(self.gui.WindowFromPoint(point), 3) == self.hwnd

    def _absolute(self, point, flags):
        if not self._hit(point):
            return False
        x0, y0, width, height = [self.user.GetSystemMetrics(i) for i in (76, 77, 78, 79)]
        if width > 1 and height > 1 and x0 <= point[0] < x0 + width and y0 <= point[1] < y0 + height:
            # Explicit absolute coordinates avoid system scaling a synthetic
            # down/up at the pointer's old position on a mixed-DPI desktop.
            x = round((point[0] - x0) * 65535 / (width - 1))
            y = round((point[1] - y0) * 65535 / (height - 1))
            events = (_Input * len(flags))(*(_Input(0, _MouseInput(x, y, 0, 0xC000 | flag, 0, 0)) for flag in flags))
            send = self.user.SendInput
            send.argtypes = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int]
            send.restype = wintypes.UINT
            if self._hit(point):
                sent = send(len(events), events, ctypes.sizeof(_Input))
                if sent:
                    if self.debug is not None:
                        self.debug["input"] = "absolute"
                    return sent == len(events)
        return False

    def hover(self, point):
        return self._absolute(point, (1,))

    def tooltip_anchors(self, bounds):
        if not isinstance(bounds, (tuple, list)) or len(bounds) != 4 or not all(type(v) is int for v in bounds):
            return ()
        pos = wintypes.POINT(bounds[0], bounds[1])
        convert = self.user.LogicalToPhysicalPointForPerMonitorDPI
        convert.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        convert.restype = wintypes.BOOL
        if convert(self.hwnd, ctypes.byref(pos)):
            return ((bounds[0], bounds[1]), (pos.x, pos.y))
        return ((bounds[0], bounds[1]),)

    def click(self, point):
        if not self._hit(point):
            return False
        if self._absolute(point, (1, 2, 4)):
            return True
        child = self.gui.WindowFromPoint(point)
        context = self.user.GetWindowDpiAwarenessContext
        context.argtypes = [wintypes.HWND]
        context.restype = ctypes.c_void_p
        convert = self.user.PhysicalToLogicalPointForPerMonitorDPI
        convert.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        convert.restype = wintypes.BOOL
        dpi = self.user.SetThreadDpiAwarenessContext
        location = wintypes.POINT(*point)
        if not convert(child, ctypes.byref(location)) or not (old := dpi(context(child))):
            return False
        try:
            x, y = self.gui.ScreenToClient(child, (location.x, location.y))
            _, _, width, height = self.gui.GetClientRect(child)
        finally:
            dpi(old)
        if not (0 <= x < width and 0 <= y < height and self._hit(point) and self.gui.WindowFromPoint(point) == child):
            return False
        parameter = (x & 0xffff) | ((y & 0xffff) << 16)
        if self.debug is not None:
            self.debug["input"] = "window"
            self.debug["client_point"] = [x, y, width, height]
            self.debug["hit_class"] = self.gui.GetClassName(child)
        # Use normal client-area messages addressed to the validated HWND. No
        # shared mouse cursor, global media keys, or cross-window typing.
        self.gui.PostMessage(child, self.con.WM_MOUSEMOVE, 0, parameter)
        self.gui.PostMessage(child, self.con.WM_LBUTTONDOWN, self.con.MK_LBUTTON, parameter)
        self.gui.PostMessage(child, self.con.WM_LBUTTONUP, 0, parameter)
        return True

    def submit(self, box, origin, query):
        def reject(reason):
            if self.debug is not None:
                self.debug["submit_rejected"] = reason
                front = self.gui.GetForegroundWindow()
                if front:
                    self.debug["foreground"] = {"class": self.gui.GetClassName(front), "is_player": self.owns(front),
                                                 "is_main": front == self.hwnd, "iconic": bool(self.gui.IsIconic(self.hwnd))}
            return False

        if not self.live():
            return reject("lost_foreground")
        data = _GuiThread()
        data.cbSize = ctypes.sizeof(data)
        if not self.user.GetGUIThreadInfo(0, ctypes.byref(data)) or not data.focus or data.focus == self.hwnd:
            return reject("no_child_focus")
        edit = data.focus
        if (self.gui.GetAncestor(edit, 3) != self.hwnd or not self.owns(edit) or
                self.gui.GetClassName(edit).casefold() not in {"edit", "editwnd", "richedit20w", "richedit50w"}):
            return reject("focus_class:" + self.gui.GetClassName(edit))
        x, y, r, b = self.gui.GetWindowRect(edit)
        left, top, right, bottom = box
        if not (origin[0] + left - 8 <= x < r <= origin[0] + right + 8
                and origin[1] + top - 8 <= y < b <= origin[1] + bottom + 8):
            if self.debug is not None:
                self.debug["bounds"] = [list(self.gui.GetWindowRect(edit)), list(box), list(origin)]
            return reject("wrong_bounds")
        if not self.live():
            return reject("lost_before_text")
        written, read = ctypes.c_size_t(), ctypes.c_size_t()
        text, buffer = ctypes.create_unicode_buffer(query), ctypes.create_unicode_buffer(168)
        flags = self.con.SMTO_ABORTIFHUNG
        if not self.send(edit, self.con.WM_SETTEXT, 0, ctypes.addressof(text), flags, 300, ctypes.byref(written)):
            return reject("write_failed")
        if not self.send(edit, self.con.WM_GETTEXT, len(buffer), ctypes.addressof(buffer), flags, 300, ctypes.byref(read)):
            return reject("read_failed")
        if buffer.value != query or not self.live():
            return reject("text_not_confirmed")
        # Do not route Enter to the foreground globally; the validated edit
        # window is the sole intended recipient of this search.
        self.gui.PostMessage(edit, self.con.WM_KEYDOWN, self.con.VK_RETURN, 0x001C0001)
        self.gui.PostMessage(edit, self.con.WM_KEYUP, self.con.VK_RETURN, 0xC01C0001)
        return True


@lru_cache(maxsize=12)
def _supported(path, modified_ns, size):
    import win32api

    data = win32api.GetFileVersionInfo(path, "\\")
    parts = data["FileVersionMS"], data["FileVersionLS"]
    return (parts[0] >> 16, parts[0] & 0xffff, parts[1] >> 16, parts[1] & 0xffff) == SUPPORTED_BUILD


def _ocr(exe, image, bounds):
    from PIL import ImageChops, ImageOps

    patch = image.crop(bounds).convert("RGB")
    width, height = patch.size
    # Kuwo marks matches orange and renders headers gray. Extract the darkest
    # channel on this light layout so they remain legible at fractional DPI.
    sample = [patch.getpixel((x, y)) for x, y in ((1, 1), (width // 2, 1), (width - 2, 1),
                                                (width - 2, height // 2), (width // 2, height - 2))]
    if sum(min(rgb) >= 223 for rgb in sample) >= 3:
        red, green, blue = patch.split()
        mono = ImageChops.darker(red, ImageChops.darker(green, blue))
        patch = mono.point(lambda value: min(255, max(0, (value - 130) * 3)))
    elif height < 90 and sum(max(rgb) <= 150 for rgb in sample) >= 3:
        # Light clock digits over a dark bar, irrespective of accent color.
        mono = patch.convert("L")
        patch = mono.point(lambda value: min(255, max(0, (185 - value) * 3)))
    patch = patch.convert("RGBA")
    ratio = min(1.65 if height <= 90 else 1.0, 2250 / width, 1350 / height)
    if ratio != 1:
        patch = patch.resize((round(width * ratio), round(height * ratio)))
    margin = 18
    patch = ImageOps.expand(patch, border=margin, fill=patch.getpixel((0, 0)))
    result = subprocess.run([str(exe), "player-ocr", str(patch.width), str(patch.height)],
                            input=patch.tobytes("raw", "BGRA"), capture_output=True, timeout=1.8,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    message = json.loads(result.stdout)
    if not message.get("ok") or result.returncode:
        raise OSError(message.get("error", "OCR failed"))
    return [Word(t, bounds[0] + round((x - margin) / ratio), bounds[1] + round((y - margin) / ratio),
                 round(w / ratio), round(h / ratio))
            for t, x, y, w, h in message["words"]]


def _tooltip(exe, hwnd):
    try:
        result = subprocess.run([str(exe), "player-tooltip", str(hwnd)], capture_output=True, timeout=1.5,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(result.stdout)
        if result.returncode == 0 and data.get("ok") and data.get("title") and data.get("artist"):
            return data["title"], data["artist"], data.get("bounds")
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _hover_row_match(client, tooltip, words, origin, title, artist, box=None):
    points = list(_row_points(words))
    header = _table(words)
    gap = round((header[2].x - header[1].x) * .47) if header else 0
    if box:
        x, _, right, bottom = box
        width = right - x
        # This supported legacy skin has an anchored search/list header.
        # These are hover locations only. A click still requires the actual
        # tooltip's exact title and artist from the client's UI provider.
        anchor_name = header[1].x + max(8, header[1].h // 2) if header else x + round(width * .245)
        anchors = [(anchor_name, bottom + round(width * (.862 + i * .15))) for i in range(3)]
        first = anchors[0]
        if not any(abs(p[1] - first[1]) < 12 for p in points):
            points.insert(0, first)
        for anchor in anchors[1:]:
            if not any(abs(p[1] - anchor[1]) < 12 for p in points):
                points.append(anchor)
        if not gap:
            gap = round(width * .58)
        points = sorted(points, key=lambda p: p[1])[:4]
        if points:
            points.append(points[0])  # initial tooltips can take longer on first entry
    for x, y in points:
        point = origin[0] + x + gap, origin[1] + y
        if box and client.hover((point[0], origin[1] + box[3] + 28)):
            time.sleep(.14)  # dismiss the preceding row's tooltip first
        if not client.hover(point):
            continue
        time.sleep(1.15)
        for _ in range(3 if box else 2):
            if not client.live():
                return None
            detail = tooltip(client.hwnd)
            if client.debug is not None:
                client.debug.setdefault("tooltip_checks", []).append(bool(detail))
            if detail:
                actual_title, actual_artist, bounds = detail
                valid = any(abs(anchor[0] - point[0]) <= 140 and -5 <= anchor[1] - point[1] <= 65
                            for anchor in client.tooltip_anchors(bounds))
                if client.debug is not None:
                    client.debug.setdefault("tooltip_rows", []).append({"title": actual_title, "artist": actual_artist,
                             "bounds": bounds, "hover": point, "aligned": valid})
                if valid and (key(actual_title), key(actual_artist)) == (key(title), key(artist)):
                    return (x, y)
                if valid:
                    break
            time.sleep(.12)
    return None


def _operate(client, ocr, title, artist, tooltip=None, audio=None):
    if not client.foreground():
        return "foreground_unavailable"
    if client.debug is not None:
        client.debug["was_already_on_target"] = track_label(client.gui.GetWindowText(client.hwnd), title, artist)
    # Restoring a custom layered window can publish it before its real
    # client size and final foreground state are available.
    record, box = None, None
    for _ in range(16):
        if fresh := client.picture():
            record = fresh
            if box := search_box(fresh[0]):
                break
        time.sleep(.10)
    if not box:
        return "search_control_unavailable" if record else "foreground_unavailable"
    image, origin = record
    x, y, r, b = box
    if not client.click((origin[0] + x + (r - x) // 3, origin[1] + (y + b) // 2)):
        return "foreground_unavailable"
    time.sleep(.13)
    query = (artist + " " if artist else "") + title
    if not client.submit(box, origin, query):
        return "search_control_unavailable"
    submitted = False
    deadline = time.monotonic() + 7
    state, last = "loading", None
    tried_tooltip = False
    while time.monotonic() < deadline:
        time.sleep(.30)
        if not (record := client.picture()):
            return "foreground_unavailable"
        image, origin = record
        # The text echo proves the table below belongs to this request; don't
        # activate a result left over from a prior search during a slow reload.
        inner = (x + 3, y + 3, r - max(22, int((r - x) * .12)), b - 3)
        echoed = key(''.join(w.text for w in sorted(ocr(image, inner), key=lambda w: w.x)))
        words = ocr(image, _result_area(image, box))
        banner = next((t for row in _rows(words) if (t := key(''.join(w.text for w in row))).startswith("搜索到")), "")
        if client.debug is not None:
            client.debug["echo_matches"] = echoed == key(query) or key(query) in banner
            client.debug["table_labels"] = [label for label in ("歌名", "歌手", "专辑")
                                             if any(label == g for row in _rows(words) for g, _ in _groups(row))]
            client.debug["ocr_counts"] = [len(echoed), len(words)]
            client.debug["headings"] = [(g, w.x, w.y, w.h) for row in _rows(words)
                                        for g, w in _groups(row) if g in {"歌名", "歌手", "专辑"}][:9]
            expected_header = next(((px, py) for name, px, py, _ in client.debug["headings"] if name == "歌名"), None)
            if expected_header:
                fx, fy = expected_header
                visible = [_groups(row) for row in _rows(words) if fy + 25 < row[0].y < fy + 300]
                client.debug["test_rows"] = [[(t[:32], w.x, w.y) for t, w in line if fx - 30 < w.x < fx + 890][:10]
                                             for line in visible[:6]]
        candidate_state, point = choose_row(words, title, artist)
        if client.debug is not None:
            client.debug["result_state"] = candidate_state
        if (tooltip and artist and state == candidate_state and state in {"not_found", "loading"}
                and not tried_tooltip and (state == "not_found" or time.monotonic() + 2 < deadline)):
            tried_tooltip = True
            point = _hover_row_match(client, tooltip, words, origin, title, artist, box)
            if point:
                if not client.click((origin[0] + point[0], origin[1] + point[1])):
                    return "foreground_unavailable"
                break
        if echoed != key(query) and key(query) not in banner and not (artist and candidate_state == "ready"):
            state = candidate_state
            continue
        if not submitted and candidate_state == "ready":
            submitted = True  # require a second aligned, fresh observation
        elif submitted and candidate_state == "ready" and all(abs(a - b) <= 3 for a, b in zip(point, last)):
            if not client.click((origin[0] + point[0], origin[1] + point[1])):
                return "foreground_unavailable"
            break
        else:
            submitted = False
        state, last = candidate_state, point
    else:
        return state if state in {"not_found", "ambiguous"} else "search_unconfirmed"

    previous = None
    signal_reads = 0
    saw_requested = False
    until = time.monotonic() + 22
    while time.monotonic() < until:
        time.sleep(.40)
        if not (record := client.picture()):
            return "play_unconfirmed"
        image, _ = record
        if not track_label(client.gui.GetWindowText(client.hwnd), title, artist):
            if saw_requested:
                return "advanced_without_playing"
            continue
        saw_requested = True
        if client.debug is not None:
            client.debug["correct_caption"] = True
        if audio:
            meter = audio()
            if client.debug is not None:
                client.debug.setdefault("player_audio_samples", []).append(meter)
            if meter.get('active') == 1 and meter.get('peak', 0) > .0001:
                signal_reads += 1
                if signal_reads >= 2 and track_label(client.gui.GetWindowText(client.hwnd), title, artist):
                    return "playing"
            else:
                signal_reads = 0
        area = _clock_area(image, box) or (int(image.width * .1), int(image.height * .61),
                                           int(image.width * .71), image.height)
        stamp = play_clock(ocr(image, area))
        if client.debug is not None:
            client.debug["clock_area"] = area
            client.debug.setdefault("play_clock", []).append(stamp)
        if stamp and previous and stamp[1] == previous[1] and stamp[0] > previous[0]:
            return "playing"
        previous = stamp or previous
    return "play_unconfirmed"


def play_kuwo(selected, title, artist, executable, cancelled=lambda: False, *, diagnostics=None, audio=None):
    if sys.platform != "win32" or cancelled() or not target(title) or not target(artist, optional=True):
        return "unsupported"
    if Path(selected or "").name.casefold() != "kwmusic.exe" or not (path := player_path(selected)):
        return "unsupported"
    if executable is None or not _operation.acquire(blocking=False):
        return "unsupported" if executable is None else "busy"
    dpi_before = None
    stage = "prepare"

    def failed(exc):
        if diagnostics is not None:
            diagnostics["failure"] = {"stage": stage, "type": type(exc).__name__,
                                       "detail": str(exc).splitlines()[0][:180]}
        return "adapter_unavailable"

    try:
        import pywintypes
        actual = player_path(str(path.parent / "bin" / path.name)) or path
        file = actual.stat()
        try:
            if not _supported(str(actual), file.st_mtime_ns, file.st_size):
                return "unsupported"
        except pywintypes.error:
            return "unsupported"
        # Physical pixels are shared by capture, ClientToScreen and input.
        dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
        dpi.argtypes = [ctypes.c_void_p]
        dpi.restype = ctypes.c_void_p
        dpi_before = dpi(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if not dpi_before:
            return "unsupported"
        stage = "client"
        client = _Client(path, cancelled)
        if diagnostics is not None:
            client.debug = diagnostics
            for name in ("foreground", "picture", "click", "submit"):
                call = getattr(client, name)

                def checkpoint(*args, name=name, call=call):
                    nonlocal stage
                    stage = name
                    result = call(*args)
                    diagnostics.setdefault("checkpoints", []).append((name, bool(result)))
                    return result

                setattr(client, name, checkpoint)
        try:
            return _operate(client, lambda image, bbox: _ocr(executable, image, bbox), title, artist,
                            lambda hwnd: _tooltip(executable, hwnd), audio=audio)
        except pywintypes.error as exc:
            return failed(exc)
    except (OSError, TypeError, ValueError, AttributeError, ImportError, subprocess.SubprocessError) as exc:
        return failed(exc)
    finally:
        if dpi_before:
            dpi(dpi_before)
        _operation.release()
