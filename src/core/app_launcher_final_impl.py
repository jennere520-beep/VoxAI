"""Final application-launcher facade with running-window reuse."""
from __future__ import annotations

import os
from pathlib import Path

from core.app_launcher_public_impl import *  # noqa: F401,F403
from core.app_launcher_public_impl import AppCatalog
from core.app_launcher_impl import AppLauncher as _AppLauncher
from core.app_launcher_impl import LaunchDecision, normalize_app_name


class AppLauncher(_AppLauncher):
    """Focus an existing application first, otherwise launch a verified target."""

    def __init__(self, catalog, start_file=None, popen=None):
        self._allow_missing_test_target = start_file is not None
        super().__init__(catalog, start_file=start_file, popen=popen)

    @staticmethod
    def _focus_existing(entry) -> bool:
        try:
            import psutil
            import win32con
            import win32gui
            import win32process
        except ImportError:
            return False
        target_stem = Path(entry.target).stem.casefold()
        entry_name = normalize_app_name(entry.name)
        found = []

        def inspect_window(hwnd, _extra):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = str(win32gui.GetWindowText(hwnd) or "").strip()
                if not title:
                    return
                _thread_id, process_id = win32process.GetWindowThreadProcessId(hwnd)
                process_stem = Path(psutil.Process(process_id).exe()).stem.casefold()
                title_name = normalize_app_name(title)
                process_match = bool(target_stem and process_stem == target_stem)
                title_match = bool(
                    len(entry_name) >= 2 and
                    (entry_name in title_name or title_name in entry_name))
                if process_match or title_match:
                    found.append(hwnd)
            except (OSError, ValueError, psutil.Error):
                return

        try:
            win32gui.EnumWindows(inspect_window, None)
            if not found:
                return False
            hwnd = found[0]
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except Exception:
            return False

    def _launch(self, match):
        entry = match.entry
        if not self._target_allowed(entry):
            return LaunchDecision(
                "blocked", f"出于安全原因，不能启动“{entry.name}”。", match=match)
        if self._focus_existing(entry):
            return LaunchDecision("open", f"已切换到正在运行的“{entry.name}”。", match=match)
        expanded = Path(os.path.expandvars(entry.target))
        if not self._allow_missing_test_target and not expanded.is_file():
            return LaunchDecision(
                "failed", f"“{entry.name}”的启动文件已失效，请刷新本机软件列表。", match=match)
        return super()._launch(match)
