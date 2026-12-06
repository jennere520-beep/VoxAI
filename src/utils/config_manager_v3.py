"""r14 configuration extension with DPAPI-protected real-time tool secrets."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

from core.provider_credentials import (normalize_shared_credentials,
                                       propagate_shared_credentials)
from utils.credential_vault import CredentialVault
from utils.config_manager import (ConfigManager, SENSITIVE_KEYS,
                                  _decrypt_value, _encrypt_value)


class R14ConfigManager(ConfigManager):
    DEFAULT_CONFIG = deepcopy(ConfigManager.DEFAULT_CONFIG)
    DEFAULT_CONFIG.update({
        "ask_conversation_enabled": False,
        "ask_context_budget": 5500,
        "ask_recent_turns": 6,
        "memory_write_policy": "confirm",
        "prompt_cache_mode": "auto",
        "realtime_tools_enabled": True,
        "web_search_provider": "auto",
        "weather_provider": "auto",
        "ask_popup_ms": 8000,
        "qweather_api_host": "",
        "qweather_api_key": "",
        "zhipu_search_api_key": "",
        "companion_personality": "medium",
        "provider_credentials": {},
        "configuration_mode": "advanced",
        "simple_provider": "aliyun",
        "simple_profile_version": 2,
        "correction_coach_enabled": True,
        "correction_prompt_ms": 15000,
        "correction_safe_replace_timeout_s": 60,
    })
    TOOL_SENSITIVE_KEYS = {"qweather_api_key", "zhipu_search_api_key"}
    PROVIDER_DICT_KEYS = (
        "llm_providers", "stt_providers", "omni_providers", "ask_providers",
        "provider_credentials",
    )

    def __init__(self, config_dir=None, credential_vault_path=None):
        # 生产环境的密钥保险库固定在当前 Windows 用户的 LOCALAPPDATA；
        # 测试或显式配置目录默认放在该目录内，避免污染真实用户数据。
        if credential_vault_path is None and config_dir is not None:
            credential_vault_path = Path(config_dir) / "credential_vault.json"
        self._credential_vault = CredentialVault(credential_vault_path)
        super().__init__(config_dir)
        try:
            # 首次运行 r35 时，把现有便携配置中的密钥迁入稳定保险库。
            self._credential_vault.save_from_config(self._data)
        except OSError as exc:
            print(f"[R14ConfigManager] 密钥保险库初始化失败: {exc}")

    def _load(self) -> dict:
        config = super()._load()
        for key in self.TOOL_SENSITIVE_KEYS:
            if config.get(key):
                config[key] = _decrypt_value(config[key])
        # The old manager did not include ask/shared credentials in nested-key migration.
        for dict_key in ("ask_providers", "provider_credentials"):
            providers = config.get(dict_key)
            if not isinstance(providers, dict):
                continue
            for entry in providers.values():
                if isinstance(entry, dict) and entry.get("api_key"):
                    entry["api_key"] = _decrypt_value(entry["api_key"])

        # 活动配置优先；只从稳定保险库补回缺失的密钥。这样直接解压新版到
        # 新目录时无需重填，同时不会覆盖用户刚在当前配置中更新的 Key。
        config = self._credential_vault.restore_missing(config)
        config["provider_credentials"] = normalize_shared_credentials(config)
        return propagate_shared_credentials(config, config["provider_credentials"])

    def save(self) -> None:
        try:
            plain = propagate_shared_credentials(deepcopy(self._data))
            to_write = deepcopy(plain)
            for key in set(SENSITIVE_KEYS) | self.TOOL_SENSITIVE_KEYS:
                if to_write.get(key):
                    to_write[key] = _encrypt_value(to_write[key])
            for dict_key in self.PROVIDER_DICT_KEYS:
                providers = to_write.get(dict_key)
                if not isinstance(providers, dict):
                    continue
                providers = {key: dict(value) for key, value in providers.items()}
                for entry in providers.values():
                    if not isinstance(entry, dict):
                        continue
                    for field in ("api_key", "secret_key"):
                        if entry.get(field):
                            entry[field] = _encrypt_value(entry[field])
                to_write[dict_key] = providers
            temp_file = self.config_file.with_suffix(".json.tmp")
            with open(temp_file, "w", encoding="utf-8") as stream:
                json.dump(to_write, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_file, self.config_file)
        except Exception as exc:
            print(f"[R14ConfigManager] 保存配置失败: {exc}")
            return
        try:
            self._credential_vault.save_from_config(plain)
        except OSError as exc:
            # 主配置已经安全写入；保险库失败不能让设置界面误判保存失败。
            print(f"[R14ConfigManager] 密钥保险库更新失败: {exc}")



# Apply the generated release overlay after r14-specific fallback values.
from utils.release_defaults import RELEASE_DEFAULTS

R14ConfigManager.DEFAULT_CONFIG.update(deepcopy(RELEASE_DEFAULTS))
