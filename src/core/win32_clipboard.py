"""OLE-free Win32 clipboard transaction helpers for reliable WeChat paste."""
from __future__ import annotations

import ctypes
import time
from dataclasses import dataclass
from ctypes import wintypes

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
MAX_FORMAT_BYTES = 64 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 128 * 1024 * 1024
NON_HGLOBAL_FORMATS = frozenset({2, 3, 9, 14})

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32
_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
_user32.EnumClipboardFormats.restype = wintypes.UINT
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL


@dataclass(frozen=True)
class ClipboardSnapshot:
    formats: tuple[tuple[int, bytes], ...]
    had_formats: bool
    skipped_formats: tuple[int, ...] = ()

    @property
    def restorable(self) -> bool:
        return not self.had_formats or bool(self.formats)


def sequence_number() -> int:
    return int(_user32.GetClipboardSequenceNumber())


def _open_with_retry(timeout_s: float = 0.6) -> None:
    deadline = time.monotonic() + max(0.05, timeout_s)
    while True:
        if _user32.OpenClipboard(None):
            return
        if time.monotonic() >= deadline:
            raise OSError("clipboard is busy")
        time.sleep(0.015)


def _read_hglobal(handle: int) -> bytes | None:
    size = int(_kernel32.GlobalSize(handle) or 0)
    if size <= 0 or size > MAX_FORMAT_BYTES:
        return None
    pointer = _kernel32.GlobalLock(handle)
    if not pointer:
        return None
    try:
        return ctypes.string_at(pointer, size)
    finally:
        _kernel32.GlobalUnlock(handle)


def capture_snapshot() -> ClipboardSnapshot:
    """Capture all memory-backed formats without COM/OLE."""
    entries = []
    skipped = []
    total = 0
    had_formats = False
    _open_with_retry()
    try:
        fmt = 0
        while True:
            fmt = int(_user32.EnumClipboardFormats(fmt) or 0)
            if not fmt:
                break
            had_formats = True
            if fmt in NON_HGLOBAL_FORMATS:
                skipped.append(fmt)
                continue
            handle = int(_user32.GetClipboardData(fmt) or 0)
            data = _read_hglobal(handle) if handle else None
            if data is None or total + len(data) > MAX_SNAPSHOT_BYTES:
                skipped.append(fmt)
                continue
            entries.append((fmt, data))
            total += len(data)
    finally:
        _user32.CloseClipboard()
    return ClipboardSnapshot(tuple(entries), had_formats, tuple(skipped))


def _allocate(data: bytes) -> int:
    handle = int(_kernel32.GlobalAlloc(GMEM_MOVEABLE, max(1, len(data))) or 0)
    if not handle:
        raise MemoryError("GlobalAlloc failed")
    pointer = _kernel32.GlobalLock(handle)
    if not pointer:
        _kernel32.GlobalFree(handle)
        raise MemoryError("GlobalLock failed")
    try:
        if data:
            ctypes.memmove(pointer, data, len(data))
    finally:
        _kernel32.GlobalUnlock(handle)
    return handle


def replace_with_text(text: str) -> int:
    """Replace clipboard with one Unicode string and return its sequence."""
    data = (str(text) + "\0").encode("utf-16-le", errors="surrogatepass")
    handle = _allocate(data)
    transferred = False
    try:
        _open_with_retry()
        try:
            if not _user32.EmptyClipboard():
                raise OSError("EmptyClipboard failed")
            if not _user32.SetClipboardData(CF_UNICODETEXT, handle):
                raise OSError("SetClipboardData failed")
            transferred = True
        finally:
            _user32.CloseClipboard()
    finally:
        if not transferred:
            _kernel32.GlobalFree(handle)
    return sequence_number()


def restore_snapshot(snapshot: ClipboardSnapshot, expected_sequence: int) -> bool:
    """Restore only if nobody changed the temporary clipboard meanwhile."""
    if sequence_number() != int(expected_sequence):
        return False
    allocated = [(fmt, _allocate(data)) for fmt, data in snapshot.formats]
    transferred = set()
    try:
        _open_with_retry()
        try:
            if sequence_number() != int(expected_sequence):
                return False
            if not _user32.EmptyClipboard():
                raise OSError("EmptyClipboard failed during restore")
            for fmt, handle in allocated:
                if _user32.SetClipboardData(fmt, handle):
                    transferred.add(handle)
                else:
                    raise OSError(f"restore format {fmt} failed")
        finally:
            _user32.CloseClipboard()
    finally:
        for _fmt, handle in allocated:
            if handle not in transferred:
                _kernel32.GlobalFree(handle)
    return True
