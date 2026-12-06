"""Portable VoxAI settings export/import with recursive secret removal."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from core.professions import DEFAULT_PROMPTS as PROFESSION_DEFAULT_PROMPTS, PROFESSIONS
from core.prompt_upgrade import (PROMPT_PACK_PRODUCTS, PromptUpgradeError,
                                 apply_prompt_updates, parse_prompt_upgrade)
from core.text_refiner import TextRefiner
from utils.version import APP_BUILD, APP_VERSION

PORTABLE_SCHEMA = 1
_SECRET_MARKERS = (
    "api_key", "apikey", "secret", "password", "passwd", "token",
    "credential", "authorization", "private_key", "access_key",
    "license", "beta_key", "activation",
)


class PortableConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PortableConfigSummary:
    path: Path
    setting_count: int
    ignored_secret_count: int
    ignored_unknown_count: int = 0


@dataclass(frozen=True)
class ConfigurationImportPreview:
    path: Path
    kind: str
    fields: tuple[str, ...]
    ignored_secret_count: int = 0
    ignored_unknown_count: int = 0


def _is_secret_leaf(name: str, value: Any) -> bool:
    normalized = str(name).strip().casefold().replace("-", "_")
    if isinstance(value, Mapping):
        return False
    if any(marker in normalized for marker in _SECRET_MARKERS):
        return True
    return isinstance(value, str) and value.startswith("dpapi:")


def _sanitize(value: Any, *, field_name: str = "", stats: dict | None = None):
    stats = stats if stats is not None else {"secrets": 0}
    if _is_secret_leaf(field_name, value):
        stats["secrets"] += 1
        return None, False
    if isinstance(value, Mapping):
        clean = {}
        for key, item in value.items():
            if str(key).startswith("_"):
                continue
            sanitized, keep = _sanitize(item, field_name=str(key), stats=stats)
            if keep:
                clean[str(key)] = sanitized
        return clean, True
    if isinstance(value, list):
        clean_list = []
        for item in value:
            sanitized, keep = _sanitize(item, stats=stats)
            if keep:
                clean_list.append(sanitized)
        return clean_list, True
    if isinstance(value, tuple):
        return _sanitize(list(value), stats=stats)
    if value is None or isinstance(value, (str, bool, int, float)):
        return deepcopy(value), True
    return str(value), True


def _materialize_effective_prompts(config: Mapping[str, Any]) -> dict:
    """Make a migration self-contained even when defaults are stored as empty strings."""
    settings = deepcopy(dict(config))
    function_defaults = {
        "refine_prompt": TextRefiner.DEFAULT_REFINE_PROMPT,
        "translate_prompt": TextRefiner.DEFAULT_TRANSLATE_PROMPT,
        "ask_prompt": TextRefiner.DEFAULT_ASK_PROMPT,
        "omni_preamble": TextRefiner.DEFAULT_OMNI_PREAMBLE,
    }
    for key, default in function_defaults.items():
        if not str(settings.get(key) or "").strip():
            settings[key] = default
    scene_prompts = dict(settings.get("profession_prompts", {}) or {})
    for scene in PROFESSIONS:
        if not str(scene_prompts.get(scene) or "").strip():
            scene_prompts[scene] = PROFESSION_DEFAULT_PROMPTS.get(scene, "")
    settings["profession_prompts"] = scene_prompts
    return settings


def build_portable_payload(config: Mapping[str, Any]) -> tuple[dict, int]:
    stats = {"secrets": 0}
    settings, _ = _sanitize(_materialize_effective_prompts(config), stats=stats)
    payload = {
        "product": "VoxAI",
        "schema": PORTABLE_SCHEMA,
        "app_version": APP_VERSION,
        "build": APP_BUILD,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "contains_secrets": False,
        "settings": settings,
    }
    return payload, int(stats["secrets"])


def export_portable_config(config: Mapping[str, Any], path: Path | str) -> PortableConfigSummary:
    target = Path(path)
    payload, ignored = build_portable_payload(config)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    return PortableConfigSummary(
        target, len(payload["settings"]), ignored, 0)


def _load_payload(path: Path | str) -> dict:
    source = Path(path)
    try:
        payload = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PortableConfigError(f"Invalid portable config: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("product") != "VoxAI":
        raise PortableConfigError("The selected file is not a VoxAI config export")
    if payload.get("schema") != PORTABLE_SCHEMA:
        raise PortableConfigError(
            f"Unsupported config schema: {payload.get('schema')!r}")
    if not isinstance(payload.get("settings"), dict):
        raise PortableConfigError("Portable config has no settings object")
    return payload


def _compatible_type(current: Any, incoming: Any) -> bool:
    if current is None:
        return True
    if isinstance(current, bool):
        return isinstance(incoming, bool)
    if isinstance(current, (int, float)) and not isinstance(current, bool):
        return isinstance(incoming, (int, float)) and not isinstance(incoming, bool)
    return isinstance(incoming, type(current))


def _deep_merge(current: dict, incoming: Mapping[str, Any], *,
                root_allowed: set[str] | None = None,
                depth: int = 0, stats: dict | None = None) -> dict:
    stats = stats if stats is not None else {"unknown": 0}
    merged = deepcopy(current)
    for key, value in incoming.items():
        key = str(key)
        if depth == 0 and root_allowed is not None and key not in root_allowed:
            stats["unknown"] += 1
            continue
        if _is_secret_leaf(key, value):
            continue
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, Mapping):
            merged[key] = _deep_merge(
                existing, value, depth=depth + 1, stats=stats)
        elif key not in merged or _compatible_type(existing, value):
            merged[key] = deepcopy(value)
        else:
            stats["unknown"] += 1
    return merged


def import_portable_config(path: Path | str,
                           current_config: Mapping[str, Any]) -> tuple[dict, PortableConfigSummary]:
    payload = _load_payload(path)
    stats = {"secrets": 0}
    sanitized, _ = _sanitize(payload["settings"], stats=stats)
    merge_stats = {"unknown": 0}
    current = dict(current_config)
    merged = _deep_merge(
        current, sanitized, root_allowed=set(current), stats=merge_stats)
    summary = PortableConfigSummary(
        Path(path), len(sanitized), int(stats["secrets"]),
        int(merge_stats["unknown"]))
    return merged, summary


def prepare_configuration_import(
        path: Path | str,
        current_config: Mapping[str, Any]) -> tuple[dict, ConfigurationImportPreview]:
    """Prepare a sparse config or prompt-only import without writing anything."""
    source = Path(path)
    try:
        raw_text = source.read_text(encoding="utf-8-sig")
        payload = json.loads(raw_text)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PortableConfigError(f"Invalid import file: {exc}") from exc
    if not isinstance(payload, dict):
        raise PortableConfigError("The import file root must be an object")

    product = payload.get("product")
    if product in PROMPT_PACK_PRODUCTS:
        try:
            upgrade = parse_prompt_upgrade(raw_text, "refine")
        except PromptUpgradeError as exc:
            raise PortableConfigError(str(exc)) from exc
        custom_names = {
            str(item.get("name", "")).strip()
            for item in current_config.get("custom_professions", []) or []
            if str(item.get("name", "")).strip()
        }
        allowed = {"refine", "translate", "ask", "omni"}
        allowed.update(f"prof:{name}" for name in PROFESSIONS)
        allowed.update(f"prof:{name}" for name in custom_names)
        unavailable = sorted(set(upgrade.updates) - allowed)
        if unavailable:
            raise PortableConfigError(
                "Prompt file contains unavailable targets: "
                + ", ".join(unavailable))
        merged = apply_prompt_updates(current_config, upgrade)
        preview = ConfigurationImportPreview(
            source, "prompts", tuple(upgrade.updates), 0, 0)
        return merged, preview

    if product != "VoxAI":
        raise PortableConfigError("The selected file is not a VoxAI config or prompt export")
    merged, summary = import_portable_config(source, current_config)
    loaded = _load_payload(source)
    stats = {"secrets": 0}
    sanitized, _ = _sanitize(loaded["settings"], stats=stats)
    allowed_roots = set(current_config)
    fields = tuple(sorted(str(key) for key in sanitized if str(key) in allowed_roots))
    return merged, ConfigurationImportPreview(
        source, "config", fields, int(stats["secrets"]),
        summary.ignored_unknown_count)
