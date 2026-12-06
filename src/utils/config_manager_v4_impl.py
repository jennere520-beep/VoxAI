"""V4 configuration facade built on the frozen V3/r40 implementation."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from utils.paths import ensure_dir
from utils.profile_store import ProfileSettingsStore
from utils.config_manager_v3 import R14ConfigManager as _V3ConfigManager


class R14ConfigManager(_V3ConfigManager):
    """Preserve r40 behavior and add per-user settings continuity."""

    DEFAULT_CONFIG = deepcopy(_V3ConfigManager.DEFAULT_CONFIG)
    DEFAULT_CONFIG.update({
        "text_processing_engine": "online",
        "local_commands_enabled": True,
        "companion_mode": "normal",
        "companion_work_location": "",
        "companion_home_location": "",
        "companion_routines": [],
        "automatic_greetings_enabled": True,
        "hotspot_digest_enabled": False,
        "offline_experience_enabled": True,
        "app_launcher_confirm_medium": True,
        "app_ai_correction_enabled": True,
        "video_activity_detection_enabled": True,
        "activity_input_window_seconds": 90,
        "work_break_repeat_minutes": 15,
        # Six independent speech categories.  Keep the legacy notice key so an
        # older profile can still be read, but new UI/runtime routing uses the
        # explicit switches below and never overwrites credentials/settings.
        "notice_voice_announcement_enabled": True,
        "voice_input_status_announcement_enabled": False,
        "followup_voice_announcement_enabled": True,
        "operation_result_voice_announcement_enabled": False,
        "schedule_operation_voice_announcement_enabled": False,
        "timer_voice_announcement_enabled": True,
        "companion_voice_announcement_enabled": True,
        "timer_voice_style": "natural",
        "automatic_location_enabled": True,
        "network_location_fallback_enabled": False,
        "location_refresh_minutes": 10,
        "location_match_radius_meters": 1000,
        "extreme_weather_alerts_enabled": True,
        "weekend_advice_enabled": True,
        "weekend_advice_time": "09:00",
        # Disk-backed, overlap-safe transcription for meetings/interviews.
        "long_recording_enabled": True,
        "long_recording_modes": [
            "会议", "访谈", "采访", "讲座", "课堂记录",
            "听课记录", "庭审记录", "会诊记录", "会议纪要", "长录音"],
        "long_recording_segment_minutes": 3.0,
        "long_recording_max_segment_minutes": 5.0,
        "long_recording_overlap_seconds": 0.8,
        "long_recording_cut_silence_rms": 140.0,
        "long_recording_keep_audio": True,
    })

    def __init__(self, config_dir=None, credential_vault_path=None,
                 profile_settings_path=None):
        active_dir = Path(config_dir) if config_dir is not None else ensure_dir("config")
        active_dir.mkdir(parents=True, exist_ok=True)
        if profile_settings_path is None and config_dir is not None:
            # Explicit directories are tests/import sandboxes; keep them isolated
            # from the real Windows user profile unless a profile path is supplied.
            profile_settings_path = active_dir / "profile_settings.json"
        self._profile_store = ProfileSettingsStore(profile_settings_path)
        self._profile_store.restore_if_missing(active_dir / "settings.json")
        super().__init__(active_dir, credential_vault_path=credential_vault_path)

    def save(self) -> None:
        super().save()
        if not self.config_file.is_file():
            return
        try:
            # The base manager has already DPAPI-encrypted secrets on disk.
            self._profile_store.save_from_file(self.config_file)
        except (OSError, ValueError, TypeError) as exc:
            # Active settings already succeeded and must remain usable even when
            # the optional recovery snapshot is unavailable.
            print(f"[R14ConfigManager] 用户配置快照更新失败: {exc}")


ConfigManager = R14ConfigManager
