"""Provider-neutral real-time routing for F7 weather and web queries."""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import quote, urlparse

import requests

from core.abort_watch import AbortedByUser, call_with_cancel
from core.conversation import (ConfirmedMemory, ConversationStore, ToolResult,
                               ToolSource)


@dataclass(frozen=True)
class ToolDecision:
    kind: str = "none"
    query: str = ""
    location: str = ""


@dataclass(frozen=True)
class ToolPreparation:
    result: Optional[ToolResult] = None
    native_search: str = ""


class RealtimeToolService:
    """Fast local intent gate plus deterministic weather/search adapters."""

    CONNECT_TIMEOUT = 3
    READ_TIMEOUT = 8
    _NOMINATIM_LOCK = threading.Lock()
    _NOMINATIM_LAST_CALL = 0.0
    _CHINA_PROVINCES = (
        "北京市", "天津市", "上海市", "重庆市", "河北省", "山西省", "辽宁省", "吉林省",
        "黑龙江省", "江苏省", "浙江省", "安徽省", "福建省", "江西省", "山东省", "河南省",
        "湖北省", "湖南省", "广东省", "海南省", "四川省", "贵州省", "云南省", "陕西省",
        "甘肃省", "青海省", "台湾省", "内蒙古自治区", "广西壮族自治区", "西藏自治区",
        "宁夏回族自治区", "新疆维吾尔自治区", "香港特别行政区", "澳门特别行政区",
    )
    WEATHER_KEYWORDS = (
        "天气", "气温", "体感温度", "下雨", "降雨", "有雨", "雨吗", "风力", "空气质量", "AQI", "预报",
    )
    WEB_KEYWORDS = (
        "联网搜索", "网上搜", "最新", "当前", "实时", "新闻", "热点", "热搜",
        "政策", "比赛结果", "股价", "汇率", "现任", "排名", "榜单",
    )
    _LOCATION_PATTERNS = (
        re.compile(r"([\u4e00-\u9fffA-Za-z·]{2,24}?)(?:今天|明天|后天|未来)?(?:的)?(?:天气|气温|降雨|空气质量|AQI)"),
        re.compile(r"(?:天气|气温|降雨|空气质量|AQI)(?:预报)?(?:在|查询)\s*([\u4e00-\u9fffA-Za-z·]{2,24})"),
    )

    def __init__(self, store: ConversationStore, config: dict,
                 session: Optional[requests.Session] = None):
        self.store = store
        self.config = dict(config)
        self._session = session or requests.Session()
        self._session.headers.update({"User-Agent": "VoxAI/1.3.2"})

    @staticmethod
    def _cancelled(cancel_check: Optional[Callable[[], bool]]) -> bool:
        return bool(cancel_check and cancel_check())

    def route(self, query: str, memories=()) -> ToolDecision:
        query = (query or "").strip()
        lowered = query.lower()
        if any(keyword.lower() in lowered for keyword in self.WEATHER_KEYWORDS):
            location = self._extract_location(query) or self._location_from_memories(memories)
            return ToolDecision("weather", query, location)
        if any(keyword.lower() in lowered for keyword in self.WEB_KEYWORDS):
            return ToolDecision("web_search", query, "")
        return ToolDecision()

    @classmethod
    def _extract_location(cls, query: str) -> str:
        for pattern in cls._LOCATION_PATTERNS:
            match = pattern.search(query)
            if not match:
                continue
            value = match.group(1).strip()
            value = re.sub(
                r"^(?:(?:请问|请|麻烦|帮我|帮忙|查一下|查询一下|查|查询|看一下|看看|告诉我))+",
                "", value)
            # 行政区后缀是中国地理编码的重要组成，不能删除“市/县/区”。
            if value in {"今天", "明天", "后天", "未来", "当前", "现在", "实时"}:
                continue
            if 2 <= len(value) <= 24:
                return value
        return ""

    @staticmethod
    def _location_from_memories(memories) -> str:
        for memory in memories:
            if isinstance(memory, ConfirmedMemory) and memory.category == "location":
                value = re.sub(r"^(?:我现在在|我住在|我在)", "", memory.content).strip()
                return value[:32]
        return ""

    def prepare(self, query: str, provider_key: str, provider_entry: dict,
                memories=(), cancel_check: Optional[Callable[[], bool]] = None) -> ToolPreparation:
        if not self.config.get("realtime_tools_enabled", True):
            return ToolPreparation()
        decision = self.route(query, memories)
        if decision.kind == "none":
            return ToolPreparation()
        if decision.kind == "weather":
            if not decision.location:
                return ToolPreparation(result=ToolResult(
                    tool_name="weather", retrieved_at=time.time(),
                    content="用户没有提供城市，且未确认过默认城市。请用户说明要查询的城市。",
                    error="missing_location",
                ))
            try:
                result = call_with_cancel(
                    lambda: self._weather(decision.location, query, cancel_check),
                    cancel_check)
            except AbortedByUser:
                result = ToolResult("weather", "", retrieved_at=time.time(), error="cancelled")
            return ToolPreparation(result=result)
        return self._prepare_search(query, provider_key, provider_entry, cancel_check)

    def _cached_place(self, provider: str, location: str):
        cached = self.store.cache_get(
            f"geocode:{provider}:{ConversationStore.normalize(location)}")
        if not cached or not cached.content:
            return None
        try:
            return json.loads(cached.content)
        except (TypeError, ValueError):
            return None

    def _cache_place(self, provider: str, location: str, value: dict) -> None:
        self.store.cache_put(
            f"geocode:{provider}:{ConversationStore.normalize(location)}",
            ToolResult("geocode", json.dumps(value, ensure_ascii=False), retrieved_at=time.time()),
            7 * 86400,
        )

    def _weather(self, location: str, query: str,
                 cancel_check: Optional[Callable[[], bool]]) -> ToolResult:
        provider = (self.config.get("weather_provider", "auto") or "auto").lower()
        qweather_key = (self.config.get("qweather_api_key", "") or "").strip()
        qweather_host = (self.config.get("qweather_api_host", "") or "").strip()
        use_qweather = provider == "qweather" or (provider == "auto" and qweather_key and qweather_host)
        cache_key = f"weather:{'qweather' if use_qweather else 'open_meteo'}:{location}:{query}"
        cached = self.store.cache_get(cache_key)
        if cached:
            return cached
        if self._cancelled(cancel_check):
            return ToolResult("weather", "", retrieved_at=time.time(), error="cancelled")
        result = (self._qweather(location, query, qweather_host, qweather_key, cancel_check)
                  if use_qweather else self._open_meteo(location, query, cancel_check))
        if result.content and not result.error:
            self.store.cache_put(cache_key, result, 300 if "未来" not in query and "预报" not in query else 900)
        return result

    @staticmethod
    def _safe_api_url(url: str, allowed_hosts) -> bool:
        try:
            parsed = urlparse(url)
            return parsed.scheme == "https" and parsed.hostname in set(allowed_hosts)
        except Exception:
            return False

    def _qweather(self, location: str, query: str, host: str, api_key: str,
                  cancel_check: Optional[Callable[[], bool]]) -> ToolResult:
        retrieved = time.time()
        host = host.removeprefix("https://").strip().strip("/")
        qweather_host = (
            host in {"devapi.qweather.com", "geoapi.qweather.com"}
            or host.endswith(".qweatherapi.com"))
        if (not host or not api_key or not re.fullmatch(r"[A-Za-z0-9.-]+", host)
                or not qweather_host):
            return ToolResult("weather", "", retrieved_at=retrieved,
                              error="和风天气 API Host 或密钥未配置完整，或 Host 不是和风官方域名。")
        headers = {"X-QW-Api-Key": api_key}
        try:
            city = self._cached_place("qweather", location)
            if not city:
                geo_url = f"https://{host}/geo/v2/city/lookup?location={quote(location)}&number=1&lang=zh"
                geo = self._session.get(geo_url, headers=headers,
                                        timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT))
                geo.raise_for_status()
                locations = geo.json().get("location") or []
                if not locations:
                    return ToolResult("weather", "", retrieved_at=retrieved,
                                      error=f"未找到城市：{location}")
                city = locations[0]
                self._cache_place("qweather", location, city)
            location_id = city.get("id", "")
            if self._cancelled(cancel_check):
                return ToolResult("weather", "", retrieved_at=retrieved, error="cancelled")
            forecast = any(word in query for word in ("明天", "后天", "未来", "预报"))
            path = "/v7/weather/3d" if forecast else "/v7/weather/now"
            weather_url = f"https://{host}{path}?location={quote(location_id)}&lang=zh"
            response = self._session.get(weather_url, headers=headers,
                                         timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT))
            response.raise_for_status()
            data = response.json()
            if data.get("code") != "200":
                return ToolResult("weather", "", retrieved_at=retrieved,
                                  error=f"和风天气返回错误：{data.get('code', '未知')}")
            place = "".join(filter(None, (city.get("adm1", ""), city.get("adm2", ""), city.get("name", ""))))
            if forecast:
                rows = []
                for day in (data.get("daily") or [])[:3]:
                    rows.append(
                        f"{day.get('fxDate')}: {day.get('textDay')}, "
                        f"{day.get('tempMin')}℃~{day.get('tempMax')}℃, "
                        f"降水 {day.get('precip', '0')}mm, {day.get('windDirDay', '')}{day.get('windScaleDay', '')}级"
                    )
                content = f"和风天气预报；地点={place}；更新={data.get('updateTime', '')}\n" + "\n".join(rows)
            else:
                now = data.get("now") or {}
                content = (
                    f"和风实况天气；地点={place}；观测时间={now.get('obsTime', '')}；"
                    f"天气={now.get('text', '')}；温度={now.get('temp', '')}℃；"
                    f"体感={now.get('feelsLike', '')}℃；湿度={now.get('humidity', '')}%；"
                    f"风向={now.get('windDir', '')}；风力={now.get('windScale', '')}级；"
                    f"降水={now.get('precip', '')}mm；能见度={now.get('vis', '')}km"
                )
            if any(word.lower() in query.lower() for word in ("空气质量", "aqi")):
                air_url = f"https://{host}/v7/air/now?location={quote(location_id)}&lang=zh"
                air_response = self._session.get(
                    air_url, headers=headers,
                    timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT))
                air_response.raise_for_status()
                air = air_response.json()
                if air.get("code") == "200":
                    now_air = air.get("now") or {}
                    content += (
                        f"；空气质量={now_air.get('category', '')}；AQI={now_air.get('aqi', '')}；"
                        f"PM2.5={now_air.get('pm2p5', '')}μg/m³；PM10={now_air.get('pm10', '')}μg/m³")
            source_url = data.get("fxLink") or "https://www.qweather.com/"
            sources = (ToolSource(
                "和风天气", source_url, published_at=data.get("updateTime", ""),
                provider="qweather", retrieved_at=retrieved),)
            return ToolResult("weather", content, sources, retrieved)
        except requests.RequestException as exc:
            return ToolResult("weather", "", retrieved_at=retrieved,
                              error=f"和风天气请求失败：{exc}")
        except (ValueError, KeyError, TypeError) as exc:
            return ToolResult("weather", "", retrieved_at=retrieved,
                              error=f"和风天气数据异常：{exc}")

    @staticmethod
    def _open_meteo_location_variants(location: str) -> tuple[str, ...]:
        """生成少量中国行政区变体；原名始终优先且不再破坏后缀。"""
        location = re.sub(r"[，,。！？?\s]+$", "", (location or "").strip())
        if not location:
            return ()
        variants = [location]
        if re.search(r"[\u4e00-\u9fff]", location):
            if location.endswith(("市", "县", "区")):
                base = location[:-1].strip()
                if base:
                    variants.append(base)
            else:
                variants.extend((location + "市", location + "县"))
        return tuple(dict.fromkeys(value for value in variants if value))

    @staticmethod
    def _place_name_stem(value: str) -> str:
        value = re.sub(r"[\s，,。·]+", "", (value or "").strip())
        return re.sub(r"(?:特别行政区|壮族自治区|维吾尔自治区|回族自治区|自治区|自治州|自治县|地区|盟|市|县|区|旗)$", "", value)

    @classmethod
    def _best_china_place(cls, location: str, rows) -> Optional[dict]:
        target = cls._place_name_stem(location)
        city_part, state_part = cls._split_china_admin_location(location)
        city_target = cls._place_name_stem(city_part) or target
        state_target = cls._place_name_stem(state_part)
        municipalities = {"北京", "上海", "天津", "重庆"}
        normalized_rows = [row for row in (rows or []) if isinstance(row, dict)]
        if target in municipalities:
            normalized_rows = [
                row for row in normalized_rows
                if cls._place_name_stem(str(
                    row.get("admin1") or (row.get("address") or {}).get("state") or ""
                )) == target
            ]
            if not normalized_rows:
                return None
        if target not in municipalities and not state_part:
            high_level_rows = []
            for row in normalized_rows:
                address = row.get("address") or {}
                admin1_stem = cls._place_name_stem(str(
                    row.get("admin1") or address.get("state") or ""))
                admin2_stem = cls._place_name_stem(str(
                    row.get("admin2") or address.get("county")
                    or address.get("city") or address.get("municipality") or ""))
                feature = str(row.get("feature_code") or "").upper()
                if (admin1_stem == city_target or admin2_stem == city_target
                        or feature in {"PPLC", "PPLA", "PPLA2", "PPLA3"}):
                    high_level_rows.append(row)
            if high_level_rows:
                normalized_rows = high_level_rows
            elif any(row.get("feature_code") for row in normalized_rows):
                # Open-Meteo 只返回 PPLA4/PPL 时通常是外地同名乡镇。
                return None
        candidates = []
        for index, row in enumerate(normalized_rows):
            address = row.get("address") or {}
            name = str(row.get("name") or "")
            stem = cls._place_name_stem(name)
            admin1 = str(row.get("admin1") or address.get("state") or "")
            admin2 = str(row.get("admin2") or address.get("county")
                         or address.get("city") or address.get("municipality") or "")
            state_stem = cls._place_name_stem(admin1)
            admin2_stem = cls._place_name_stem(admin2)
            display = re.sub(r"[\s，,。·]+", "", str(
                row.get("display_name") or row.get("_display_name") or ""))
            country_code = str(
                row.get("country_code") or address.get("country_code") or "").lower()
            country = str(row.get("country") or address.get("country") or "")
            china = int(country_code in {"cn", "chn"} or country in {"中国", "China"})
            exact = int(bool(city_target and stem == city_target))
            admin_exact = int(bool(city_target and admin2_stem == city_target))
            state_match = int(not state_target or state_stem == state_target)
            full_match = int(bool(location and re.sub(
                r"[\s，,。·]+", "", location) in display))
            contains = int(bool(city_target and (
                city_target in stem or stem in city_target
                or city_target in admin2_stem or admin2_stem in city_target)))
            address_type = str(
                row.get("addresstype") or row.get("feature_code") or "").lower()
            administrative = int(address_type in {
                "city", "county", "state", "municipality", "town", "village",
                "ppla", "ppla2", "ppla3", "ppla4", "ppl",
            })
            importance = float(row.get("importance") or row.get("population") or 0.0)
            candidates.append(((
                state_match, exact, admin_exact, full_match, china,
                contains, administrative, importance, -index,
            ), row))
        return max(candidates, default=(None, None), key=lambda item: item[0])[1]
    @classmethod
    def _split_china_admin_location(cls, location: str) -> tuple[str, str]:
        compact = re.sub(r"\s+", "", location or "")
        for full_name in sorted(cls._CHINA_PROVINCES, key=len, reverse=True):
            short_name = re.sub(r"(?:特别行政区|壮族自治区|维吾尔自治区|回族自治区|自治区|省|市)$", "", full_name)
            for prefix in (full_name, short_name):
                if prefix and compact.startswith(prefix) and len(compact) > len(prefix):
                    return compact[len(prefix):], full_name
        return compact, ""

    def _nominatim_china_place(self, location: str,
                                cancel_check: Optional[Callable[[], bool]]) -> Optional[dict]:
        """Open-Meteo 地名库缺失时的单次中国行政区后备查询。"""
        if not re.search(r"[\u4e00-\u9fff]", location or ""):
            return None
        city, state = self._split_china_admin_location(location)
        params = {
            "q": ", ".join(filter(None, (city, state, "中国"))),
            "countrycodes": "cn", "format": "jsonv2", "limit": 8, "addressdetails": 1,
            "accept-language": "zh-CN",
        }
        with self._NOMINATIM_LOCK:
            wait_until = self._NOMINATIM_LAST_CALL + 1.05
            while time.monotonic() < wait_until:
                if self._cancelled(cancel_check):
                    return None
                time.sleep(min(0.05, wait_until - time.monotonic()))
            type(self)._NOMINATIM_LAST_CALL = time.monotonic()
            response = self._session.get(
                "https://nominatim.openstreetmap.org/search",
                params=params,
                headers={"User-Agent": "VoxAI-Desktop/1.3.2 (weather geocoder)"},
                timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
            )
            response.raise_for_status()
        rows = response.json() or []
        row = self._best_china_place(location, rows)
        if not row:
            return None
        address = row.get("address") or {}
        try:
            latitude, longitude = float(row["lat"]), float(row["lon"])
        except (KeyError, TypeError, ValueError):
            return None
        return {
            "latitude": latitude, "longitude": longitude,
            "country": address.get("country") or "中国",
            "admin1": address.get("state") or state,
            "admin2": address.get("county") or address.get("city") or "",
            "name": row.get("name") or city or location,
            "_geocoder": "nominatim",
            "_display_name": row.get("display_name") or "",
        }

    def _resolve_open_meteo_place(self, location: str,
                                  cancel_check: Optional[Callable[[], bool]]) -> Optional[dict]:
        cached = self._cached_place("open_meteo", location)
        if cached:
            return cached
        geo_url = "https://geocoding-api.open-meteo.com/v1/search"
        variants = self._open_meteo_location_variants(location)

        # 中文行政区优先使用通用地址查询。Open-Meteo 对县区覆盖不完整，
        # 且“长沙/北京”等名称可能返回外省同名乡镇。
        try:
            place = self._nominatim_china_place(location, cancel_check)
        except requests.RequestException:
            place = None
        if place:
            self._cache_place("open_meteo", location, place)
            return place

        # Nominatim 临时不可用或非中文地名时，按原名、市、县逐级降级。
        for variant in variants:
            if self._cancelled(cancel_check):
                return None
            response = self._session.get(
                geo_url,
                params={"name": variant, "count": 10, "language": "zh", "format": "json"},
                timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
            )
            response.raise_for_status()
            place = self._best_china_place(
                location, response.json().get("results") or [])
            if place:
                place = dict(place)
                place["_geocoder"] = "open_meteo"
                self._cache_place("open_meteo", location, place)
                return place
        return None
    @staticmethod
    def _weather_value(values, index, default=""):
        try:
            value = values[index]
            return default if value is None else value
        except (IndexError, KeyError, TypeError):
            return default

    @staticmethod
    def _weather_number(value, default=0.0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _wmo_weather_text(code) -> str:
        try:
            code = int(code)
        except (TypeError, ValueError):
            return "天气状况未知"
        if code == 0:
            return "晴"
        if code in (1, 2):
            return "晴间多云"
        if code == 3:
            return "阴"
        if code in (45, 48):
            return "有雾"
        if code in (51, 53, 55, 56, 57):
            return "毛毛雨"
        if code in (61, 63, 65, 66, 67):
            return {61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨"}.get(code, "雨")
        if code in (71, 73, 75, 77, 85, 86):
            return "小雪" if code in (71, 77, 85) else "中到大雪"
        if code in (80, 81, 82):
            return {80: "阵雨", 81: "较强阵雨", 82: "强阵雨"}[code]
        if code in (95, 96, 99):
            return "雷阵雨" if code == 95 else "雷暴伴冰雹"
        return f"天气代码{code}"

    @staticmethod
    def _wind_direction_text(degrees) -> str:
        try:
            value = float(degrees) % 360.0
        except (TypeError, ValueError):
            return "风向不详"
        names = ("北风", "东北风", "东风", "东南风", "南风", "西南风", "西风", "西北风")
        return names[int((value + 22.5) // 45) % 8]

    @staticmethod
    def _rain_intensity(peak_mm: float, snowfall_cm: float = 0.0) -> str:
        if snowfall_cm > 0.05:
            if snowfall_cm < 0.5:
                return "小雪"
            if snowfall_cm < 1.5:
                return "中雪"
            return "大雪"
        if peak_mm < 0.05:
            return "无明显降雨"
        if peak_mm < 0.5:
            return "零星小雨或毛毛雨"
        if peak_mm < 2.5:
            return "小雨"
        if peak_mm < 8.0:
            return "中雨"
        if peak_mm < 16.0:
            return "大雨"
        if peak_mm < 40.0:
            return "暴雨"
        return "强降雨"

    @classmethod
    def _hourly_weather_summary(cls, hourly: dict, target_date: str, start_time: str = "") -> dict:
        times = hourly.get("time") or []
        indexes = [i for i, value in enumerate(times) if str(value).startswith(target_date)]
        # For today, keep the current hour and future hours. Past rain periods are
        # not useful when the user asks whether it will rain from now on.
        if start_time and str(start_time).startswith(target_date):
            current_hour = str(start_time)[:13] + ":00"
            indexes = [i for i in indexes if str(times[i]) >= current_hour]
        if not indexes:
            return {}
        probabilities = hourly.get("precipitation_probability") or []
        precipitation = hourly.get("precipitation") or []
        rain = hourly.get("rain") or []
        showers = hourly.get("showers") or []
        snowfall = hourly.get("snowfall") or []
        winds = hourly.get("wind_speed_10m") or []
        gusts = hourly.get("wind_gusts_10m") or []
        directions = hourly.get("wind_direction_10m") or []

        active = []
        for i in indexes:
            amount = max(cls._weather_number(cls._weather_value(precipitation, i)),
                         cls._weather_number(cls._weather_value(rain, i))
                         + cls._weather_number(cls._weather_value(showers, i)))
            probability = cls._weather_number(cls._weather_value(probabilities, i))
            snow = cls._weather_number(cls._weather_value(snowfall, i))
            if amount >= 0.05 or snow >= 0.05 or probability >= 30:
                active.append(i)

        windows = []
        if active:
            start = previous = active[0]
            for index in active[1:] + [None]:
                if index is not None and index == previous + 1:
                    previous = index
                    continue
                start_label = str(times[start])[11:16]
                next_index = previous + 1
                if next_index < len(times) and str(times[next_index]).startswith(target_date):
                    end_label = str(times[next_index])[11:16]
                else:
                    end_label = "24:00"
                windows.append(f"{start_label}–{end_label}")
                if index is None:
                    break
                start = previous = index

        wind_values = [cls._weather_number(cls._weather_value(winds, i), -1)
                       for i in indexes]
        wind_values = [value for value in wind_values if value >= 0]
        gust_values = [cls._weather_number(cls._weather_value(gusts, i), -1)
                       for i in indexes]
        gust_values = [value for value in gust_values if value >= 0]
        direction_values = [cls._weather_value(directions, i) for i in indexes
                            if cls._weather_value(directions, i, "") != ""]
        direction_change = "风向不详"
        if direction_values:
            first = cls._wind_direction_text(direction_values[0])
            last = cls._wind_direction_text(direction_values[-1])
            direction_change = first if first == last else f"{first}转{last}"

        precip_values = [max(
            cls._weather_number(cls._weather_value(precipitation, i)),
            cls._weather_number(cls._weather_value(rain, i))
            + cls._weather_number(cls._weather_value(showers, i))) for i in indexes]
        snow_values = [cls._weather_number(cls._weather_value(snowfall, i)) for i in indexes]
        prob_values = [cls._weather_number(cls._weather_value(probabilities, i)) for i in indexes]
        return {
            "rain_windows": "、".join(windows[:4]) if windows else "暂无明显降雨时段",
            "probability_max": round(max(prob_values, default=0)),
            "precipitation_sum": round(sum(precip_values), 1),
            "precipitation_peak": max(precip_values, default=0.0),
            "snowfall_sum": round(sum(snow_values), 1),
            "rain_intensity": cls._rain_intensity(
                max(precip_values, default=0.0), max(snow_values, default=0.0)),
            "wind_min": round(min(wind_values), 1) if wind_values else "",
            "wind_max": round(max(wind_values), 1) if wind_values else "",
            "gust_max": round(max(gust_values), 1) if gust_values else "",
            "wind_direction_change": direction_change,
        }

    def _open_meteo(self, location: str, query: str,
                    cancel_check: Optional[Callable[[], bool]], *, place_hint=None) -> ToolResult:
        retrieved = time.time()
        try:
            place = place_hint if place_hint is not None else self._resolve_open_meteo_place(location, cancel_check)
            if not place:
                if self._cancelled(cancel_check):
                    return ToolResult("weather", "", retrieved_at=retrieved, error="cancelled")
                return ToolResult("weather", "", retrieved_at=retrieved,
                                  error=f"未找到城市或县区：{location}")
            if self._cancelled(cancel_check):
                return ToolResult("weather", "", retrieved_at=retrieved, error="cancelled")
            params = {
                "latitude": place["latitude"], "longitude": place["longitude"],
                "current": (
                    "temperature_2m,apparent_temperature,relative_humidity_2m,"
                    "precipitation,weather_code,cloud_cover,surface_pressure,visibility,"
                    "wind_speed_10m,wind_direction_10m,wind_gusts_10m"),
                "hourly": (
                    "temperature_2m,precipitation_probability,precipitation,rain,showers,"
                    "snowfall,weather_code,wind_speed_10m,wind_gusts_10m,wind_direction_10m"),
                "daily": (
                    "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                    "precipitation_probability_max,wind_speed_10m_max,wind_gusts_10m_max,"
                    "sunrise,sunset,uv_index_max"),
                "timezone": "auto", "forecast_days": 7,
            }
            response = self._session.get(
                "https://api.open-meteo.com/v1/forecast", params=params,
                timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
            )
            response.raise_for_status()
            data = response.json()
            place_name = ", ".join(filter(None, (
                place.get("country"), place.get("admin1"), place.get("name"))))
            current = data.get("current") or {}
            daily = data.get("daily") or {}
            day_times = daily.get("time") or []
            day_index = 2 if "后天" in query else 1 if "明天" in query else 0
            if day_index >= len(day_times):
                day_index = 0
            target_date = str(self._weather_value(day_times, day_index, current.get("time", "")[:10]))
            day_label = "后天" if day_index == 2 else "明天" if day_index == 1 else "今天"
            hourly_summary = self._hourly_weather_summary(
                data.get("hourly") or {}, target_date,
                current.get("time", "") if day_index == 0 else "")

            weather_code = (current.get("weather_code") if day_index == 0 else
                            self._weather_value(daily.get("weather_code") or [], day_index,
                                                current.get("weather_code")))
            weather_text = self._wmo_weather_text(weather_code)
            temp_min = self._weather_value(daily.get("temperature_2m_min") or [], day_index, "")
            temp_max = self._weather_value(daily.get("temperature_2m_max") or [], day_index, "")
            if day_index == 0 and hourly_summary:
                precip_sum = hourly_summary.get("precipitation_sum", "")
                precip_prob = hourly_summary.get("probability_max", "")
            else:
                precip_sum = self._weather_value(
                    daily.get("precipitation_sum") or [], day_index,
                    hourly_summary.get("precipitation_sum", ""))
                precip_prob = self._weather_value(
                    daily.get("precipitation_probability_max") or [], day_index,
                    hourly_summary.get("probability_max", ""))
            wind_max = self._weather_value(daily.get("wind_speed_10m_max") or [], day_index,
                                           hourly_summary.get("wind_max", ""))
            gust_max = self._weather_value(daily.get("wind_gusts_10m_max") or [], day_index,
                                           hourly_summary.get("gust_max", ""))
            rain_intensity = hourly_summary.get("rain_intensity") or self._rain_intensity(
                self._weather_number(precip_sum) / 8.0)
            rain_windows = hourly_summary.get("rain_windows", "小时级时段暂不可用")
            rain_period_label = "从现在起主要时段" if day_index == 0 else "主要时段"
            wind_min = hourly_summary.get("wind_min", current.get("wind_speed_10m", ""))
            wind_change = hourly_summary.get("wind_direction_change") or self._wind_direction_text(
                current.get("wind_direction_10m"))
            sunrise = str(self._weather_value(daily.get("sunrise") or [], day_index, ""))[11:16]
            sunset = str(self._weather_value(daily.get("sunset") or [], day_index, ""))[11:16]
            uv = self._weather_value(daily.get("uv_index_max") or [], day_index, "")
            visibility = self._weather_number(current.get("visibility"), -1)
            visibility_text = f"{round(visibility / 1000.0, 1)}km" if visibility >= 0 else "暂无"

            lines = [
                f"Open-Meteo天气；地点={place_name}；目标日期={target_date}（{day_label}）；"
                f"天气={weather_text}；观测时间={current.get('time', '')}",
                f"温度：当前{current.get('temperature_2m', '')}℃，体感{current.get('apparent_temperature', '')}℃；"
                f"{day_label}范围={temp_min}℃~{temp_max}℃。",
                f"降雨：{rain_intensity}；预计总降水={precip_sum}mm；最高概率={precip_prob}%；"
                f"{rain_period_label}={rain_windows}。",
                f"风况：当前风速={current.get('wind_speed_10m', '')}km/h，"
                f"{day_label}风速变化={wind_min}~{wind_max}km/h；阵风最高={gust_max}km/h；"
                f"风向变化={wind_change}。",
                f"其他：湿度={current.get('relative_humidity_2m', '')}%；"
                f"云量={current.get('cloud_cover', '')}%；能见度={visibility_text}；"
                f"气压={current.get('surface_pressure', '')}hPa；紫外线指数最高={uv}；"
                f"日出={sunrise or '暂无'}，日落={sunset or '暂无'}。",
            ]

            forecast_count = 7 if any(word in query for word in ("一周", "七天")) else (
                3 if any(word in query for word in ("未来", "预报", "这几天")) else 1)
            if forecast_count > 1:
                lines.append("未来天气概览：")
                for index, date in enumerate(day_times[:forecast_count]):
                    lines.append(
                        f"{date} {self._wmo_weather_text(self._weather_value(daily.get('weather_code') or [], index))}，"
                        f"{self._weather_value(daily.get('temperature_2m_min') or [], index)}℃~"
                        f"{self._weather_value(daily.get('temperature_2m_max') or [], index)}℃，"
                        f"降水{self._weather_value(daily.get('precipitation_sum') or [], index)}mm/"
                        f"概率{self._weather_value(daily.get('precipitation_probability_max') or [], index)}%，"
                        f"最大风速{self._weather_value(daily.get('wind_speed_10m_max') or [], index)}km/h，"
                        f"阵风{self._weather_value(daily.get('wind_gusts_10m_max') or [], index)}km/h。")

            if any(word.lower() in query.lower() for word in ("空气质量", "aqi")):
                air = self._session.get(
                    "https://air-quality-api.open-meteo.com/v1/air-quality",
                    params={
                        "latitude": place["latitude"], "longitude": place["longitude"],
                        "current": "us_aqi,european_aqi,pm10,pm2_5", "timezone": "auto",
                    },
                    timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
                )
                air.raise_for_status()
                current_air = air.json().get("current") or {}
                lines.append(
                    f"空气质量：观测时间={current_air.get('time', '')}；"
                    f"AQI={current_air.get('us_aqi', '')}；欧洲AQI={current_air.get('european_aqi', '')}；"
                    f"PM2.5={current_air.get('pm2_5', '')}μg/m³；PM10={current_air.get('pm10', '')}μg/m³。")
            sources = [ToolSource(
                "Open-Meteo", "https://open-meteo.com/", published_at=current.get("time", ""),
                provider="open_meteo", retrieved_at=retrieved)]
            if place.get("_geocoder") == "nominatim":
                sources.append(ToolSource(
                    "OpenStreetMap 地理编码", "https://www.openstreetmap.org/copyright",
                    snippet="地点坐标由 OpenStreetMap Nominatim 解析",
                    provider="nominatim", retrieved_at=retrieved))
            return ToolResult("weather", "\n".join(lines), tuple(sources), retrieved)
        except requests.RequestException as exc:
            return ToolResult("weather", "", retrieved_at=retrieved,
                              error=f"天气服务请求失败：{exc}")
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            return ToolResult("weather", "", retrieved_at=retrieved,
                              error=f"天气数据异常：{exc}")
    @staticmethod
    def native_search_capability(provider_key: str, provider_entry: dict) -> str:
        """返回供应商原生搜索类型；必须同时按具体模型能力过滤。"""
        provider_key = (provider_key or "").lower()
        base_url = (provider_entry.get("base_url", "") or "").lower()
        model = (provider_entry.get("model", "") or "").lower().strip()
        if provider_key == "aliyun" or "dashscope" in base_url:
            # 阿里 qwen-turbo 专属能力页明确标注不支持联网搜索；
            # 不能仅凭供应商是百炼就盲目注入 enable_search。
            if model == "qwen-turbo" or model.startswith("qwen-turbo-"):
                return ""
            return "aliyun"
        if provider_key == "openai" or "api.openai.com" in base_url:
            return "openai"
        return ""

    def _prepare_search(self, query: str, provider_key: str, provider_entry: dict,
                        cancel_check: Optional[Callable[[], bool]]) -> ToolPreparation:
        provider_key = (provider_key or "").lower()
        base_url = (provider_entry.get("base_url", "") or "").lower()
        native_search = self.native_search_capability(provider_key, provider_entry)
        if native_search:
            return ToolPreparation(native_search=native_search)

        search_key = ""
        if provider_key == "zhipu" or "bigmodel.cn" in base_url:
            search_key = provider_entry.get("api_key", "") or ""
        if not search_key:
            search_key = self.config.get("zhipu_search_api_key", "") or ""
        if not search_key.strip():
            return ToolPreparation(result=ToolResult(
                "web_search", "当前模型不支持可用的原生联网搜索，且未配置备用智谱搜索密钥。"
                              "请明确告知用户当前无法获取实时信息，不得用模型旧知识猜测。",
                retrieved_at=time.time(), error="search_not_configured",
            ))
        try:
            result = call_with_cancel(
                lambda: self._zhipu_search(query, search_key, cancel_check), cancel_check)
        except AbortedByUser:
            result = ToolResult("web_search", "", retrieved_at=time.time(), error="cancelled")
        return ToolPreparation(result=result)

    def _zhipu_search(self, query: str, api_key: str,
                       cancel_check: Optional[Callable[[], bool]]) -> ToolResult:
        cache_key = "zhipu-search:" + ConversationStore.normalize(query)
        cached = self.store.cache_get(cache_key)
        if cached:
            return cached
        retrieved = time.time()
        if self._cancelled(cancel_check):
            return ToolResult("web_search", "", retrieved_at=retrieved, error="cancelled")
        try:
            response = self._session.post(
                "https://open.bigmodel.cn/api/paas/v4/web_search",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "search_engine": "search_std", "search_query": query,
                    "count": 5, "content_size": "medium",
                },
                timeout=(self.CONNECT_TIMEOUT, self.READ_TIMEOUT),
            )
            response.raise_for_status()
            data = response.json()
            rows = data.get("search_result") or data.get("results") or []
            sources = []
            snippets = []
            for row in rows[:5]:
                url = row.get("link") or row.get("url") or ""
                if not url.startswith("https://"):
                    continue
                source = ToolSource(
                    title=(row.get("title") or row.get("media") or "搜索结果")[:160],
                    url=url[:1000], snippet=(row.get("content") or row.get("summary") or "")[:600],
                    published_at=str(row.get("publish_date") or row.get("published_at") or "")[:64],
                    provider="zhipu", retrieved_at=retrieved,
                )
                sources.append(source)
                snippets.append(
                    f"[{len(sources)}] {source.title}\n发布时间: {source.published_at or '未提供'}\n"
                    f"摘要: {source.snippet}\nURL: {source.url}"
                )
            if not sources:
                return ToolResult("web_search", "", retrieved_at=retrieved,
                                  error="联网搜索没有返回可用来源。")
            content = f"智谱联网搜索；检索时间={time.strftime('%Y-%m-%d %H:%M:%S')}\n" + "\n\n".join(snippets)
            content = content[:2500]
            result = ToolResult("web_search", content, tuple(sources), retrieved)
            self.store.cache_put(cache_key, result, 300)
            return result
        except requests.RequestException as exc:
            return ToolResult("web_search", "", retrieved_at=retrieved,
                              error=f"联网搜索失败：{exc}")
        except (ValueError, TypeError) as exc:
            return ToolResult("web_search", "", retrieved_at=retrieved,
                              error=f"搜索数据异常：{exc}")

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass
