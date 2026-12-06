"""Public intelligent launcher facade without an OLE/pythoncom dependency."""
from __future__ import annotations

import json
import subprocess

from core.app_launcher_intelligent import *  # noqa: F401,F403
from core.app_launcher_intelligent import AppCatalog as _AppCatalog
from core.app_launcher_intelligent import AppLauncher
from core.app_launcher_impl import (
    AppEntry, AppMatch, LaunchDecision, load_manual_bindings,
    normalize_app_name,
)
from core.app_launcher_complete_impl import _AUMID_RE


class AppCatalog(_AppCatalog):
    @staticmethod
    def discover_apps_folder() -> list:
        """Read trusted Start registrations with a fixed PowerShell command.

        Recognized speech, aliases and paths are never interpolated here.
        """
        command = [
            "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
            "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
            "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress",
        ]
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=8, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if completed.returncode != 0 or not completed.stdout.strip():
                return []
            payload = json.loads(completed.stdout.lstrip("\ufeff"))
            rows = payload if isinstance(payload, list) else [payload]
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []
        found = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("Name") or "").strip()
            target = str(row.get("AppID") or "").strip()
            if name and _AUMID_RE.fullmatch(target):
                found.append(AppEntry(name, target, "apps_folder"))
        return found
