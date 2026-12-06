from __future__ import annotations

from collections import OrderedDict
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from .model import (
    EAR_ANIMATION_PROFILES,
    EXPRESSION_BY_ID,
    THEME_BY_ID,
    EarAnimationProfile,
    EarLayerManifest,
    ThemeManifest,
)

RGBA = tuple[int, int, int, int]
TRANSITION_SECONDS = 0.45
FACE_UNDERLAY_OVERLAP_SOURCE_PX = 6
SCALED_CACHE_LIMIT = 8

# This is a rendering contract, not documentation-only ordering.  The ears
# are detachable/animated parts and must stay behind the opaque head shell;
# otherwise their cut edges become visible at the roots.  Keep the foreground
# last even when adding new effects between these layers.
PET_FRAME_LAYER_ORDER = (
    "ears_back",
    "face_screen_underlay",
    "dynamic_expression",
    "head_foreground",
)

# 字体按像素尺寸缓存：动画逐帧取字体，避免每帧重开 ttf 文件
_FONT_CACHE: dict = {}


def _resize_premultiplied(img: Image.Image, size: tuple, resample) -> Image.Image:
    """预乘 alpha 后重采样、采样完还原：透明区的黑 RGB 不再渗进边缘

    素材透明区域携带近黑 RGB（实测 21312/21329 采样点），直接 LANCZOS
    重采样会把黑色渗进边缘像素，形成宠物球边缘的一圈黑线。
    """
    arr = np.asarray(img.convert("RGBA")).astype(np.float32)
    arr[..., :3] *= arr[..., 3:4] / 255.0
    resized = Image.fromarray(arr.astype(np.uint8), "RGBA").resize(size, resample)
    out = np.asarray(resized).astype(np.float32)
    alpha = out[..., 3:4] / 255.0
    out[..., :3] = np.where(alpha > 0, out[..., :3] / np.maximum(alpha, 1e-6), 0.0)
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGBA")


@dataclass(frozen=True)
class _ScaledTheme:
    manifest: ThemeManifest
    size: int
    scale: float
    foreground: Image.Image
    screen: Image.Image
    face_mask: Image.Image
    dynamic_mask: Image.Image
    face_underlay_mask: Image.Image
    left_ear: Image.Image
    right_ear: Image.Image


