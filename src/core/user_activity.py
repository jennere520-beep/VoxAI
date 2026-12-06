"""Lightweight Windows activity sampling for work/rest reminders.

The monitor deliberately records no key content, pointer coordinates or window
titles.  It only exposes the age of the last input and a bounded list of process
names that appear to be sustaining visible video playback.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Optional


_DEDICATED_VIDEO = {
    "vlc.exe", "potplayer.exe", "potplayermini.exe", "potplayermini64.exe",
    "mpv.exe", "mpc-hc.exe", "mpc-hc64.exe", "mpc-be.exe", "mpc-be64.exe",
    "wmplayer.exe", "moviesandtv.exe", "zunevideo.exe", "qqplayer.exe",
    "qqlive.exe", "youku.exe", "iqiyi.exe", "kugoumv.exe", "bilibili.exe",
}
_BROWSERS = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
    "360chrome.exe", "360se.exe", "qqbrowser.exe",
}
_VIDEO_TITLE_MARKERS = (
    "youtube", "bilibili", "哔哩哔哩", "腾讯视频", "爱奇艺", "优酷",
    "芒果tv", "netflix", "prime video", "disney+", "抖音", "直播",
    "douyin", "twitch", "vimeo", "西瓜视频", "央视频",
)


@dataclass(frozen=True)
class ActivitySnapshot:
    observed_at: float
    input_idle_seconds: float
    input_active: bool
    video_playing: bool
    video_sources: tuple[str, ...] = ()
    available: bool = True
    session_locked: bool = False

    @property
    def engaged(self) -> bool:
        return bool(
            not self.session_locked
            and (self.input_active or self.video_playing))


class WindowsActivityProbe:
    """Read last input and infer sustained video playback without hooks."""

    def __init__(self, cpu_ratio_threshold: float = 0.002,
                 required_positive_samples: int = 2):
        self.cpu_ratio_threshold = max(0.0001, float(cpu_ratio_threshold))
        self.required_positive_samples = max(1, int(required_positive_samples))
        self._previous_cpu: dict[int, tuple[float, float]] = {}
        self._positive_samples: dict[int, int] = {}

    @staticmethod
    def input_idle_seconds() -> float:
        import win32api

        # Both counters wrap together at 2**32, so unsigned subtraction is safe.
        tick = int(win32api.GetTickCount()) & 0xFFFFFFFF
        last = int(win32api.GetLastInputInfo()) & 0xFFFFFFFF
        return ((tick - last) & 0xFFFFFFFF) / 1000.0

    @staticmethod
    def session_locked() -> bool:
        """Return whether Windows is displaying a secure/non-user desktop.

        ``GetLastInputInfo`` keeps returning an idle age while the workstation
        is locked, and background media processes may still consume CPU.  Both
        signals therefore need an explicit desktop-lock guard.  A UAC secure
        desktop is treated like a lock as well: it is never a suitable moment
        for a proactive reminder.
        """
        if os.name != "nt":
            return False
        import ctypes

        user32 = ctypes.windll.user32
        open_input = user32.OpenInputDesktop
        open_input.argtypes = (
            ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong)
        open_input.restype = ctypes.c_void_p
        switch_desktop = user32.SwitchDesktop
        switch_desktop.argtypes = (ctypes.c_void_p,)
        switch_desktop.restype = ctypes.c_bool
        close_desktop = user32.CloseDesktop
        close_desktop.argtypes = (ctypes.c_void_p,)
        close_desktop.restype = ctypes.c_bool
        # DESKTOP_SWITCHDESKTOP
        desktop = open_input(0, False, 0x0100)
        if not desktop:
            return True
        try:
            return not bool(switch_desktop(desktop))
        finally:
            close_desktop(desktop)

    @staticmethod
    def _visible_candidates() -> dict[int, str]:
        import win32gui
        import win32process

        candidates: dict[int, str] = {}

        def visit(hwnd, _extra):
            try:
                if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                    return True
                title = str(win32gui.GetWindowText(hwnd) or "").strip().casefold()
                if not title:
                    return True
                _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid:
                    candidates[int(pid)] = title
            except Exception:
                pass
            return True

        win32gui.EnumWindows(visit, None)
        return candidates

    @staticmethod
    def _foreground_browser() -> tuple[int, str]:
        """Return the foreground window's process and current title."""
        try:
            import win32gui
            import win32process

            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                return 0, ""
            _thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
            return int(pid), str(win32gui.GetWindowText(hwnd) or "").strip().casefold()
        except Exception:
            return 0, ""

    @staticmethod
    def _process_sample(pid: int) -> Optional[tuple[str, float]]:
        import win32api
        import win32con
        import win32process

        access = win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ
        handle = None
        try:
            handle = win32api.OpenProcess(access, False, int(pid))
            name = Path(win32process.GetModuleFileNameEx(handle, 0)).name.casefold()
            timing = win32process.GetProcessTimes(handle)
            # pywin32 exposes KernelTime/UserTime in 100 ns units.
            cpu_seconds = (float(timing["KernelTime"]) + float(timing["UserTime"])) / 10_000_000.0
            return name, cpu_seconds
        except Exception:
            return None
        finally:
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass

    def video_playback(self, observed_at: Optional[float] = None) -> tuple[bool, tuple[str, ...]]:
        now = float(observed_at if observed_at is not None else time.monotonic())
        visible = self._visible_candidates()
        foreground_pid, foreground_title = self._foreground_browser()
        alive: set[int] = set()
        playing: set[str] = set()
        for pid, title in visible.items():
            sample = self._process_sample(pid)
            if sample is None:
                continue
            name, cpu_seconds = sample
            if name in _BROWSERS:
                # A background tab with a video-site title can burn CPU on
                # unrelated page work.  It is not evidence of viewing video.
                if pid != foreground_pid or not any(
                        marker in foreground_title for marker in _VIDEO_TITLE_MARKERS):
                    continue
                title = foreground_title
            elif name not in _DEDICATED_VIDEO:
                continue
            alive.add(pid)
            previous = self._previous_cpu.get(pid)
            self._previous_cpu[pid] = (now, cpu_seconds)
            if previous is None:
                self._positive_samples[pid] = 0
                continue
            elapsed = max(0.001, now - previous[0])
            cpu_delta = max(0.0, cpu_seconds - previous[1])
            threshold = (max(0.01, self.cpu_ratio_threshold)
                         if name in _BROWSERS else self.cpu_ratio_threshold)
            positive = (cpu_delta / elapsed) >= threshold
            count = self._positive_samples.get(pid, 0) + 1 if positive else 0
            self._positive_samples[pid] = count
            if count >= self.required_positive_samples:
                playing.add(name)
        stale = set(self._previous_cpu) - alive
        for pid in stale:
            self._previous_cpu.pop(pid, None)
            self._positive_samples.pop(pid, None)
        return bool(playing), tuple(sorted(playing))

    def sample(self, input_window_seconds: float = 90.0) -> ActivitySnapshot:
        observed = time.monotonic()
        idle = self.input_idle_seconds()
        locked = self.session_locked()
        if locked:
            return ActivitySnapshot(
                observed_at=observed,
                input_idle_seconds=idle,
                input_active=False,
                video_playing=False,
                video_sources=(),
                session_locked=True,
            )
        video, sources = self.video_playback(observed)
        return ActivitySnapshot(
            observed_at=observed,
            input_idle_seconds=idle,
            input_active=idle <= max(1.0, float(input_window_seconds)),
            video_playing=video,
            video_sources=sources,
            session_locked=False,
        )


