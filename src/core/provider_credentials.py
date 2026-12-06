"""共享模型供应商凭据，同时保持各通道模型名称相互独立。"""
from __future__ import annotations

from copy import deepcopy
from typing import Dict, Optional


PROVIDER_ALIASES = {
    "aliyun_omni": "aliyun",
}
PROVIDER_MAPS = (
    ("llm", "llm_provider", "llm_providers"),
    ("ask", "ask_provider", "ask_providers"),
    ("stt", "stt_provider", "stt_providers"),
    ("omni", "omni_provider", "omni_providers"),
)
NON_SHAREABLE = {"", "custom", "baidu"}


def canonical_provider_key(provider_key: str) -> str:
    key = (provider_key or "").strip().lower()
    return PROVIDER_ALIASES.get(key, key)


def is_shareable_provider(provider_key: str) -> bool:
    return canonical_provider_key(provider_key) not in NON_SHAREABLE


def _remember(credentials: dict, provider_key: str, entry: dict,
              overwrite: bool = False) -> None:
    canonical = canonical_provider_key(provider_key)
    if not is_shareable_provider(canonical) or not isinstance(entry, dict):
        return
    # 旧配置只有默认 Base URL、没有 Key 时不应创建“显式空凭据”。
    # 否则用户稍后在任一通道填入 Key，会被这个空共享条目反向覆盖。
    api_key = str(entry.get("api_key") or "").strip()
    if canonical not in credentials and not api_key:
        return
    target = credentials.setdefault(canonical, {"api_key": "", "base_url": ""})
    for field in ("api_key", "base_url"):
        value = str(entry.get(field) or "").strip()
        if value and (overwrite or not target.get(field)):
            target[field] = value


def normalize_shared_credentials(config: dict) -> Dict[str, Dict[str, str]]:
    """从新共享表或旧的四套通道配置合并供应商凭据。

    已存在的共享凭据优先；旧配置迁移时优先当前启用的指令、通用、
    语音识别与一体化通道，再补齐历史供应商条目。
    """
    credentials: Dict[str, Dict[str, str]] = {}
    explicit_credentials: Dict[str, Dict[str, str]] = {}
    explicit = config.get("provider_credentials") or {}
    if isinstance(explicit, dict):
        for key, entry in explicit.items():
            canonical = canonical_provider_key(key)
            if is_shareable_provider(canonical) and isinstance(entry, dict):
                explicit_credentials[canonical] = {
                    "api_key": str(entry.get("api_key") or "").strip(),
                    "base_url": str(entry.get("base_url") or "").strip(),
                }

    active = []
    order = (
        ("ask_provider", "ask_providers"),
        ("llm_provider", "llm_providers"),
        ("stt_provider", "stt_providers"),
        ("omni_provider", "omni_providers"),
    )
    for selected_key, map_key in order:
        provider_key = config.get(selected_key, "") or ""
        providers = config.get(map_key) or {}
        if isinstance(providers, dict):
            active.append((provider_key, providers.get(provider_key) or {}))
    for provider_key, entry in active:
        _remember(credentials, provider_key, entry)

    for _channel, _selected_key, map_key in PROVIDER_MAPS:
        providers = config.get(map_key) or {}
        if not isinstance(providers, dict):
            continue
        for provider_key, entry in providers.items():
            _remember(credentials, provider_key, entry)

    _remember(credentials, config.get("llm_provider", ""), {
        "api_key": config.get("refine_api_key", ""),
        "base_url": config.get("refine_base_url", ""),
    })
    _remember(credentials, config.get("omni_provider", "aliyun_omni"), {
        "api_key": config.get("omni_api_key", ""),
        "base_url": config.get("omni_base_url", ""),
    })
    _remember(credentials, "siliconflow", {
        "api_key": config.get("siliconflow_api_key", ""),
        "base_url": config.get("siliconflow_base_url", ""),
    })
    _remember(credentials, "openai", {
        "api_key": config.get("openai_stt_api_key", ""),
        "base_url": config.get("openai_stt_base_url", ""),
    })
    credentials.update(explicit_credentials)
    return credentials


def remember_shared_credentials(credentials: dict, provider_key: str,
                                api_key: str, base_url: str) -> None:
    """记录用户本次编辑；空值也会同步，以支持主动清除凭据。"""
    canonical = canonical_provider_key(provider_key)
    if not is_shareable_provider(canonical):
        return
    credentials[canonical] = {
        "api_key": (api_key or "").strip(),
        "base_url": (base_url or "").strip(),
    }


def resolve_provider_entry(config, provider_key: str,
                           entry: Optional[dict] = None) -> dict:
    """以共享 Key/URL 覆盖通道副本，但绝不改动该通道的 model。"""
    resolved = dict(entry or {})
    canonical = canonical_provider_key(provider_key)
    if not is_shareable_provider(canonical):
        return resolved
    credentials = config.get("provider_credentials")
    if not isinstance(credentials, dict):
        credentials = normalize_shared_credentials(config)
    if canonical not in credentials:
        return resolved
    shared = credentials.get(canonical) or {}
    for field in ("api_key", "base_url"):
        resolved[field] = str(shared.get(field) or "").strip()
    return resolved


def propagate_shared_credentials(config: dict,
                                 credentials: Optional[dict] = None) -> dict:
    """把共享凭据回填兼容字段；返回传入配置，模型名保持原值。"""
    shared = deepcopy(credentials if credentials is not None
                      else normalize_shared_credentials(config))
    config["provider_credentials"] = shared
    for _channel, selected_key, map_key in PROVIDER_MAPS:
        providers = config.get(map_key)
        if not isinstance(providers, dict):
            continue
        hydrated = {}
        for provider_key, entry in providers.items():
            hydrated[provider_key] = resolve_provider_entry(
                {"provider_credentials": shared}, provider_key, entry)
        config[map_key] = hydrated

    llm_key = config.get("llm_provider", "")
    llm_entry = (config.get("llm_providers") or {}).get(llm_key) or {}
    if llm_entry:
        config["refine_api_key"] = llm_entry.get("api_key", "")
        config["refine_base_url"] = llm_entry.get("base_url", "")
        config["refine_model"] = llm_entry.get("model", "")

    omni_key = config.get("omni_provider", "")
    omni_entry = (config.get("omni_providers") or {}).get(omni_key) or {}
    if omni_entry:
        config["omni_api_key"] = omni_entry.get("api_key", "")
        config["omni_base_url"] = omni_entry.get("base_url", "")
        config["omni_model"] = omni_entry.get("model", "")

    zhipu = shared.get("zhipu") or {}
    if not config.get("zhipu_search_api_key") and zhipu.get("api_key"):
        config["zhipu_search_api_key"] = zhipu["api_key"]
    return config
