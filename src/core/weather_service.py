"""Open-Meteo-only real-time service used by single-turn F7 commands."""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.conversation import ToolResult
from utils.paths import ensure_dir
from core.realtime_tools import RealtimeToolService


class _MemoryToolCache:
    """Memory weather cache with a disk-backed seven-day geocode subset."""

    def __init__(self, persistent_path: Optional[Path] = None):
        self._lock = threading.RLock()
        self._values = {}
        self._persistent_path = Path(persistent_path) if persistent_path else None
        self._load_persistent()

    def _load_persistent(self) -> None:
        if not self._persistent_path or not self._persistent_path.is_file():
            return
        try:
            payload = json.loads(
                self._persistent_path.read_text(encoding="utf-8"))
            now = time.time()
            for key, item in (payload.get("entries") or {}).items():
                expires = float(item.get("expires") or 0)
                if expires <= now or not str(key).startswith("geocode:"):
                    continue
                self._values[str(key)] = (
                    expires,
                    ToolResult(
                        "geocode", str(item.get("content") or ""),
                        retrieved_at=float(item.get("retrieved_at") or 0),
                    ),
                )
        except (OSError, ValueError, TypeError):
            self._values = {}

    def _persist_geocodes(self) -> None:
        if not self._persistent_path:
            return
        now = time.time()
        entries = {}
        for key, (expires, result) in self._values.items():
            if (str(key).startswith("geocode:") and expires > now
                    and result.content):
                entries[str(key)] = {
                    "expires": expires,
                    "content": result.content,
                    "retrieved_at": result.retrieved_at,
                }
        payload = {"version": 1, "entries": entries}
        self._persistent_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._persistent_path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self._persistent_path)

    def cache_get(self, key):
        with self._lock:
            value = self._values.get(key)
            if not value or value[0] <= time.time():
                removed = self._values.pop(key, None)
                if removed and str(key).startswith("geocode:"):
                    try:
                        self._persist_geocodes()
                    except OSError:
                        pass
                return None
            return value[1]

    def cache_put(self, key, result, ttl_seconds):
        with self._lock:
            self._values[key] = (
                time.time() + max(1, int(ttl_seconds)), result)
            if str(key).startswith("geocode:"):
                try:
                    self._persist_geocodes()
                except OSError:
                    pass

@dataclass(frozen=True)
class WeatherPreparation:
    handled: bool = False
    result: Optional[ToolResult] = None


_INDOOR = r"(?:室内|房间里?|屋里|屋内)(?:的)?(?:温湿度|温度|气温|天气|多少度|几度|冷不冷|热不热|冷吗|热吗)"
_OUTDOOR = r"(?:室外|户外|外面)(?:的)?"
_COLD = r"冷不冷|热不热|冷吗|热吗|冷不|热不"
_META = re.compile(r"^(?:不要|别|先不|如果|假如|比如|例如|翻译|整理|复述|解释|朗读|写|记录|提醒我|打开|下载|播放|搜索文件|找文件|怎么|如何)")
INDOOR_UNAVAILABLE = "没有连接室内温度传感器，我读不到室内实测温度。室外气温不能当作室温。"


def steward_weather_request(value):
    text = re.sub(r"\s+", "", str(value or "").strip(" 、,，。!?？！"))
    clean = WeatherService._LEADING_REQUEST_RE.sub("", text)
    if not clean or _META.match(clean) or re.search(r"是什么意思|怎么测|怎么计算|自定义|文件|文档|表格|日报|教程|天气(?:应用|软件)|这句话", clean):
        return None
    indoor = bool(re.search(_INDOOR, clean))
    outdoor = bool(re.search(_OUTDOOR, clean))
    if indoor and not outdoor:
        return "indoor", ""
    kind = "mixed" if indoor else "weather"
    if indoor:
        clean = re.sub(_INDOOR + r"(?:怎么样|是多少)?(?:或者|或|和|以及|、|，|,)?", "", clean)
        clean = re.sub(r"(?:或者|或|和|以及|、|，|,)$", "", clean)
    if re.search(_COLD, clean):
        clean = re.sub(_COLD, "气温", re.sub(_OUTDOOR, "", clean))
        return ("mixed" if indoor else "cold"), clean
    if outdoor and re.search(r"温度|气温|度数|多少度|几度", clean):
        clean = re.sub(r"(?<!体感)温度|度数|多少度|几度", "气温", re.sub(_OUTDOOR, "", clean))
        clean = re.sub(r"(?:怎么样|如何|是多少|多少|呢|啊)$", "", clean)
        return ("mixed" if indoor else "temperature"), clean
    if re.fullmatch(r"(?:(?:今天|现在|目前|此刻|明天|后天)(?:多少度|几度|温度怎么样|温度多少)|温度怎么样|温度多少)", clean):
        return "temperature", re.sub(r"多少度|几度|温度怎么样|温度多少", "气温", clean)
    if WeatherService.is_weather_query(clean):
        return kind, re.sub(r"(?:怎么样|如何|是多少|多少|呢|啊)$", "", re.sub(_OUTDOOR, "", clean))
    return None


