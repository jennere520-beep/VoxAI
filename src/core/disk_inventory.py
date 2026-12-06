"""Conservative, local Windows cache inventory and recycle-only cleanup."""
from __future__ import annotations

import csv
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
import uuid


MAX_ENTRIES = 10000
MAX_RECYCLE_FILES = 4000
_REPARSE_OR_OFFLINE = 0x400 | 0x1000 | 0x40000 | 0x400000
_PROTECTED = frozenset({
    ".git", ".ssh", ".gnupg", "$recycle.bin", "system volume information",
    "userdata", "user data", "models", "recordings", "_internal", "credentials", "config",
})
_FILE_DENIED = re.compile(
    r"(?:^config\.|credential|profile_settings|settings\.json|\.sqlite(?:3)?(?:-.+)?$"
    r"|\.db(?:-.+)?$|\.(?:key|pem|pfx|kdbx|zip|msix|exe|dll|pyd|gguf|onnx)$)",
    re.IGNORECASE)


@dataclass(frozen=True)
class Rule:
    name: str
    category: str
    root: Path
    reason: str
    policy: str = "inspect"
    blockers: tuple = ()


@dataclass(frozen=True)
class FileItem:
    path: Path
    identity: tuple

    @property
    def size(self):
        return self.identity[2]


@dataclass(frozen=True)
class Group:
    rule: Rule
    logical_bytes: int
    file_count: int
    items: tuple
    partial: bool
    blocked: bool

    @property
    def status(self):
        if self.rule.policy == "inspect":
            return "仅盘点"
        if self.partial:
            return "盘点不完整"
        if self.blocked:
            return "先退出相关程序"
        return "可勾选" if self.items else "无可回收项"


def _linked_or_cloud(info):
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_OR_OFFLINE)


def _safe_path(path: Path):
    """Inspect ancestors with lstat so a junction/placeholder is never followed."""
    if not path.is_absolute() or ".." in path.parts or not path.anchor:
        return False
    if os.name == "nt" and (not re.fullmatch(r"[A-Za-z]:\\", path.anchor)
                            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3):
        return False
    try:
        current = Path(path.anchor)
        for name in path.parts[1:]:
            if ":" in name:
                return False
            current = current / name
            info = current.lstat()
            if _linked_or_cloud(info) or stat.S_ISLNK(info.st_mode):
                return False
        return True
    except OSError:
        return False


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_nlink)