class UserActivityMonitor:
    """A five-second daemon sampler with a lock-free public lifecycle."""

    def __init__(self, config, interval_seconds: float = 5.0,
                 probe: Optional[WindowsActivityProbe] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.config = config
        self.interval_seconds = max(2.0, float(interval_seconds))
        self.probe = probe or WindowsActivityProbe()
        self.clock = clock
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._snapshot = ActivitySnapshot(
            observed_at=self.clock(), input_idle_seconds=0.0,
            input_active=False, video_playing=False, available=False)

    def _config_value(self, key: str, default):
        try:
            return self.config.get(key, default)
        except Exception:
            return default

    def poll_once(self) -> ActivitySnapshot:
        try:
            window = max(15, min(600, int(self._config_value(
                "activity_input_window_seconds", 90))))
            snapshot = self.probe.sample(window)
            if not bool(self._config_value("video_activity_detection_enabled", True)):
                snapshot = ActivitySnapshot(
                    observed_at=snapshot.observed_at,
                    input_idle_seconds=snapshot.input_idle_seconds,
                    input_active=snapshot.input_active,
                    video_playing=False,
                    video_sources=(),
                    available=snapshot.available,
                    session_locked=snapshot.session_locked,
                )
        except Exception:
            snapshot = ActivitySnapshot(
                observed_at=self.clock(), input_idle_seconds=0.0,
                input_active=False, video_playing=False, available=False)
        with self._lock:
            self._snapshot = snapshot
        return snapshot

    def snapshot(self) -> ActivitySnapshot:
        with self._lock:
            snapshot = self._snapshot
        # The UI timer may resume before this background sampler after sleep.
        # A pre-sleep "active" sample is never proof of current activity.
        if (snapshot.available and
                self.clock() - snapshot.observed_at >
                max(10.0, self.interval_seconds * 3)):
            return replace(
                snapshot, input_active=False, video_playing=False,
                video_sources=(), available=False)
        return snapshot

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.interval_seconds)

    def start(self) -> None:
        if os.name != "nt" or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="VoxAI-ActivityMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