def summarize_outdoor_temperature(content, query, *, cold=False):
    city = re.search(r"地点=([^；\n]+)", content)
    city = (city[1].split(", ")[-1] if city else "当地")
    current = re.search(r"温度：当前(-?\d+(?:\.\d+)?)℃(?:，体感(-?\d+(?:\.\d+)?)℃)?", content)
    bounds = re.search(r"(今天|明天|后天)范围=(-?\d+(?:\.\d+)?)℃~(-?\d+(?:\.\d+)?)℃", content)
    stamp = re.search(r"观测时间=[0-9-]+T(\d\d:\d\d)", content)
    if not current and not bounds:
        return content  # Keep existing factual output instead of manufacturing a number.
    if ("明天" in query or "后天" in query) or not current:
        return f"{city}{bounds[1]}室外预计 {bounds[2]}～{bounds[3]}℃。" if bounds else content
    feels = current[2]
    note = f"{city}{' ' + stamp[1] if stamp else ''}室外 {current[1]}℃"
    if feels is not None:
        note += f"，体感 {feels}℃"
    if bounds:
        note += f"；今天 {bounds[2]}～{bounds[3]}℃"
    if cold:
        perceived = float(feels or current[1])
        note += "。按这个温度，室外" + ("较冷" if perceived < 12 else "偏凉" if perceived < 20 else "不算冷")
    return note + "。"


