"""Export and safely import prompt-only VoxAI configuration files.

Prompt files may update function/scene prompts only. This module deliberately
has no access to model, URL, credential, hotkey, or switch fields.
"""
from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Mapping, Any

from core.professions import DEFAULT_PROMPTS as PROFESSION_DEFAULT_PROMPTS, PROFESSIONS
from core.text_refiner import TextRefiner
from utils.version import APP_BUILD, APP_VERSION


PROMPT_EXPORT_PRODUCT = "VoxAI Prompt Export"
LEGACY_PROMPT_PACK_PRODUCT = "VoxAI Prompt Pack"
PROMPT_PACK_PRODUCTS = frozenset((PROMPT_EXPORT_PRODUCT, LEGACY_PROMPT_PACK_PRODUCT))
PROMPT_PACK_PRODUCT = PROMPT_EXPORT_PRODUCT
PROMPT_PACK_SCHEMA = 1
MAX_PACKAGE_CHARS = 200_000
MAX_PROMPT_CHARS = 50_000
_FUNCTION_CONFIG_KEYS = {
    "refine": "refine_prompt",
    "translate": "translate_prompt",
    "ask": "ask_prompt",
    "omni": "omni_preamble",
}
_FUNCTION_KEYS = frozenset(_FUNCTION_CONFIG_KEYS)
_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\n(?P<body>[\s\S]*?)\n```\s*$", re.IGNORECASE)


class PromptUpgradeError(ValueError):
    """Raised when an upgrade package is malformed or unsafe."""


@dataclass(frozen=True)
class PromptUpgrade:
    name: str
    version: str
    updates: dict[str, str]
    structured: bool


@dataclass(frozen=True)
class PromptExportSummary:
    path: Path
    target_count: int
    scope: str


def _validate_prompt(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise PromptUpgradeError(f"{label} 必须是文本")
    text = value.strip()
    if not text:
        raise PromptUpgradeError(f"{label} 不能为空")
    if len(text) > MAX_PROMPT_CHARS:
        raise PromptUpgradeError(
            f"{label} 超过 {MAX_PROMPT_CHARS} 字符上限")
    return text


def _scene_key(name: object) -> str:
    if not isinstance(name, str):
        raise PromptUpgradeError("场景名称必须是文本")
    scene = name.strip()
    if not scene or len(scene) > 80 or any(ord(ch) < 32 for ch in scene):
        raise PromptUpgradeError("场景名称为空、过长或包含控制字符")
    return f"prof:{scene}"


def _strip_fence(text: str) -> str:
    match = _FENCE_RE.match(text)
    return match.group("body").strip() if match else text.strip()


def _parse_structured(payload: dict) -> PromptUpgrade:
    allowed_fields = {
        "product", "schema", "name", "version", "app_version",
        "exported_at", "scope", "prompts", "professions",
    }
    unknown_fields = sorted(set(payload) - allowed_fields)
    if unknown_fields:
        raise PromptUpgradeError(
            "升级包含有非提示词字段：" + "、".join(unknown_fields))
    if payload.get("product") not in PROMPT_PACK_PRODUCTS:
        raise PromptUpgradeError("该 JSON 不是 VoxAI 提示词升级包")
    if payload.get("schema") != PROMPT_PACK_SCHEMA:
        raise PromptUpgradeError(
            f"不支持的提示词升级包版本：{payload.get('schema')!r}")
    prompts = payload.get("prompts", {})
    professions = payload.get("professions", {})
    if not isinstance(prompts, dict) or not isinstance(professions, dict):
        raise PromptUpgradeError("prompts 和 professions 必须是对象")
    unknown = sorted(set(prompts) - _FUNCTION_KEYS)
    if unknown:
        raise PromptUpgradeError("未知功能提示词：" + "、".join(unknown))

    updates: dict[str, str] = {}
    for key, value in prompts.items():
        updates[key] = _validate_prompt(value, key)
    for name, value in professions.items():
        key = _scene_key(name)
        if key in updates:
            raise PromptUpgradeError(f"重复目标：{name}")
        updates[key] = _validate_prompt(value, str(name))
    if not updates:
        raise PromptUpgradeError("升级包没有包含任何提示词")
    name = str(payload.get("name") or "VoxAI 提示词升级包").strip()
    version = str(payload.get("version") or "未标注").strip()
    return PromptUpgrade(name, version, updates, True)


def parse_prompt_upgrade(text: str, current_key: str) -> PromptUpgrade:
    """Parse plain prompt text or a structured prompt-only upgrade package."""
    if not isinstance(text, str):
        raise PromptUpgradeError("粘贴内容必须是文本")
    if len(text) > MAX_PACKAGE_CHARS:
        raise PromptUpgradeError(
            f"粘贴内容超过 {MAX_PACKAGE_CHARS} 字符上限")
    content = _strip_fence(text)
    if not content:
        raise PromptUpgradeError("请先粘贴提示词或提示词升级包")

    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict) and (
            payload.get("product") in PROMPT_PACK_PRODUCTS
            or any(key in payload for key in ("schema", "prompts", "professions"))):
        return _parse_structured(payload)
    # A prompt may itself be valid JSON. Unless it identifies itself as a
    # prompt pack, preserve it as ordinary prompt text instead of interpreting it.

    if current_key not in _FUNCTION_KEYS and not current_key.startswith("prof:"):
        raise PromptUpgradeError("当前未选择可替换的提示词")
    prompt = _validate_prompt(content, "提示词")
    return PromptUpgrade("单个提示词替换", "本次粘贴", {current_key: prompt}, False)



def apply_prompt_updates(config: Mapping[str, Any],
                         upgrade: PromptUpgrade) -> dict[str, Any]:
    """Return a copy with only prompt-bearing fields changed."""
    updated = deepcopy(dict(config))
    profession_prompts = dict(updated.get("profession_prompts", {}) or {})
    custom_professions = deepcopy(updated.get("custom_professions", []) or [])
    for key, prompt in upgrade.updates.items():
        if key in _FUNCTION_KEYS:
            updated[_FUNCTION_CONFIG_KEYS[key]] = prompt
            continue
        if not key.startswith("prof:"):
            raise PromptUpgradeError(f"Unsupported prompt target: {key}")
        scene = key[5:]
        custom = next(
            (item for item in custom_professions
             if str(item.get("name", "")).strip() == scene), None)
        if custom is not None:
            custom["prompt"] = prompt
        else:
            profession_prompts[scene] = prompt
    updated["profession_prompts"] = profession_prompts
    updated["custom_professions"] = custom_professions
    return updated


def _effective_prompt(config: Mapping[str, Any], key: str) -> str:
    defaults = {
        "refine": TextRefiner.DEFAULT_REFINE_PROMPT,
        "translate": TextRefiner.DEFAULT_TRANSLATE_PROMPT,
        "ask": TextRefiner.DEFAULT_ASK_PROMPT,
        "omni": TextRefiner.DEFAULT_OMNI_PREAMBLE,
    }
    if key in _FUNCTION_KEYS:
        return str(config.get(_FUNCTION_CONFIG_KEYS[key]) or defaults[key]).strip()
    if not key.startswith("prof:"):
        raise PromptUpgradeError(f"Unsupported prompt target: {key}")
    scene = key[5:]
    for item in config.get("custom_professions", []) or []:
        if str(item.get("name", "")).strip() == scene:
            return str(item.get("prompt") or "").strip()
    overrides = config.get("profession_prompts", {}) or {}
    return str(overrides.get(scene) or PROFESSION_DEFAULT_PROMPTS.get(scene, "")).strip()


def build_prompt_export(config: Mapping[str, Any],
                        selected_key: str | None = None) -> dict:
    prompts: dict[str, str] = {}
    professions: dict[str, str] = {}
    if selected_key:
        value = _validate_prompt(_effective_prompt(config, selected_key), selected_key)
        if selected_key in _FUNCTION_KEYS:
            prompts[selected_key] = value
        elif selected_key.startswith("prof:"):
            professions[selected_key[5:]] = value
        else:
            raise PromptUpgradeError(f"Unsupported prompt target: {selected_key}")
        scope = "single"
    else:
        for key in _FUNCTION_KEYS:
            prompts[key] = _validate_prompt(_effective_prompt(config, key), key)
        for scene in PROFESSIONS:
            professions[scene] = _validate_prompt(
                _effective_prompt(config, f"prof:{scene}"), scene)
        for item in config.get("custom_professions", []) or []:
            scene = str(item.get("name", "")).strip()
            prompt = str(item.get("prompt") or "").strip()
            if scene and prompt:
                professions[scene] = _validate_prompt(prompt, scene)
        scope = "all"
    return {
        "product": PROMPT_EXPORT_PRODUCT,
        "schema": PROMPT_PACK_SCHEMA,
        "name": "VoxAI prompt export",
        "version": APP_BUILD,
        "app_version": APP_VERSION,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scope": scope,
        "prompts": prompts,
        "professions": professions,
    }


def export_prompt_package(config: Mapping[str, Any], path: Path | str,
                          selected_key: str | None = None) -> PromptExportSummary:
    target = Path(path)
    payload = build_prompt_export(config, selected_key)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
    count = len(payload["prompts"]) + len(payload["professions"])
    return PromptExportSummary(target, count, str(payload["scope"]))
