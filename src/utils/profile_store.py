"""Durable per-user settings snapshots and guarded legacy-data migration.

The portable ``config`` directory remains the source of truth.  The profile
snapshot is only used when a new installation has no ``settings.json`` yet,
so an upgrade cannot overwrite settings the user already changed.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Optional


PROFILE_SCHEMA = 1
MIGRATABLE_FILES = (
    "settings.json",
    "correction_memory.db",
    "personal_snippets.db",
    "weather_geocode_cache.json",
)
DATABASE_FILES = frozenset({"correction_memory.db", "personal_snippets.db"})


def default_profile_settings_path() -> Path:
    from core.local_asr_preview import preview_root
    if preview_root() is not None:
        from utils.paths import get_project_root
        return get_project_root() / "config" / "profile_settings.json"
    local = Path(os.environ.get(
        "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    return local / "VoxAI" / "profile_settings.json"


def _read_settings(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("settings root must be an object")
    return payload


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class ProfileSettingsStore:
    """Keep an encrypted settings snapshot outside a portable install."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path is not None else default_profile_settings_path()

    def restore_if_missing(self, config_file: Path) -> bool:
        config_file = Path(config_file)
        if config_file.exists() or not self.path.is_file():
            return False
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if int(payload.get("schema", 0)) != PROFILE_SCHEMA:
                return False
            settings = payload.get("settings")
            if not isinstance(settings, dict):
                return False
            encoded = json.dumps(
                settings, ensure_ascii=False, indent=2).encode("utf-8")
            _atomic_write(config_file, encoded)
            return True
        except (OSError, ValueError, TypeError):
            return False

    def save_from_file(self, config_file: Path) -> None:
        settings = _read_settings(Path(config_file))
        payload = {
            "schema": PROFILE_SCHEMA,
            "updated_at": int(time.time()),
            # Values are copied after ConfigManager encrypted sensitive fields.
            "settings": settings,
        }
        _atomic_write(
            self.path,
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_file(path: Path) -> None:
    if path.name in DATABASE_FILES:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            row = connection.execute("PRAGMA quick_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                raise sqlite3.DatabaseError(f"quick_check failed: {row}")
        finally:
            connection.close()
    elif path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{path.name} root must be an object")


def migrate_legacy_config(source_dir: Path, destination_dir: Path) -> dict:
    """Copy known personal files with validation, backup and atomic replacement.

    Existing destination files are preserved.  This makes the routine safe for
    first-run migration and prevents a legacy folder from replacing newer V4 data.
    """
    source = Path(source_dir).resolve()
    destination = Path(destination_dir).resolve()
    if source == destination:
        raise ValueError("source and destination must differ")
    if not source.is_dir():
        raise FileNotFoundError(source)
    destination.mkdir(parents=True, exist_ok=True)
    staging = destination / f".migration-{time.time_ns()}"
    staging.mkdir()
    report = {"source": str(source), "destination": str(destination),
              "copied": [], "skipped": [], "status": "preparing"}
    installed = []
    try:
        for name in MIGRATABLE_FILES:
            old = source / name
            target = destination / name
            if not old.is_file():
                report["skipped"].append({"file": name, "reason": "missing"})
                continue
            if target.exists():
                report["skipped"].append({"file": name, "reason": "destination_exists"})
                continue
            _validate_file(old)
            staged = staging / name
            shutil.copy2(old, staged)
            _validate_file(staged)
            if _sha256(old) != _sha256(staged):
                raise OSError(f"checksum mismatch: {name}")
            os.replace(staged, target)
            installed.append(target)
            report["copied"].append({"file": name, "sha256": _sha256(target)})
        report["status"] = "completed"
        return report
    except Exception:
        for target in reversed(installed):
            try:
                target.unlink()
            except OSError:
                pass
        report["status"] = "rolled_back"
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