class WeatherService:
    WEATHER_KEYWORDS = RealtimeToolService.WEATHER_KEYWORDS
    UNSUPPORTED_REALTIME_KEYWORDS = (
        "联网搜索", "网上搜", "最新新闻", "实时新闻", "热点", "热搜",
        "实时政策", "最新政策", "比赛结果", "实时股价", "当前排名",
    )
    # 最长、最具体的天气短语必须排在前面，否则“会不会下雨”会被截错。
    _WEATHER_MARKER_RE = re.compile(
        r"(?:会不会下雨|会不会有雨|有没有雨|是否下雨|是否有雨|"
        r"天气预报|天气|体感温度|气温|温度|空气质量|AQI|"
        r"有雨|会下雨|下雨|降雨|风力|预报)",
        re.IGNORECASE,
    )
    _LEADING_REQUEST_RE = re.compile(
        r"^(?:(?:请问一下|请问|麻烦帮我|麻烦|请帮我|帮我|帮忙|"
        r"搜索一下|搜一下|搜索|查询一下|查一下|查询|查查|查|"
        r"获取一下|获取|了解一下|了解|看一下|看看|看下|"
        r"告诉我|给我查一下|给我查查|给我查|我想知道|我想了解|"
        r"能不能帮我|可以帮我|请|一下)+)",
    )
    _LEADING_TIME_RE = re.compile(
        r"^(?:(?:今天|明天|后天|现在|当前|实时|最近|近期|这几天|未来"
        r"(?:一周|七天|几天)?)+)",
    )
    _TRAILING_CONTEXT_RE = re.compile(
        r"(?:(?:今天|明天|后天|现在|当前|实时|最近|近期|这几天|"
        r"未来(?:一周|七天|几天)?|当地|本地|目前|此刻|的)+)$",
    )
    _POST_MARKER_LOCATION_RE = re.compile(
        r"^(?:天气|气温|温度|降雨|空气质量|AQI|预报)"
        r"(?:预报|情况|状况)?(?:在|查询|查|是)?"
        r"(?P<location>[\u4e00-\u9fffA-Za-z·]{2,32})",
        re.IGNORECASE,
    )
    def __init__(self, cache_path: Optional[Path] = None):
        cache_path = cache_path or (ensure_dir("config") / "weather_geocode_cache.json")
        self._cache = _MemoryToolCache(cache_path)
        self._service = RealtimeToolService(
            self._cache,
            {"realtime_tools_enabled": True, "weather_provider": "open_meteo"},
        )

    @classmethod
    def is_weather_query(cls, query: str) -> bool:
        lowered = (query or "").lower()
        return any(value.lower() in lowered for value in cls.WEATHER_KEYWORDS)

    @classmethod
    def is_unsupported_realtime_query(cls, query: str) -> bool:
        lowered = (query or "").lower()
        return any(value.lower() in lowered for value in cls.UNSUPPORTED_REALTIME_KEYWORDS)

    @classmethod
    def extract_location(cls, query: str) -> str:
        compact = re.sub(r"[\s，,；;：:]+", "", (query or "").strip())
        compact = re.sub(r"[。！？?!]+$", "", compact)
        if not compact:
            return ""

        # 兼容“天气查询宿州”一类关键词在前的说法。
        post = cls._POST_MARKER_LOCATION_RE.match(compact)
        if post:
            value = cls._clean_location_candidate(post.group("location"))
            if value:
                return value

        marker = cls._WEATHER_MARKER_RE.search(compact)
        if marker:
            value = cls._clean_location_candidate(compact[:marker.start()])
            if value:
                return value

        # 保留旧路由作为非常规句式的最后兼容层，但仍清除口语前后缀。
        return cls._clean_location_candidate(cls._service_location(compact))

    @classmethod
    def _clean_location_candidate(cls, value: str) -> str:
        value = re.sub(r"[\s，,。！？?!；;：:]+", "", value or "")
        previous = None
        while value and value != previous:
            previous = value
            value = cls._LEADING_REQUEST_RE.sub("", value)
            value = cls._LEADING_TIME_RE.sub("", value)
            value = cls._TRAILING_CONTEXT_RE.sub("", value)
        if value in {"今天", "明天", "后天", "现在", "当前", "实时", "当地", "本地"}:
            return ""
        value = re.sub(r"(?:怎么样|如何|是多少|多少|的情况|的状况)$", "", value)
        if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{2,32}", value or ""):
            return ""
        return value

    _service_location = staticmethod(RealtimeToolService._extract_location)

    def prepare(self, query: str, default_city: str = "",
                cancel_check: Optional[Callable[[], bool]] = None, *, location_context=None) -> WeatherPreparation:
        if _META.match(self._LEADING_REQUEST_RE.sub("", (query or "").strip())) or not self.is_weather_query(query):
            return WeatherPreparation()
        if re.search(_INDOOR, query) and not re.search(_OUTDOOR, query):
            return WeatherPreparation(True, ToolResult("weather", INDOOR_UNAVAILABLE, retrieved_at=time.time()))
        location = self.extract_location(query) or (default_city or "").strip()
        if not location and location_context is not None:
            try:
                lat, lon = float(location_context.latitude), float(location_context.longitude)
                if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
                    label = str(location_context.label or "当前位置")[:40]
                    point = {"name": label, "latitude": round(lat, 2), "longitude": round(lon, 2)}
                    key = f"weather:authorized-location:{point['latitude']}:{point['longitude']}:{query}"
                    result = self._cache.cache_get(key)
                    if result is None:
                        result = self._service._open_meteo(label, query, cancel_check, place_hint=point)
                        if result.content and not result.error:
                            self._cache.cache_put(key, result, 300)
                    return WeatherPreparation(True, result)
            except (AttributeError, TypeError, ValueError):
                pass
        if not location:
            return WeatherPreparation(True, ToolResult(
                "weather", "请说明要查询的城市，或在「快捷资料」中设置默认城市。Windows 的国家/地区设置不能确定城市。",
                retrieved_at=time.time(), error="missing_location"))
        result = self._service._weather(location, query, cancel_check)
        return WeatherPreparation(True, result)

    @staticmethod
    def ensure_complete_response(model_text: str, tool_content: str) -> str:
        """Never allow a weather model summary to collapse into temperature only."""
        answer = (model_text or "").strip()
        data = (tool_content or "").strip()
        if not data:
            return answer
        has_temperature_range = bool(re.search(
            r"(?:-?\d+(?:\.\d+)?\s*℃?\s*[~～至到-]\s*-?\d+(?:\.\d+)?\s*℃|"
            r"(?:最低|低温).{0,16}(?:最高|高温)|(?:最高|高温).{0,16}(?:最低|低温))",
            answer))
        has_rain_detail = (
            any(word in answer for word in ("降雨", "降水", "雨", "雪"))
            and any(word in answer for word in ("概率", "%"))
            and any(word in answer for word in ("时段", "点", "暂无明显降雨")))
        has_wind_detail = (
            any(word in answer for word in ("风速", "风况", "阵风", "风力"))
            and any(word in answer for word in ("变化", "最高", "最大", "~", "至")))
        if has_temperature_range and has_rain_detail and has_wind_detail:
            return answer
        return data

    def close(self) -> None:
        self._service.close()