def running_images():
    """Fail closed: None means app state could not be verified."""
    if os.name != "nt":
        return None
    try:
        system = ctypes.create_unicode_buffer(32768)
        if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system)) < len(system):
            return None
        result = subprocess.run(
            [str(Path(system.value) / "tasklist.exe"), "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace", timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        rows = {row[0].casefold() for row in csv.reader(result.stdout.splitlines())
                if len(row) >= 2 and row[1].isdigit()}
        return rows if not result.returncode and rows else None
    except (OSError, subprocess.SubprocessError, csv.Error):
        return None


def _blocked(rule, images):
    return images is None or any(image in images for image in rule.blockers)


def _classified(rule: Rule, path: Path, root: Path, info):
    # Cache directories can contain manually-added data. Keep common business
    # file extensions, all database formats and unknown file-name patterns out.
    if (info.st_nlink != 1 or not info.st_ino or _FILE_DENIED.search(path.name)
            or getattr(info, "st_file_attributes", 0) & 0x1):
        return False
    if any(s.casefold() in _PROTECTED or s.startswith(".") for s in path.relative_to(root).parts):
        return False
    if rule.policy == "chromium":
        return bool(re.fullmatch(r"(?:index|data_[0-9]+|f_[0-9a-f]{6,}|[0-9a-f]{16}_[0-9]+|the-real-index)",
                                 path.name, re.IGNORECASE))
    if rule.policy == "firefox":
        return bool(re.fullmatch(r"[0-9a-f]{40}", path.name, re.IGNORECASE))
    if rule.policy == "pyc":
        if path.parent != root or path.suffix != ".pyc":
            return False
        try:
            origin = Path(importlib.util.source_from_cache(str(path)))
            return origin.parent == root.parent and _safe_path(origin) and origin.is_file()
        except (ValueError, OSError):
            return False
    if rule.policy == "cython-work":
        # Only actual compiler intermediates in Cython's known temporary tree.
        return (path.suffix.lower() in {".obj", ".exp", ".lib"}
                and any(s.startswith("temp.win-") for s in path.relative_to(root).parts[:-1]))
    return False


def _known_v2_project(application: Path):
    for path in (application, application.parent.parent):
        if _safe_path(path) and all(
                _safe_path(path / name) and (path / name).is_file()
                for name in ("VoxAI.spec", "build.py", "compile_modules.py", "src/utils/version.py")):
            return path
    return None


def known_rules(application: Path):
    """Enumerate narrow, documented-by-location buckets; never scan a user profile."""
    rules = []
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    for product, relative, exe in (
            ("Chrome", "Google/Chrome/User Data", "chrome.exe"),
            ("Edge", "Microsoft/Edge/User Data", "msedge.exe"),
            ("Brave", "BraveSoftware/Brave-Browser/User Data", "brave.exe")):
        base = local / relative
        if not _safe_path(base):
            continue
        try:
            with os.scandir(base) as listing:
                profiles = [base / e.name for e in listing
                            if re.fullmatch(r"Default|Profile [0-9]+", e.name)]
        except OSError:
            continue
        for profile in profiles:
            for label, relative_cache in (("网络缓存", "Cache/Cache_Data"),
                                          ("GPU 缓存", "GPUCache")):
                rules.append(Rule(f"{product} · {profile.name} · {label}", "软件缓存",
                                  profile / relative_cache, "重新打开程序时生成；网页可能重新下载",
                                  "chromium", (exe,)))
    profiles = local / "Mozilla/Firefox/Profiles"
    if _safe_path(profiles):
        try:
            with os.scandir(profiles) as listing:
                for entry in listing:
                    rules.append(Rule(f"Firefox · {entry.name}", "软件缓存",
                                      profiles / entry.name / "cache2/entries",
                                      "网页访问时重新下载生成", "firefox", ("firefox.exe",)))
        except OSError:
            pass
    roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    for name, exe in (("Code", "code.exe"), ("Cursor", "cursor.exe")):
        rules.append(Rule(name, "软件缓存", roaming / name / "Cache/Cache_Data",
                          "程序重新启动后生成，不包含工程、设置或扩展", "chromium", (exe,)))
    rules.append(Rule("Codex 临时区", "AI 临时文件", Path.home() / ".codex/tmp",
                      "可能含会话依赖或未交付内容；重建方式不明"))
    project = _known_v2_project(application)
    if project:
        rules.append(Rule("本机开发暂存区", "AI 临时文件",
                          Path(project.anchor) / "DevCache/scratch",
                          "可能含测试证据和唯一输出；未证明可重建"))
        rules.append(Rule("VoxAI · Cython 中间文件", "工程构建产物",
                          project / "build/cython_work",
                          "重新构建可生成编译中间文件；只选已识别的 .obj/.exp/.lib",
                          "cython-work", ("python.exe", "cl.exe", "link.exe", "msbuild.exe")))
        for segment in ("src", "src/core", "src/ui", "src/utils"):
            rules.append(Rule(f"VoxAI · {segment}", "工程构建产物",
                              project / segment / "__pycache__",
                              "源码仍在时，Python 会重新生成字节码",
                              "pyc", ("python.exe", "pythonw.exe")))
        for branch in ("asr-preview", "package_staging", "v2-r03-delta"):
            rules.append(Rule(f"VoxAI · {branch}", "工程构建产物", project / "build" / branch,
                              "可能含待验收文件、清单或回退副本；只展示"))
    return rules


def volume_usage():
    if os.name != "nt":
        return ()
    drive_mask = ctypes.windll.kernel32.GetLogicalDrives()
    result = []
    for index in range(26):
        if not drive_mask & (1 << index):
            continue
        root = f"{chr(65 + index)}:\\"
        if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:
            try:
                summary = shutil.disk_usage(root)
                result.append((root, summary.total, summary.free))
            except OSError:
                pass
    return tuple(result)


def inventory(rules, cancelled=lambda: False, busy=lambda: False, images=None,
              max_entries=MAX_ENTRIES):
    if images is None:
        images = running_images()
    unique = set()
    result = []
    for rule in rules:
        if cancelled():
            return ()
        if (not _safe_path(rule.root) or not rule.root.is_dir() or
                rule.root == Path(rule.root.anchor) or
                any(part.casefold() in (_PROTECTED - {"user data"}) for part in rule.root.parts)):
            continue
        waiting = [rule.root]
        items = []
        size = count = scanned = 0
        partial = False
        while waiting and not partial:
            folder = waiting.pop()
            if not _safe_path(folder):
                partial = True
                break
            try:
                with os.scandir(folder) as listing:
                    for entry in listing:
                        if cancelled():
                            return ()
                        while busy():
                            if cancelled():
                                return ()
                            time.sleep(.12)
                        scanned += 1
                        if scanned > max_entries:
                            partial = True
                            break
                        path = folder / entry.name
                        try:
                            # Windows DirEntry.stat can zero st_ino/st_nlink.
                            # lstat gets the real file identity for validation.
                            info = path.lstat()
                        except OSError:
                            partial = True
                            break
                        if _linked_or_cloud(info) or stat.S_ISLNK(info.st_mode):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if entry.name.casefold() not in _PROTECTED and not entry.name.startswith("."):
                                waiting.append(path)
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        key = (info.st_dev, info.st_ino) if info.st_ino else str(path).casefold()
                        if key in unique:
                            continue
                        unique.add(key)
                        count += 1
                        size += info.st_size
                        if len(items) < MAX_RECYCLE_FILES and _classified(rule, path, rule.root, info):
                            items.append(FileItem(path, _identity(info)))
            except OSError:
                partial = True
        result.append(Group(rule, size, count, tuple(items), partial, _blocked(rule, images)))
    return tuple(sorted(result, key=lambda group: (-group.logical_bytes, group.rule.name)))


def selection_plan(groups):
    return tuple((group.rule, item) for group in groups
                 if group.status == "可勾选" for item in group.items)


def apply_plan(plan, recycle, cancelled=lambda: False, process_query=running_images):
    """Apply only the immutable file identities the user already confirmed."""
    if len(plan) > MAX_RECYCLE_FILES:
        raise ValueError("本批文件过多，请缩小选择范围")
    done = skipped = failed = moved = 0
    images = None
    previous = None
    for index, (rule, item) in enumerate(plan):
        if cancelled():
            skipped += len(plan) - index
            break
        if rule != previous or index % 64 == 0:
            images = process_query()
            previous = rule
        try:
            if (_blocked(rule, images) or not item.path.is_relative_to(rule.root)
                    or not _safe_path(item.path)):
                skipped += 1
                continue
            info = item.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or _identity(info) != item.identity
                    or not _classified(rule, item.path, rule.root, info)):
                skipped += 1
                continue
        except OSError:
            skipped += 1
            continue
        try:
            if recycle(item.path):
                done += 1
                moved += item.size
            else:
                failed += 1
        except OSError:
            failed += 1
    return done, skipped, failed, moved


class _GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    @classmethod
    def parse(cls, text):
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


def _com_call(ptr, index, result, args, values):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[index])
    return fn(ptr, *values)


