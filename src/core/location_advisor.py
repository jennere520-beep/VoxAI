"""Privacy-bounded host location and deterministic proactive weather advice."""
from __future__ import annotations

import base64
import json
import math
import os
import re
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import requests


_WINDOWS_LOCATION_SCRIPT = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Devices.Geolocation.Geolocator,Windows.Devices.Geolocation,ContentType=WindowsRuntime] > $null
$locator=New-Object Windows.Devices.Geolocation.Geolocator
$operation=$locator.GetGeopositionAsync()
$method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1
} | Select-Object -First 1
$task=$method.MakeGenericMethod([Windows.Devices.Geolocation.Geoposition]).Invoke($null,@($operation))
if(-not $task.Wait(12000)){throw 'location timeout'}
$position=$task.Result
$point=$position.Coordinate.Point.Position
$address=$position.CivicAddress
[ordered]@{
 latitude=$point.Latitude; longitude=$point.Longitude;
 accuracy=$position.Coordinate.Accuracy; city=$address.City;
 region=$address.State; country=$address.Country
} | ConvertTo-Json -Compress
"""


@dataclass(frozen=True)
class LocationContext:
    latitude: float
    longitude: float
    label: str
    source: str
    accuracy_meters: float = 0.0
    updated_at: float = 0.0


class LocationContextService:
    """Resolve Windows location first, with explicit opt-in network fallback."""

    def __init__(self, config, cache_path: Path,
                 session: Optional[requests.Session] = None,
                 system_provider: Optional[Callable[[], Optional[LocationContext]]] = None,
                 reference_provider: Optional[
                     Callable[[str], Optional[LocationContext]]] = None):
        self.config = config
        self.cache_path = Path(cache_path)
        self.reference_cache_path = self.cache_path.with_name("location_reference_cache.json")
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": "VoxAI-Desktop/1.3.2 location-weather"})
        self.system_provider = system_provider or self._windows_location
        self.reference_provider = reference_provider
        self._lock = threading.Lock()
        self._reference_lock = threading.Lock()
        self._current_context: Optional[LocationContext] = None

    def _get(self, key: str, default):
        try:
            return self.config.get(key, default)
        except Exception:
            return default

    def _load_cache(self, max_age_seconds: float = 86400.0) -> Optional[LocationContext]:
        if not self.cache_path.is_file():
            return None
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            context = LocationContext(
                latitude=float(payload["latitude"]), longitude=float(payload["longitude"]),
                label=str(payload.get("label") or "当前位置")[:40],
                source=str(payload.get("source") or "cache"),
                accuracy_meters=float(payload.get("accuracy_meters") or 0),
                updated_at=float(payload.get("updated_at") or 0),
            )
            if time.time() - context.updated_at <= max_age_seconds:
                return context
        except (OSError, ValueError, TypeError, KeyError):
            return None
        return None

    def _save_cache(self, context: LocationContext) -> None:
        # City-level precision is sufficient for weather and avoids location history.
        payload = asdict(LocationContext(
            latitude=round(context.latitude, 2),
            longitude=round(context.longitude, 2),
            label=context.label[:40], source=context.source,
            accuracy_meters=round(context.accuracy_meters, 1),
            updated_at=context.updated_at or time.time(),
        ))
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.cache_path)

    @staticmethod
    def _windows_location() -> Optional[LocationContext]:
        if os.name != "nt":
            return None
        encoded = base64.b64encode(
            _WINDOWS_LOCATION_SCRIPT.encode("utf-16le")).decode("ascii")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(
                ("powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=16, check=False, shell=False, creationflags=creationflags)
            if completed.returncode or not completed.stdout.strip():
                return None
            payload = json.loads(completed.stdout.strip().splitlines()[-1])
            label = str(payload.get("city") or payload.get("region") or "当前位置").strip()
            return LocationContext(
                float(payload["latitude"]), float(payload["longitude"]), label[:40],
                "windows", float(payload.get("accuracy") or 0), time.time())
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            return None

    def _network_location(self) -> Optional[LocationContext]:
        try:
            response = self.session.get("https://ipwho.is/", timeout=(4, 8))
            response.raise_for_status()
            payload = response.json()
            if not payload.get("success", True):
                return None
            label = str(payload.get("city") or payload.get("region") or "大致位置").strip()
            return LocationContext(
                float(payload["latitude"]), float(payload["longitude"]),
                label[:40], "network", 0.0, time.time())
        except (requests.RequestException, ValueError, TypeError, KeyError):
            return None

    def _manual_location(self) -> Optional[LocationContext]:
        label = str(self._get("companion_home_location", "") or
                    self._get("companion_work_location", "") or "").strip()[:40]
        if not label:
            return None
        try:
            response = self.session.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": label, "count": 1, "language": "zh", "format": "json"},
                timeout=(4, 8))
            response.raise_for_status()
            results = response.json().get("results") or []
            if not results:
                return None
            place = results[0]
            resolved = str(place.get("name") or label).strip()
            return LocationContext(
                float(place["latitude"]), float(place["longitude"]), resolved[:40],
                "manual", 0.0, time.time())
        except (requests.RequestException, ValueError, TypeError, KeyError):
            return None

    def _load_reference_cache(self) -> dict:
        try:
            payload = json.loads(self.reference_cache_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_reference_cache(self, payload: dict) -> None:
        # These are the two user-entered fixed places, never a location history.
        allowed = {key: value for key, value in payload.items()
                   if key in {"work", "home"} and isinstance(value, dict)}
        self.reference_cache_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.reference_cache_path.with_suffix(
            self.reference_cache_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(allowed, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.reference_cache_path)

    def set_reference(self, kind: str, context: LocationContext,
                      label: str = "") -> bool:
        """Bind the current Windows point to work/home locally, without geocoding."""
        if kind not in {"work", "home"} or context is None:
            return False
        with self._reference_lock:
            payload = self._load_reference_cache()
            payload[kind] = {
                "query": str(label or "").strip()[:120],
                "latitude": round(float(context.latitude), 5),
                "longitude": round(float(context.longitude), 5),
                "updated_at": time.time(),
                "source": "windows-capture",
            }
            self._save_reference_cache(payload)
        return True

    def _reference(self, kind: str, label: str) -> Optional[LocationContext]:
        query = str(label or "").strip()[:120]
        if kind not in {"work", "home"}:
            return None
        with self._reference_lock:
            payload = self._load_reference_cache()
            saved = payload.get(kind) or {}
            try:
                captured = saved.get("source") == "windows-capture"
                same_label = saved.get("query", "") == query
                if captured and same_label:
                    return LocationContext(
                        float(saved["latitude"]), float(saved["longitude"]),
                        (query or kind)[:40],
                        "reference-cache", 0.0, float(saved["updated_at"]))
            except (ValueError, TypeError, KeyError):
                pass
            resolved = (self.reference_provider(query)
                        if query and self.reference_provider is not None else None)
            if resolved is None:
                return None
            payload[kind] = {
                "query": query,
                "latitude": round(resolved.latitude, 5),
                "longitude": round(resolved.longitude, 5),
                "updated_at": time.time(),
            }
            try:
                self._save_reference_cache(payload)
            except OSError:
                pass
            return resolved

    @staticmethod
    def _distance_meters(first: LocationContext, second: LocationContext) -> float:
        radius = 6371000.0
        lat1, lat2 = math.radians(first.latitude), math.radians(second.latitude)
        delta_lat = lat2 - lat1
        delta_lon = math.radians(second.longitude - first.longitude)
        value = (math.sin(delta_lat / 2) ** 2
                 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2)
        return radius * 2 * math.atan2(math.sqrt(value), math.sqrt(max(0.0, 1 - value)))

    def classify(self, context: Optional[LocationContext]) -> str:
        """Classify the latest point as work/home/away without storing a trail."""
        if context is None or context.source in {"manual", "network"}:
            return "unknown"
        references = []
        for kind, key in (("work", "companion_work_location"),
                          ("home", "companion_home_location")):
            reference = self._reference(kind, str(self._get(key, "") or ""))
            if reference is not None:
                references.append((self._distance_meters(context, reference), kind))
        if not references:
            return "unknown"
        configured = max(300, min(3000, int(
            self._get("location_match_radius_meters", 1000))))
        radius = max(configured, min(3000.0, context.accuracy_meters * 2.0))
        distance, kind = min(references)
        return kind if distance <= radius else "away"

    def resolve(self, force: bool = False) -> Optional[LocationContext]:
        with self._lock:
            refresh_seconds = max(300, min(7200, int(
                self._get("location_refresh_minutes", 10))) * 60)
            if (not force and self._current_context is not None
                    and time.time() - self._current_context.updated_at <= refresh_seconds):
                return self._current_context
            if not force:
                cached = self._load_cache(max_age_seconds=refresh_seconds)
                if cached is not None:
                    self._current_context = cached
                    return cached
            context = None
            if bool(self._get("automatic_location_enabled", True)):
                context = self.system_provider()
            if context is None:
                context = self._manual_location()
            if context is None and bool(self._get("network_location_fallback_enabled", False)):
                context = self._network_location()
            if context is not None:
                self._current_context = context
                self._save_cache(context)
            return context

    def weather_context(self) -> Optional[LocationContext]:
        """Reuse a recent, permitted location without prompting or waiting on the background worker."""
        age = max(300, min(7200, int(self._get("location_refresh_minutes", 10)) * 60))
        context = self._current_context
        if not context or time.time() - context.updated_at > age:
            context = self._load_cache(max_age_seconds=age)
        if context is None:
            return None
        if context.source == "windows" and not self._get("automatic_location_enabled", True):
            return None
        if context.source == "network" and not self._get("network_location_fallback_enabled", False):
            return None
        if context.source == "manual" and not (self._get("companion_home_location", "") or self._get("companion_work_location", "")):
            return None
        return context if context.source in {"windows", "manual", "network"} else None

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass


class ProactiveAdviceService:
    """Fetch structured forecast data and produce rule-based local advice."""

    def __init__(self, config, location_service: LocationContextService,
                 state_path: Path, callback: Callable[[str, str], None],
                 session: Optional[requests.Session] = None,
                 interval_seconds: float = 1800.0):
        self.config = config
        self.location_service = location_service
        self.state_path = Path(state_path)
        self.callback = callback
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": "VoxAI-Desktop/1.3.2 weather-advice"})
        self.interval_seconds = max(300.0, float(interval_seconds))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state_lock = threading.RLock()
        self._state = self._load_state()

    def _get(self, key: str, default):
        try:
            return self.config.get(key, default)
        except Exception:
            return default

    def _load_state(self) -> dict:
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_state(self) -> None:
        with self._state_lock:
            encoded = json.dumps(self._state, ensure_ascii=False, indent=2)
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
            temporary.write_text(encoded, encoding="utf-8")
            os.replace(temporary, self.state_path)

    def acknowledge(self, event_id: str) -> bool:
        """Persist an explicit user acknowledgement for the event period."""
        event = str(event_id or "").strip()
        extreme = re.fullmatch(r"weather-extreme-(\d{4}-\d{2}-\d{2})", event)
        weekend = re.fullmatch(r"weather-weekend-(\d{4}-W\d{2})", event)
        if extreme:
            value = extreme.group(1)
            try:
                datetime.fromisoformat(value)
            except ValueError:
                return False
            key = "extreme_acknowledged_date"
        elif weekend:
            value = weekend.group(1)
            key = "weekend_acknowledged_period"
        else:
            return False
        with self._state_lock:
            if self._state.get(key) == value:
                return True
            previous = self._state.get(key)
            self._state[key] = value
            try:
                self._save_state()
            except OSError:
                if previous is None:
                    self._state.pop(key, None)
                else:
                    self._state[key] = previous
                raise
        return True

    def is_acknowledged(self, event_id: str) -> bool:
        """Return whether a weather event was explicitly dismissed for its period."""
        event = str(event_id or "").strip()
        extreme = re.fullmatch(r"weather-extreme-(\d{4}-\d{2}-\d{2})", event)
        weekend = re.fullmatch(r"weather-weekend-(\d{4}-W\d{2})", event)
        if extreme:
            value = extreme.group(1)
            try:
                datetime.fromisoformat(value)
            except ValueError:
                return False
            key = "extreme_acknowledged_date"
        elif weekend:
            value = weekend.group(1)
            key = "weekend_acknowledged_period"
        else:
            return False
        with self._state_lock:
            return self._state.get(key) == value

    def _forecast(self, location: LocationContext) -> Optional[dict]:
        try:
            response = self.session.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": location.latitude, "longitude": location.longitude,
                    "timezone": "auto", "forecast_days": 7,
                    "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                              "precipitation_probability_max,wind_gusts_10m_max,uv_index_max"),
                }, timeout=(4, 10))
            response.raise_for_status()
            payload = response.json()
            return payload if isinstance(payload.get("daily"), dict) else None
        except (requests.RequestException, ValueError, TypeError):
            return None

    @staticmethod
    def _daily_rows(payload: dict) -> list[dict]:
        daily = payload.get("daily") or {}
        dates = daily.get("time") or []
        fields = {
            "code": daily.get("weather_code") or [],
            "high": daily.get("temperature_2m_max") or [],
            "low": daily.get("temperature_2m_min") or [],
            "rain": daily.get("precipitation_probability_max") or [],
            "gust": daily.get("wind_gusts_10m_max") or [],
            "uv": daily.get("uv_index_max") or [],
        }
        rows = []
        for index, day in enumerate(dates):
            row = {"date": str(day)}
            for key, values in fields.items():
                try:
                    row[key] = float(values[index])
                except (IndexError, TypeError, ValueError):
                    row[key] = 0.0
            rows.append(row)
        return rows

    @staticmethod
    def extreme_message(location: LocationContext, row: dict) -> str:
        code = int(row.get("code") or 0)
        high, low = float(row.get("high") or 0), float(row.get("low") or 0)
        rain, gust, uv = (float(row.get("rain") or 0), float(row.get("gust") or 0),
                          float(row.get("uv") or 0))
        risks, actions = [], []
        if code in {95, 96, 99}:
            risks.append("雷暴或冰雹")
            actions.append("尽量留在坚固建筑内，远离窗边和孤立高处")
        if code in {65, 67, 82} or rain >= 80:
            risks.append("强降雨")
            actions.append("避开低洼积水与河道，出门预留交通时间")
        if code in {71, 73, 75, 77, 85, 86}:
            risks.append("降雪或道路结冰")
            actions.append("减少驾车，步行注意防滑并提前保暖")
        if gust >= 62:
            risks.append("大风")
            actions.append("收好阳台物品，远离广告牌和临时搭建物")
        if high >= 35:
            risks.append("高温")
            actions.append("避开午后暴晒，补水并关注老人儿童状态")
        if low <= -5:
            risks.append("严寒")
            actions.append("注意防冻，检查水管并减少长时间户外停留")
        if uv >= 8:
            risks.append("强紫外线")
            actions.append("外出使用遮阳与防晒，尽量避开正午时段")
        if not risks:
            return ""
        unique_actions = list(dict.fromkeys(actions))
        return (f"{location.label}天气提醒：预计有{'、'.join(dict.fromkeys(risks))}。"
                f"建议{'；'.join(unique_actions)}。请以当地气象部门最新预警为准。")

    @staticmethod
    def weekend_message(location: LocationContext, row: dict) -> str:
        code = int(row.get("code") or 0)
        high, low = float(row.get("high") or 0), float(row.get("low") or 0)
        rain, gust = float(row.get("rain") or 0), float(row.get("gust") or 0)
        severe = bool(ProactiveAdviceService.extreme_message(location, row))
        wet = code >= 51 or rain >= 55
        if severe:
            plan = "更适合室内半日安排：当地博物馆、图书馆或商场，减少远途和户外暴露"
        elif wet:
            plan = "可安排室内展馆或咖啡书店，并带伞选择交通便利的短路线"
        elif 8 <= low and high <= 30 and gust < 45:
            plan = "适合就近公园、城市绿道或周边轻徒步，上午出发并预留返程时间"
        else:
            plan = "适合短时、就近活动，避开温度最极端的时段并准备保暖或防晒"
        return (f"{location.label}周末建议：预计{low:.0f}–{high:.0f}℃，"
                f"最高降雨概率约{rain:.0f}%。{plan}。出发前再确认实时天气和场馆开放情况。")

    def check_once(self, now: Optional[datetime] = None) -> tuple[str, ...]:
        current = now or datetime.now()
        if not (bool(self._get("extreme_weather_alerts_enabled", True)) or
                bool(self._get("weekend_advice_enabled", True))):
            return ()
        location = self.location_service.resolve()
        if location is None:
            return ()
        forecast = self._forecast(location)
        if forecast is None:
            return ()
        rows = self._daily_rows(forecast)
        if not rows:
            return ()
        emitted = []
        today = current.date().isoformat()
        today_row = next((row for row in rows if row["date"] == today), rows[0])
        if bool(self._get("extreme_weather_alerts_enabled", True)):
            message = self.extreme_message(location, today_row)
            fingerprint = f"{today}:{location.label}:{int(today_row.get('code') or 0)}"
            with self._state_lock:
                should_emit = bool(
                    message
                    and self._state.get("extreme_acknowledged_date") != today
                    and self._state.get("extreme") != fingerprint)
                if should_emit:
                    self._state["extreme"] = fingerprint
            if should_emit:
                self.callback(f"weather-extreme-{today}", message)
                emitted.append(message)
        if bool(self._get("weekend_advice_enabled", True)) and current.weekday() >= 5:
            clock = str(self._get("weekend_advice_time", "09:00") or "09:00")
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
                clock = "09:00"
            hour, minute = map(int, clock.split(":"))
            due = current.hour * 60 + current.minute >= hour * 60 + minute
            week_key = f"{current.isocalendar().year}-W{current.isocalendar().week:02d}"
            with self._state_lock:
                should_emit = bool(
                    due and current.hour <= 18
                    and self._state.get("weekend_acknowledged_period") != week_key
                    and self._state.get("weekend") != week_key)
                if should_emit:
                    self._state["weekend"] = week_key
            if should_emit:
                weekend_row = next((row for row in rows
                                    if datetime.fromisoformat(row["date"]).weekday() >= 5), today_row)
                message = self.weekend_message(location, weekend_row)
                self.callback(f"weather-weekend-{week_key}", message)
                emitted.append(message)
        if emitted:
            try:
                self._save_state()
            except OSError:
                pass
        return tuple(emitted)

    def _run(self) -> None:
        if self._stop.wait(60.0):
            return
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:
                pass
            self._stop.wait(self.interval_seconds)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="VoxAI-WeatherAdvisor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        try:
            self.session.close()
        except Exception:
            pass
        self.location_service.close()

