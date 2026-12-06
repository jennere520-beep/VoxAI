from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, TypeVar


@dataclass(frozen=True)
class Theme:
    id: str
    label: str
    directory: str


@dataclass(frozen=True)
class Expression:
    id: str
    label: str


@dataclass(frozen=True)
class EarLayerManifest:
    asset: str
    box: tuple[int, int, int, int]
    pivot: tuple[int, int]
    root_anchor: tuple[int, int]
    bend_direction: int
    mesh: tuple[int, int] = (4, 6)
    overlap_px: int = 12


@dataclass(frozen=True)
class ThemeManifest:
    schema_version: int
    id: str
    label: str
    source_size: tuple[int, int]
    head_guard: tuple[int, int, int, int]
    core: str
    foreground: str
    face_mask: str
    face_box: tuple[int, int, int, int]
    face_safe_box: tuple[int, int, int, int]
    expression_offset: tuple[int, int]
    face_colors: tuple[tuple[int, int, int], tuple[int, int, int]]
    accent: tuple[int, int, int]
    left_ear: EarLayerManifest
    right_ear: EarLayerManifest

    @classmethod
    def load(cls, path: Path) -> "ThemeManifest":
        data = json.loads(path.read_text(encoding="utf-8"))

        def ear(value: dict[str, object]) -> EarLayerManifest:
            return EarLayerManifest(
                asset=str(value["asset"]),
                box=tuple(int(item) for item in value["box"]),  # type: ignore[arg-type]
                pivot=tuple(int(item) for item in value["pivot"]),  # type: ignore[arg-type]
                root_anchor=tuple(int(item) for item in value["root_anchor"]),  # type: ignore[arg-type]
                bend_direction=int(value["bend_direction"]),
                mesh=tuple(int(item) for item in value.get("mesh", (4, 6))),  # type: ignore[arg-type]
                overlap_px=int(value.get("overlap_px", 12)),
            )

        colors = data["face_colors"]
        return cls(
            schema_version=int(data["schema_version"]),
            id=str(data["id"]),
            label=str(data["label"]),
            source_size=tuple(int(item) for item in data["source_size"]),  # type: ignore[arg-type]
            head_guard=tuple(int(item) for item in data["head_guard"]),  # type: ignore[arg-type]
            core=str(data["core"]),
            foreground=str(data.get("foreground", data["core"])),
            face_mask=str(data["face_mask"]),
            face_box=tuple(int(item) for item in data["face_box"]),  # type: ignore[arg-type]
            face_safe_box=tuple(int(item) for item in data["face_safe_box"]),  # type: ignore[arg-type]
            expression_offset=tuple(int(item) for item in data.get("expression_offset", (0, 0))),  # type: ignore[arg-type]
            face_colors=(
                tuple(int(item) for item in colors[0]),  # type: ignore[index]
                tuple(int(item) for item in colors[1]),  # type: ignore[index]
            ),
            accent=tuple(int(item) for item in data["accent"]),  # type: ignore[arg-type]
            left_ear=ear(data["left_ear"]),  # type: ignore[arg-type]
            right_ear=ear(data["right_ear"]),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class EarAnimationProfile:
    left_angle: float
    right_angle: float
    left_bend: float
    right_bend: float
    frequency: float
    amplitude: float
    alternate: bool = False
    vertical_scale: float = 1.0
    tip_sink: float = 0.0
    entry_bounce: float = 0.0
    periodic_flick: bool = False


THEMES: tuple[Theme, ...] = (
    Theme("aurora_cat", "极光猫", "aurora_cat"),
    Theme("antenna_cat", "天线猫", "antenna_cat"),
    Theme("rabbit", "月光兔", "rabbit"),
    Theme("ember_cat", "赤焰猫", "ember_cat"),
    Theme("warm_bear", "暖光熊", "warm_bear"),
    Theme("crystal_cat", "水晶猫", "crystal_cat"),
)

EXPRESSIONS: tuple[Expression, ...] = (
    Expression("sleep", "睡觉"),
    Expression("goofy", "搞怪"),
    Expression("surprised", "惊讶"),
    Expression("confused", "疑惑"),
    Expression("smile", "微笑"),
    Expression("depressed", "沮丧"),
    Expression("angry", "愤怒"),
    Expression("unhappy", "不开心"),
    Expression("tsundere", "傲娇"),
    Expression("sulking", "生闷气"),
)

EAR_ANIMATION_PROFILES: dict[str, EarAnimationProfile] = {
    "sleep": EarAnimationProfile(-18, 18, 0.14, 0.14, 0.35, 1.5, tip_sink=0.03),
    "goofy": EarAnimationProfile(-12, 1, 0.18, 0.04, 1.8, 8.0, alternate=True, entry_bounce=0.06),
    "surprised": EarAnimationProfile(-1, 1, 0.01, 0.01, 5.0, 2.0, alternate=True, vertical_scale=1.06, entry_bounce=0.055),
    "confused": EarAnimationProfile(-1, 20, 0.03, 0.16, 0.55, 3.0, alternate=True),
    "smile": EarAnimationProfile(-5, 5, 0.04, 0.04, 0.9, 4.0),
    "depressed": EarAnimationProfile(-24, 24, 0.20, 0.20, 0.32, 1.5, tip_sink=0.03),
    "angry": EarAnimationProfile(30, -30, 0.10, 0.10, 4.5, 3.0, alternate=True, tip_sink=0.07),
    "unhappy": EarAnimationProfile(-16, 16, 0.12, 0.12, 0.30, 1.0),
    "tsundere": EarAnimationProfile(-18, 1, 0.16, 0.03, 0.0, 0.0, periodic_flick=True),
    "sulking": EarAnimationProfile(-26, 26, 0.22, 0.22, 1.2, 2.5, alternate=True),
}

THEME_BY_ID = {item.id: item for item in THEMES}
EXPRESSION_BY_ID = {item.id: item for item in EXPRESSIONS}


@dataclass
class Settings:
    schema_version: int = 2
    theme: str = "aurora_cat"
    expression: str = "smile"
    size: int = 180
    x: int | None = None
    y: int | None = None
    auto_expression: bool = False
    always_on_top: bool = True

    def normalized(self) -> "Settings":
        self.schema_version = 2
        if self.theme not in THEME_BY_ID:
            self.theme = "aurora_cat"
        if self.expression not in EXPRESSION_BY_ID:
            self.expression = "smile"
        self.size = max(120, min(260, int(self.size)))
        return self

    @classmethod
    def load(cls, path: Path) -> "Settings":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            version = int(data.get("schema_version", 1))
            known = {field: data[field] for field in cls.__dataclass_fields__ if field in data}
            settings = cls(**known)
            if version < 2:
                old_size = max(1, int(data.get("size", 360)))
                new_size = max(120, min(260, int(round(old_size / 2))))
                center_delta = (old_size - new_size) // 2
                settings.size = new_size
                if settings.x is not None:
                    settings.x = int(settings.x) + center_delta
                if settings.y is not None:
                    settings.y = int(settings.y) + center_delta
                settings.schema_version = 2
                settings.normalized()
                try:
                    settings.save(path)
                except OSError:
                    pass
                return settings
            return settings.normalized()
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(asdict(self.normalized()), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def calculate_gaze(
    pointer_x: float,
    pointer_y: float,
    center_x: float,
    center_y: float,
    *,
    activation_radius: float,
    max_offset: float,
) -> tuple[float, float, float]:
    """Return pupil offset and the normalized 0..1 pointer proximity."""
    dx = pointer_x - center_x
    dy = pointer_y - center_y
    distance = math.hypot(dx, dy)
    if distance >= activation_radius or activation_radius <= 0:
        return 0.0, 0.0, 0.0

    proximity = 1.0 - distance / activation_radius
    if distance < 1e-6:
        return 0.0, 0.0, 1.0

    strength = min(1.0, distance / (activation_radius * 0.38))
    return (
        dx / distance * max_offset * strength,
        dy / distance * max_offset * strength,
        proximity,
    )


T = TypeVar("T")


def cycle(items: Iterable[T], current: T, step: int = 1) -> T:
    values = tuple(items)
    if not values:
        raise ValueError("items must not be empty")
    try:
        index = values.index(current)
    except ValueError:
        index = 0
    return values[(index + step) % len(values)]