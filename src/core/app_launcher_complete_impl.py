"""Windows-complete trusted app catalog and launcher."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

from core.app_launcher_final_impl import *  # noqa: F401,F403
from core.app_launcher_final_impl import AppCatalog as _AppCatalog
from core.app_launcher_final_impl import AppLauncher as _AppLauncher
from core.app_launcher_impl import AppEntry, LaunchDecision


_SKIP_LABEL_PARTS = (
    "uninstall", "卸载", "repair", "修复", "readme", "help", "帮助",
    "documentation", "用户手册", "release notes", "更新日志",
)
_AUMID_RE = re.compile(r"[A-Za-z0-9_.-]+![A-Za-z0-9_.-]+$")


class AppCatalog(_AppCatalog):
    @staticmethod
    def discover_apps_folder() -> list:
        found = []
        try:
            import pythoncom
            from win32com.client import Dispatch
            pythoncom.CoInitialize()
            try:
                folder = Dispatch("Shell.Application").NameSpace("shell:AppsFolder")
                items = folder.Items() if folder is not None else None
                for index in range(int(items.Count if items is not None else 0)):
                    item = items.Item(index)
                    name, target = str(item.Name or "").strip(), str(item.Path or "").strip()
                    if name and _AUMID_RE.fullmatch(target):
                        found.append(AppEntry(name, target, "apps_folder"))
            finally:
                pythoncom.CoUninitialize()
        except Exception:
            return []
        return found

    @staticmethod
    def discover_system_apps() -> list:
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        candidates = (
            ("记事本", system_root / "System32" / "notepad.exe"),
            ("计算器", system_root / "System32" / "calc.exe"),
            ("画图", system_root / "System32" / "mspaint.exe"),
            ("文件资源管理器", system_root / "explorer.exe"),
        )
        return [AppEntry(name, str(path), "system")
                for name, path in candidates if path.is_file()]

    @staticmethod
    def _skip_entry(entry: AppEntry) -> bool:
        label = str(entry.name or "").casefold()
        return any(part in label for part in _SKIP_LABEL_PARTS)

    def refresh(self, manual_entries=None) -> int:
        super().refresh(manual_entries)
        combined = list(self._entries)
        combined.extend(self.discover_apps_folder())
        combined.extend(self.discover_system_apps())
        unique = {}
        for entry in combined:
            if self._skip_entry(entry):
                continue
            unique[(entry.source, os.path.normcase(entry.target))] = entry
        self._entries = sorted(unique.values(), key=lambda item: item.name.casefold())
        if self.db_path is not None:
            with self._connect() as connection:
                connection.execute("delete from apps")
                connection.executemany(
                    "insert into apps(name,target,source,description) values(?,?,?,?)",
                    [(item.name, item.target, item.source, item.description)
                     for item in self._entries],
                )
                connection.execute(
                    "insert or replace into meta(key,value) values('refreshed_at',?)",
                    (str(int(time.time())),),
                )
        return len(self._entries)


class AppLauncher(_AppLauncher):
    @staticmethod
    def _target_allowed(entry) -> bool:
        if entry.source == "apps_folder":
            return bool(_AUMID_RE.fullmatch(str(entry.target or "")))
        return _AppLauncher._target_allowed(entry)

    def _launch(self, match):
        entry = match.entry
        if entry.source != "apps_folder":
            return super()._launch(match)
        if not self._target_allowed(entry):
            return LaunchDecision(
                "blocked", f"出于安全原因，不能启动“{entry.name}”。", match=match)
        if self._focus_existing(entry):
            return LaunchDecision("open", f"已切换到正在运行的“{entry.name}”。", match=match)
        explorer = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"
        try:
            self._popen(
                [str(explorer), "shell:AppsFolder\\" + entry.target], shell=False)
            return LaunchDecision("open", f"已打开“{entry.name}”。", match=match)
        except OSError as exc:
            return LaunchDecision("failed", f"“{entry.name}”启动失败：{exc}", match=match)