class _RecycleStats(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("total", ctypes.c_longlong),
                ("count", ctypes.c_longlong)]


def recycle_file(path):
    """Use IFileOperation with RECYCLEONDELETE. Never fall back to unlink/rmtree."""
    if os.name != "nt" or not _safe_path(path):
        return False
    ole = ctypes.windll.ole32
    shell = ctypes.windll.shell32
    stats = _RecycleStats()
    stats.cbSize = ctypes.sizeof(stats)
    if shell.SHQueryRecycleBinW(ctypes.c_wchar_p(path.anchor), ctypes.byref(stats)) != 0:
        return False
    if ole.CoInitializeEx(None, 2) < 0:  # COINIT_APARTMENTTHREADED
        return False
    op, item = ctypes.c_void_p(), ctypes.c_void_p()
    clsid = _GUID.parse("3ad05575-8857-4850-9277-11b85bdb8e09")
    operation = _GUID.parse("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8")
    shell_item = _GUID.parse("43826d1e-e718-42ee-bc55-a1e261c37bfe")
    try:
        if ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(operation), ctypes.byref(op)) < 0:
            return False
        # FOFX_RECYCLEONDELETE, FOF_WANTNUKEWARNING, FOF_SILENT; do not turn
        # on flags that suppress confirmations about permanent removal.
        if _com_call(op, 5, ctypes.c_long, (wintypes.DWORD,), (0x80000 | 0x4000 | 0x0004,)) < 0:
            return False
        if shell.SHCreateItemFromParsingName(ctypes.c_wchar_p(str(path)), None,
                                              ctypes.byref(shell_item), ctypes.byref(item)) < 0:
            return False
        if _com_call(op, 18, ctypes.c_long, (ctypes.c_void_p, ctypes.c_void_p), (item, None)) < 0:
            return False
        if _com_call(op, 21, ctypes.c_long, (), ()) < 0:
            return False
        aborted = wintypes.BOOL()
        status = _com_call(op, 22, ctypes.c_long, (ctypes.POINTER(wintypes.BOOL),), (ctypes.byref(aborted),))
        return status >= 0 and not aborted.value and not path.exists()
    finally:
        for pointer in (item, op):
            if pointer.value:
                _com_call(pointer, 2, ctypes.c_ulong, (), ())
        ole.CoUninitialize()