class PetRenderer:
    """V2 layered renderer. The core layer is immutable in every frame."""

    def __init__(self, theme_dir: Path):
        self.theme_dir = Path(theme_dir)
        self._manifest_cache: dict[str, ThemeManifest] = {}
        self._source_cache: dict[tuple[str, str, str], Image.Image] = {}
        self._base_mask_cache: dict[str, tuple[Image.Image, Image.Image]] = {}
        self._scaled_cache: OrderedDict[tuple[str, int], _ScaledTheme] = OrderedDict()
        self._ear_warp_cache: dict[tuple[int, float, float, float, float], tuple[Image.Image, int, tuple[float, float]]] = {}

    def manifest(self, theme_id: str) -> ThemeManifest:
        theme_id = theme_id if theme_id in THEME_BY_ID else "aurora_cat"
        if theme_id not in self._manifest_cache:
            theme = THEME_BY_ID[theme_id]
            manifest = ThemeManifest.load(self.theme_dir / theme.directory / "theme.json")
            if manifest.schema_version != 2 or manifest.id != theme_id:
                raise ValueError(f"invalid V2 theme manifest: {theme_id}")
            self._manifest_cache[theme_id] = manifest
        return self._manifest_cache[theme_id]

    def _source(self, theme_id: str, asset: str, mode: str = "RGBA") -> Image.Image:
        key = (theme_id, asset, mode)
        if key not in self._source_cache:
            directory = THEME_BY_ID[theme_id].directory
            self._source_cache[key] = Image.open(self.theme_dir / directory / asset).convert(mode)
        return self._source_cache[key]

    def _base_masks(self, theme_id: str, manifest: ThemeManifest) -> tuple[Image.Image, Image.Image]:
        """Build source-scale face/opening supports without altering the hand-edited foreground."""
        if theme_id in self._base_mask_cache:
            return self._base_mask_cache[theme_id]

        core_alpha = self._source(theme_id, manifest.core).getchannel("A")
        foreground_alpha = self._source(theme_id, manifest.foreground).getchannel("A")
        face_mask = self._source(theme_id, manifest.face_mask, "L")
        overlap_radius = max(1, FACE_UNDERLAY_OVERLAP_SOURCE_PX)
        face_support = face_mask.filter(
            ImageFilter.MaxFilter(overlap_radius * 2 + 1)
        ).point(lambda value: 255 if value else 0)
        # ``core1.png`` also removes the shell underneath both ear roots.  That
        # upper opening belongs to the ear layer and must never be back-filled
        # with the dark face-screen gradient; doing so produces a black/brown
        # arc at every antialiased ear/head seam.  Restrict inferred openings
        # to the real face window before adding them to the dynamic underlay.
        face_region = Image.new("L", core_alpha.size, 0)
        region_draw = ImageDraw.Draw(face_region)
        fx0, fy0, fx1, fy1 = manifest.face_box
        region_draw.rectangle(
            (
                max(0, fx0 - overlap_radius),
                max(0, fy0 - overlap_radius),
                min(core_alpha.width - 1, fx1 + overlap_radius),
                min(core_alpha.height - 1, fy1 + overlap_radius),
            ),
            fill=255,
        )
        opening_support = ImageChops.multiply(
            ImageChops.subtract(core_alpha, foreground_alpha).point(
                lambda value: 255 if value else 0
            ),
            face_region,
        ).point(
            lambda value: 255 if value else 0
        )
        dynamic_mask = ImageChops.lighter(face_support, opening_support)
        self._base_mask_cache[theme_id] = (face_support, dynamic_mask)
        return face_support, dynamic_mask

    @staticmethod
    def _screen_gradient(manifest: ThemeManifest, mask: Image.Image, size: int) -> Image.Image:
        top, bottom = manifest.face_colors
        strip = Image.new("RGBA", (1, size))
        strip.putdata([
            tuple(round(top[i] + (bottom[i] - top[i]) * y / max(1, size - 1)) for i in range(3)) + (255,)
            for y in range(size)
        ])
        screen = strip.resize((size, size), Image.Resampling.BILINEAR)
        screen.putalpha(mask)
        return screen

    def _scaled(self, theme_id: str, size: int) -> _ScaledTheme:
        key = (theme_id, size)
        if key in self._scaled_cache:
            self._scaled_cache.move_to_end(key)
            return self._scaled_cache[key]
        manifest = self.manifest(theme_id)
        source_width, source_height = manifest.source_size
        if source_width != source_height:
            raise ValueError(f"theme canvas must be square: {theme_id}")
        scale = size / source_width
        dimensions = (size, size)
        foreground = _resize_premultiplied(
            self._source(theme_id, manifest.foreground), dimensions, Image.Resampling.LANCZOS
        )
        face_mask = self._source(theme_id, manifest.face_mask, "L").resize(
            dimensions, Image.Resampling.LANCZOS
        )
        if not face_mask.getbbox():
            raise ValueError(f"empty face mask: {theme_id}")
        base_face_support, base_dynamic = self._base_masks(theme_id, manifest)
        face_support = base_face_support.resize(dimensions, Image.Resampling.LANCZOS)
        dynamic_mask = base_dynamic.resize(dimensions, Image.Resampling.LANCZOS)
        core_alpha = np.asarray(
            self._source(theme_id, manifest.core).getchannel("A").resize(
                dimensions, Image.Resampling.LANCZOS
            ),
            dtype=np.int32,
        )
        foreground_alpha = np.asarray(foreground.getchannel("A"), dtype=np.int32)
        # Only repair foreground alpha loss inside the already-approved face
        # underlay.  In particular, do not resurrect the face screen beneath
        # ear-root cut-outs above ``face_box``.
        approved_underlay = np.asarray(dynamic_mask, dtype=np.int32) > 0
        removed = (foreground_alpha < core_alpha) & approved_underlay
        denominator = 255 - foreground_alpha
        scaled_opening = Image.fromarray(
            np.where(removed, 255, 0).astype(np.uint8), "L"
        )
        dynamic_mask = ImageChops.lighter(dynamic_mask, scaled_opening)
        required = np.zeros_like(core_alpha, dtype=np.int32)
        required[removed] = (
            255 * (core_alpha[removed] - foreground_alpha[removed])
            + denominator[removed] - 1
        ) // denominator[removed]
        required_mask = Image.fromarray(np.clip(required, 0, 255).astype(np.uint8), "L")
        face_underlay_mask = ImageChops.lighter(face_support, required_mask)

        def ear_image(ear: EarLayerManifest) -> Image.Image:
            x0, y0, x1, y1 = ear.box
            ear_size = (
                max(1, round((x1 - x0) * scale)),
                max(1, round((y1 - y0) * scale)),
            )
            return _resize_premultiplied(
                self._source(theme_id, ear.asset), ear_size, Image.Resampling.LANCZOS
            )

        scaled = _ScaledTheme(
            manifest=manifest,
            size=size,
            scale=scale,
            foreground=foreground,
            screen=self._screen_gradient(manifest, face_underlay_mask, size),
            face_mask=face_mask,
            dynamic_mask=dynamic_mask,
            face_underlay_mask=face_underlay_mask,
            left_ear=ear_image(manifest.left_ear),
            right_ear=ear_image(manifest.right_ear),
        )
        self._scaled_cache[key] = scaled
        self._scaled_cache.move_to_end(key)
        while len(self._scaled_cache) > SCALED_CACHE_LIMIT:
            _, evicted = self._scaled_cache.popitem(last=False)
            ear_ids = {id(evicted.left_ear), id(evicted.right_ear)}
            for warp_key in tuple(self._ear_warp_cache):
                if warp_key[0] in ear_ids:
                    self._ear_warp_cache.pop(warp_key, None)
        return scaled

    @staticmethod
    def _internal_size(canvas_size: int) -> int:
        # 小尺寸至少 320 超采样；大尺寸原生渲染（超过 320 再放大是上行模糊）
        return max(320, canvas_size)

    def render_static_core(self, theme_id: str, canvas_size: int) -> Image.Image:
        theme_id = theme_id if theme_id in THEME_BY_ID else "aurora_cat"
        internal = self._internal_size(canvas_size)
        layers = self._scaled(theme_id, internal)
        result = Image.new("RGBA", (internal, internal), (0, 0, 0, 0))
        # Static previews use the untouched edited ear pixels.  Applying an
        # expression bend here would open a transient alpha gap without an
        # animation clock to close it on the next frame.
        for image, ear in (
            (layers.left_ear, layers.manifest.left_ear),
            (layers.right_ear, layers.manifest.right_ear),
        ):
            result.alpha_composite(
                image,
                (round(ear.box[0] * layers.scale), round(ear.box[1] * layers.scale)),
            )
        result.alpha_composite(layers.screen)
        result.alpha_composite(layers.foreground)
        return result if internal == canvas_size else _resize_premultiplied(
            result, (canvas_size, canvas_size), Image.Resampling.LANCZOS)

    def render(
        self,
        theme_id: str,
        expression_id: str,
        canvas_size: int,
        *,
        gaze: tuple[float, float] = (0.0, 0.0),
        face_offset: tuple[float, float] = (0.0, 0.0),
        proximity: float = 0.0,
        time_s: float = 0.0,
        expression_age_s: float = 1.0,
        previous_expression_id: str | None = None,
    ) -> Image.Image:
        _ = proximity  # 预留参数（Cython 不允许 del 类型化参数，用赋值占位）
        theme_id = theme_id if theme_id in THEME_BY_ID else "aurora_cat"
        expression_id = expression_id if expression_id in EXPRESSION_BY_ID else "smile"
        previous_expression_id = previous_expression_id if previous_expression_id in EXPRESSION_BY_ID else expression_id
        canvas_size = max(1, int(canvas_size))
        internal = self._internal_size(canvas_size)
        layers = self._scaled(theme_id, internal)
        result = Image.new("RGBA", (internal, internal), (0, 0, 0, 0))
        # Ears deliberately come first.  core1.png is the head/body foreground
        # and is composited last so it hides both ear roots and their animated
        # mesh edges.  Reversing these calls creates a visible pasted-on seam.
        self._compose_ears(result, layers, expression_id, previous_expression_id, max(0.0, expression_age_s), time_s)
        result.alpha_composite(layers.screen)

        face = Image.new("RGBA", result.size, (0, 0, 0, 0))
        ratio = internal / canvas_size
        self._draw_expression(
            face, layers, expression_id,
            (gaze[0] * ratio, gaze[1] * ratio), time_s,
            (face_offset[0] * ratio, face_offset[1] * ratio),
        )
        face.putalpha(ImageChops.multiply(face.getchannel("A"), layers.dynamic_mask))
        result.alpha_composite(face)
        # Hard z-order rule: head foreground always covers the ear layer.
        result.alpha_composite(layers.foreground)
        return result if internal == canvas_size else _resize_premultiplied(
            result, (canvas_size, canvas_size), Image.Resampling.LANCZOS)

    @staticmethod
    def _spring_progress(age: float) -> float:
        if age >= TRANSITION_SECONDS:
            return 1.0
        return max(0.0, min(1.08, 1.0 - math.exp(-8.0 * age) * math.cos(13.0 * age)))

    @staticmethod
    def _blend_profile(old: EarAnimationProfile, new: EarAnimationProfile, t: float) -> EarAnimationProfile:
        mix = lambda a, b: a + (b - a) * t
        return EarAnimationProfile(
            mix(old.left_angle, new.left_angle), mix(old.right_angle, new.right_angle),
            mix(old.left_bend, new.left_bend), mix(old.right_bend, new.right_bend),
            mix(old.frequency, new.frequency), mix(old.amplitude, new.amplitude), new.alternate,
            mix(old.vertical_scale, new.vertical_scale), mix(old.tip_sink, new.tip_sink),
            mix(old.entry_bounce, new.entry_bounce), new.periodic_flick,
        )

    def _compose_ears(
        self, canvas: Image.Image, layers: _ScaledTheme, expression: str, previous: str, age: float, time_s: float
    ) -> None:
        profile = self._blend_profile(
            EAR_ANIMATION_PROFILES[previous], EAR_ANIMATION_PROFILES[expression], self._spring_progress(age)
        )
        sway = math.sin(time_s * math.tau * profile.frequency) * profile.amplitude if profile.frequency else 0.0
        left_sway, right_sway = sway, (-sway if profile.alternate else sway)
        if profile.periodic_flick and time_s % 2.4 < 0.24:
            right_sway += math.sin(math.pi * (time_s % 2.4) / 0.24) * 6.0
        entry = 0.0
        if age < TRANSITION_SECONDS and profile.entry_bounce:
            entry = profile.entry_bounce * math.exp(-6.0 * age) * math.sin(18.0 * age)
        self._compose_ear(
            canvas, layers.left_ear, layers.manifest.left_ear, layers.scale,
            -(profile.left_angle + left_sway), profile.left_bend, profile.vertical_scale + entry, profile.tip_sink,
        )
        self._compose_ear(
            canvas, layers.right_ear, layers.manifest.right_ear, layers.scale,
            -(profile.right_angle + right_sway), profile.right_bend, profile.vertical_scale + entry, profile.tip_sink,
        )

    def _compose_ear(
        self, canvas: Image.Image, source: Image.Image, ear: EarLayerManifest, scale: float,
        angle: float, bend: float, vertical_scale: float, tip_sink: float,
    ) -> None:
        # Rotation is folded into the 4x6 mesh with zero displacement at the
        # pivot. The root cross-section therefore stays fixed instead of
        # rotating a shell-colored wedge away from the head.
        cache_key = (id(source), round(angle, 2), round(bend, 3), round(vertical_scale, 3), round(tip_sink, 3))
        prepared = self._ear_warp_cache.get(cache_key)
        if prepared is None:
            pad = max(8, round(max(source.size) * 0.42))
            image = Image.new("RGBA", (source.width + pad * 2, source.height + pad * 2), (0, 0, 0, 0))
            image.alpha_composite(source, (pad, pad))
            pivot = (pad + ear.pivot[0] * scale, pad + ear.pivot[1] * scale)
            if abs(vertical_scale - 1.0) > 0.001:
                inverse = 1.0 / max(0.65, vertical_scale)
                image = image.transform(
                    image.size, Image.Transform.AFFINE,
                    (1.0, 0.0, 0.0, 0.0, inverse, pivot[1] * (1.0 - inverse)),
                    resample=Image.Resampling.BICUBIC,
                )
            image = self._mesh_bend(image, pivot, angle, bend * ear.bend_direction, tip_sink, ear.mesh)
            prepared = (image, pad, pivot)
            if len(self._ear_warp_cache) > 256:
                self._ear_warp_cache.clear()
            self._ear_warp_cache[cache_key] = prepared
        image, pad, _ = prepared
        canvas.alpha_composite(image, (round(ear.box[0] * scale) - pad, round(ear.box[1] * scale) - pad))

    @staticmethod
    def _mesh_bend(
        image: Image.Image, pivot: tuple[float, float], angle: float, bend: float,
        tip_sink: float, mesh_size: tuple[int, int]
    ) -> Image.Image:
        columns, rows = mesh_size
        width, height = image.size
        reach = max(1.0, pivot[1] - height * 0.20)
        rotation_shift = -math.tan(math.radians(angle)) * reach * 0.78
        rotation_drop = abs(math.sin(math.radians(angle))) * reach * 0.10
        max_shift = bend * width * 0.28 + rotation_shift
        max_sink = tip_sink * height + rotation_drop

        def shift(y: float) -> tuple[float, float]:
            factor = max(0.0, min(1.0, (pivot[1] - y) / reach))
            return max_shift * factor * factor, max_sink * factor * factor

        mesh = []
        for row in range(rows):
            y0, y1 = round(row * height / rows), round((row + 1) * height / rows)
            sx0, sy0 = shift(y0)
            sx1, sy1 = shift(y1)
            for column in range(columns):
                x0, x1 = round(column * width / columns), round((column + 1) * width / columns)
                quad = (x0 - sx0, y0 - sy0, x0 - sx1, y1 - sy1, x1 - sx1, y1 - sy1, x1 - sx0, y0 - sy0)
                mesh.append(((x0, y0, x1, y1), quad))
        return image.transform(image.size, Image.Transform.MESH, mesh, resample=Image.Resampling.BICUBIC)

    @staticmethod
    def _line(draw: ImageDraw.ImageDraw, points: list[tuple[float, float]], fill: RGBA, width: int) -> None:
        draw.line(points, fill=fill, width=width, joint="curve")

    def _eye(
        self, draw: ImageDraw.ImageDraw, center: tuple[float, float], radius: float,
        accent: tuple[int, int, int], gaze: tuple[float, float], *, blink: bool = False, pupil_scale: float = 1.0,
    ) -> None:
        cx, cy = center
        stroke = max(2, round(radius * 0.17))
        if blink:
            self._line(draw, [(cx - radius, cy), (cx, cy + radius * 0.23), (cx + radius, cy)], (*accent, 255), stroke)
            return
        draw.ellipse((cx - radius, cy - radius * 1.08, cx + radius, cy + radius * 1.08), fill=(225, 248, 255, 255), outline=(*accent, 255), width=stroke)
        pupil = radius * 0.46 * pupil_scale
        px, py = cx + gaze[0], cy + gaze[1]
        draw.ellipse((px - pupil, py - pupil, px + pupil, py + pupil), fill=(18, 15, 48, 255))
        highlight = max(2, round(pupil * 0.34))
        draw.ellipse((px - pupil * 0.48, py - pupil * 0.58, px - pupil * 0.48 + highlight, py - pupil * 0.58 + highlight), fill=(255, 255, 255, 240))

    def _closed_eye(
        self, draw: ImageDraw.ImageDraw, center: tuple[float, float], radius: float, color: RGBA, width: int, *, down: bool = False
    ) -> None:
        cx, cy = center
        middle = cy + radius * 0.30 if down else cy - radius * 0.30
        edge = cy - radius * 0.18 if down else cy + radius * 0.18
        self._line(draw, [(cx - radius, edge), (cx, middle), (cx + radius, edge)], color, width)

    def _draw_expression(
        self, image: Image.Image, layers: _ScaledTheme, expression: str, gaze: tuple[float, float], time_s: float,
        face_offset: tuple[float, float] = (0.0, 0.0),
    ) -> None:
        draw = ImageDraw.Draw(image)
        scale = layers.scale
        offset_x, offset_y = layers.manifest.expression_offset
        safe_x0, safe_y0, safe_x1, safe_y1 = layers.manifest.face_safe_box
        x0 = (safe_x0 + offset_x) * scale + face_offset[0]
        y0 = (safe_y0 + offset_y) * scale + face_offset[1]
        x1 = (safe_x1 + offset_x) * scale + face_offset[0]
        y1 = (safe_y1 + offset_y) * scale + face_offset[1]
        width, height = x1 - x0, y1 - y0
        point: Callable[[float, float], tuple[float, float]] = lambda x, y: (x0 + width * x, y0 + height * y)
        accent = layers.manifest.accent
        bright, white, mouth = (*accent, 255), (238, 247, 255, 255), (255, 146, 191, 255)
        left, right = point(0.31, 0.40), point(0.69, 0.40)
        radius = min(width, height) * 0.145
        line_width = max(3, round(height * 0.033))
        blink = time_s % 4.6 < 0.13 and expression not in {"sleep", "smile", "unhappy", "tsundere", "sulking"}

        if expression == "sleep":
            self._closed_eye(draw, left, radius, bright, line_width, down=True)
            self._closed_eye(draw, right, radius, bright, line_width, down=True)
            self._line(draw, [point(0.44, 0.76), point(0.50, 0.80), point(0.56, 0.76)], mouth, line_width)
            self._draw_sleep_z(draw, point, height, time_s)
        elif expression == "goofy":
            self._closed_eye(draw, left, radius, bright, line_width)
            self._eye(draw, right, radius * 1.06, accent, gaze, blink=blink, pupil_scale=0.82)
            cx, cy = point(0.50, 0.76)
            draw.ellipse((cx - radius * 0.52, cy - radius * 0.42, cx + radius * 0.52, cy + radius * 0.50), fill=(18, 13, 45, 255), outline=mouth, width=max(2, line_width // 2))
            draw.rounded_rectangle((cx - radius * 0.26, cy + radius * 0.14, cx + radius * 0.34, cy + radius * 0.70), radius=max(2, round(radius * 0.18)), fill=(255, 93, 151, 255))
        elif expression == "surprised":
            self._eye(draw, left, radius * 1.08, accent, gaze, blink=blink, pupil_scale=0.74)
            self._eye(draw, right, radius * 1.08, accent, gaze, blink=blink, pupil_scale=0.74)
            cx, cy = point(0.50, 0.77)
            draw.ellipse((cx - radius * 0.36, cy - radius * 0.42, cx + radius * 0.36, cy + radius * 0.44), fill=(17, 12, 43, 255), outline=mouth, width=max(2, line_width // 2))
        elif expression == "confused":
            self._eye(draw, left, radius * 0.82, accent, gaze, blink=blink)
            self._eye(draw, right, radius * 1.07, accent, gaze, blink=blink, pupil_scale=0.82)
            self._line(draw, [point(0.21, 0.18), point(0.39, 0.14)], white, line_width)
            self._line(draw, [point(0.61, 0.14), point(0.79, 0.21)], white, line_width)
            self._line(draw, [point(0.43, 0.80), point(0.50, 0.74), point(0.58, 0.78)], mouth, line_width)
            draw.text(point(0.85, 0.11), "?", fill=(211, 231, 255, 235), font=self._font(max(12, round(height * 0.16))))
        elif expression == "smile":
            self._closed_eye(draw, left, radius, bright, line_width)
            self._closed_eye(draw, right, radius, bright, line_width)
            self._line(draw, [point(0.39, 0.73), point(0.50, 0.82), point(0.61, 0.73)], mouth, line_width)
        elif expression == "depressed":
            sad, down_gaze = (112, 181, 255), (gaze[0], abs(gaze[1]) + height * 0.018)
            self._eye(draw, left, radius * 0.88, sad, down_gaze, blink=blink)
            self._eye(draw, right, radius * 0.88, sad, down_gaze, blink=blink)
            self._line(draw, [point(0.22, 0.18), point(0.39, 0.24)], white, line_width)
            self._line(draw, [point(0.61, 0.24), point(0.78, 0.18)], white, line_width)
            draw.polygon([point(0.73, 0.56), point(0.70, 0.69), point(0.76, 0.69)], fill=(91, 190, 255, 225))
            self._line(draw, [point(0.40, 0.83), point(0.50, 0.73), point(0.60, 0.83)], mouth, line_width)
        elif expression == "angry":
            red = (255, 86, 93)
            self._eye(draw, left, radius * 0.94, red, gaze, blink=blink, pupil_scale=0.76)
            self._eye(draw, right, radius * 0.94, red, gaze, blink=blink, pupil_scale=0.76)
            self._line(draw, [point(0.20, 0.12), point(0.41, 0.24)], white, line_width)
            self._line(draw, [point(0.59, 0.24), point(0.80, 0.12)], white, line_width)
            self._line(draw, [point(0.40, 0.83), point(0.50, 0.73), point(0.60, 0.83)], (255, 116, 132, 255), line_width)
        elif expression == "unhappy":
            self._closed_eye(draw, left, radius, bright, line_width, down=True)
            self._closed_eye(draw, right, radius, bright, line_width, down=True)
            self._line(draw, [point(0.40, 0.82), point(0.50, 0.73), point(0.60, 0.82)], mouth, line_width)
        elif expression == "tsundere":
            self._closed_eye(draw, left, radius * 0.92, bright, line_width, down=True)
            self._eye(draw, right, radius * 0.90, accent, gaze, pupil_scale=0.78)
            self._blush_lines(draw, point, line_width)
            self._line(draw, [point(0.45, 0.78), point(0.55, 0.77)], mouth, line_width)
        elif expression == "sulking":
            self._closed_eye(draw, left, radius, bright, line_width, down=True)
            self._closed_eye(draw, right, radius, bright, line_width, down=True)
            self._blush_lines(draw, point, line_width)
            self._line(draw, [point(0.43, 0.78), point(0.57, 0.78)], mouth, line_width)
        else:
            self._eye(draw, left, radius, accent, gaze, blink=blink)
            self._eye(draw, right, radius, accent, gaze, blink=blink)

    def _blush_lines(
        self, draw: ImageDraw.ImageDraw, point: Callable[[float, float], tuple[float, float]], line_width: int
    ) -> None:
        for base in (0.13, 0.73):
            for offset in (0.0, 0.04, 0.08):
                self._line(draw, [point(base + offset, 0.65), point(base + offset + 0.03, 0.60)], (255, 108, 161, 220), max(2, line_width // 3))

    # 睡眠 Z 梯队动画：3 个 Z 循环接力，由小变大、沿右上对角线漂移、先淡入后淡出
    _Z_COUNT = 3
    _Z_PERIOD = 3.6            # 整列循环周期（秒）
    _Z_LIFE = 2.4              # 单 Z 存活时长（秒）
    _Z_FROM = (0.74, 0.18)     # 生成点（右眼角，face_safe_box 相对坐标）
    _Z_TO = (0.95, 0.00)       # 漂移终点（顶缘处自然淡出）

    def _draw_sleep_z(
        self, draw: ImageDraw.ImageDraw,
        point: Callable[[float, float], tuple[float, float]],
        height: float, time_s: float,
    ) -> None:
        base = height * 0.16
        for i in range(self._Z_COUNT):
            local = (time_s - i * (self._Z_PERIOD / self._Z_COUNT)) % self._Z_PERIOD
            if local >= self._Z_LIFE:
                continue
            p = local / self._Z_LIFE
            x = self._Z_FROM[0] + (self._Z_TO[0] - self._Z_FROM[0]) * p
            y = self._Z_FROM[1] + (self._Z_TO[1] - self._Z_FROM[1]) * p
            size = max(8, round(base * (0.5 + 0.65 * p)))
            if p < 0.25:
                alpha = 235 * (p / 0.25)
            elif p > 0.7:
                alpha = 235 * max(0.0, (1.0 - p) / 0.3)
            else:
                alpha = 235.0
            draw.text(point(x, y), "Z", fill=(197, 218, 255, round(alpha)),
                      font=self._font(size))

    @staticmethod
    def _font(size: int) -> ImageFont.ImageFont:
        font = _FONT_CACHE.get(size)
        if font is None:
            for candidate in (Path("C:/Windows/Fonts/segoeui.ttf"), Path("C:/Windows/Fonts/arial.ttf")):
                if candidate.exists():
                    try:
                        font = ImageFont.truetype(str(candidate), size=size)
                        break
                    except OSError:
                        pass
            if font is None:
                font = ImageFont.load_default()
            if len(_FONT_CACHE) > 64:
                _FONT_CACHE.clear()
            _FONT_CACHE[size] = font
        return font
