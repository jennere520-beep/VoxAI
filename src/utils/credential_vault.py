"""Per-user DPAPI credential vault that survives portable application upgrades."""
from __future__ import annotations

import json
import os
import time
from copy import deepcopy
from pathlib import Path
from typing import Optional

from utils.config_manager import SENSITIVE_KEYS, _decrypt_value, _encrypt_value


TOP_LEVEL_SECRET_KEYS = frozenset(SENSITIVE_KEYS) | {
    "qweather_api_key",
    "zhipu_search_api_key",
}
PROVIDER_CONTAINERS = (
    "llm_providers",
    "stt_providers",
    "omni_providers",
    "ask_providers",
    "provider_credentials",
)
PROVIDER_SECRET_FIELDS = ("api_key", "secret_key")


def default_credential_vault_path() -> Path:
    from core.local_asr_preview import preview_root
    if preview_root() is not None:
        from utils.paths import get_project_root
        return get_project_root() / "config" / "credential_vault.json"
    local = Path(os.environ.get(
        "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return local / "VoxAI" / "credential_vault.json"


class CredentialVault:
    """Encrypted backup for API credentials, separate from the portable folder."""

    VERSION = 1

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else default_credential_vault_path()

    @staticmethod
    def _plain_snapshot(config: dict) -> dict:
        top = {
            key: str(config.get(key) or "").strip()
            for key in TOP_LEVEL_SECRET_KEYS
            if str(config.get(key) or "").strip()
        }
        providers = {}
        for container in PROVIDER_CONTAINERS:
            entries = config.get(container)
            if not isinstance(entries, dict):
                continue
            saved_entries = {}
            for provider, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                secrets = {
                    field: str(entry.get(field) or "").strip()
                    for field in PROVIDER_SECRET_FIELDS
                    if str(entry.get(field) or "").strip()
                }
                if secrets:
                    saved_entries[str(provider)] = secrets
            if saved_entries:
                providers[container] = saved_entries
        return {"top": top, "providers": providers}

    def load(self) -> dict:
        if not self.path.is_file():
            return {"top": {}, "providers": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if int(payload.get("version", 0)) != self.VERSION:
                return {"top": {}, "providers": {}}
            top = {
                str(key): _decrypt_value(str(value))
                for key, value in (payload.get("top") or {}).items()
                if key in TOP_LEVEL_SECRET_KEYS
            }
            providers = {}
            for container, entries in (payload.get("providers") or {}).items():
                if container not in PROVIDER_CONTAINERS or not isinstance(entries, dict):
                    continue
                restored_entries = {}
                for provider, entry in entries.items():
                    if not isinstance(entry, dict):
                        continue
                    secrets = {
                        field: _decrypt_value(str(value))
                        for field, value in entry.items()
                        if field in PROVIDER_SECRET_FIELDS
                    }
                    secrets = {key: value for key, value in secrets.items() if value}
                    if secrets:
                        restored_entries[str(provider)] = secrets
                if restored_entries:
                    providers[container] = restored_entries
            return {
                "top": {key: value for key, value in top.items() if value},
                "providers": providers,
            }
        except (OSError, ValueError, TypeError):
            return {"top": {}, "providers": {}}

    def restore_missing(self, config: dict) -> dict:
        """Fill only absent secrets; settings in the active folder always win."""
        restored = self.load()
        for key, value in restored["top"].items():
            if not str(config.get(key) or "").strip():
                config[key] = value
        for container, entries in restored["providers"].items():
            current = config.get(container)
            if not isinstance(current, dict):
                current = {}
                config[container] = current
            for provider, secrets in entries.items():
                entry = current.get(provider)
                if not isinstance(entry, dict):
                    entry = {}
                    current[provider] = entry
                for field, value in secrets.items():
                    if not str(entry.get(field) or "").strip():
                        entry[field] = value
        return config

    def save_from_config(self, config: dict) -> None:
        snapshot = self._plain_snapshot(deepcopy(config))
        payload = {
            "version": self.VERSION,
            "updated_at": int(time.time()),
            "top": {
                key: _encrypt_value(value)
                for key, value in snapshot["top"].items()
            },
            "providers": {
                container: {
                    provider: {
                        field: _encrypt_value(value)
                        for field, value in secrets.items()
                    }
                    for provider, secrets in entries.items()
                }
                for container, entries in snapshot["providers"].items()
            },
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)
