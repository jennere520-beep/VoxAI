"""Public configuration class with complete V4 assistant defaults."""
from copy import deepcopy

from utils.config_manager_v4_impl import R14ConfigManager as _V4ConfigManager


class R14ConfigManager(_V4ConfigManager):
    DEFAULT_CONFIG = deepcopy(_V4ConfigManager.DEFAULT_CONFIG)
    DEFAULT_CONFIG.update({
        "autostart_enabled": False,
        "window_close_action": "ask",
        "local_commands_enabled": True,
        "companion_mode": "normal",
        "companion_work_location": "",
        "companion_home_location": "",
        "companion_routines": [],
        "work_break_enabled": False,
        "work_minutes": 45,
        "rest_minutes": 10,
        "hotspot_digest_enabled": False,
        "hotspot_digest_time": "09:30",
        "offline_experience_enabled": True,
        "app_launcher_confirm_medium": True,
        "app_ai_correction_enabled": True,
        "hud_font_size": 14,
        "hud_base_height_ratio": 0.075,
        "hud_max_width_ratio": 0.80,
        "hud_max_height_ratio": 0.10,
    })


ConfigManager = R14ConfigManager
