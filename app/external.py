"""Real weather, geocoding and route providers, with explicit provenance."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from functools import wraps
from urllib.parse import urlencode

import httpx

from app.config import Settings
from app.errors import AppError

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def controlled_response(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        try:
            return await function(*args, **kwargs)
        except AppError:
            raise
        except (KeyError, TypeError, IndexError, AttributeError, ValueError):
            raise AppError("upstream_unavailable", "外部数据服务返回了无法解析的结果，未获得有效的实时信息。", 503) from None
    return wrapped

WEATHER_CODES = {
    0: "晴", 1: "大部晴朗", 2: "局部多云", 3: "阴", 45: "雾", 48: "冻雾",
    51: "小毛毛雨", 53: "毛毛雨", 55: "强毛毛雨", 56: "轻冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "轻冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒", 80: "小阵雨", 81: "阵雨",
    82: "强阵雨", 85: "小阵雪", 86: "强阵雪", 95: "雷暴", 96: "雷暴伴小冰雹", 99: "雷暴伴大冰雹",
}
CITY_ALIASES = {
    "北京": "Beijing", "上海": "Shanghai", "广州": "Guangzhou", "深圳": "Shenzhen",
    "杭州": "Hangzhou", "南京": "Nanjing", "成都": "Chengdu", "重庆": "Chongqing",
    "西安": "Xi'an", "武汉": "Wuhan", "苏州": "Suzhou", "长沙": "Changsha",
    "天津": "Tianjin", "厦门": "Xiamen", "青岛": "Qingdao", "昆明": "Kunming",
    "三亚": "Sanya", "海口": "Haikou", "郑州": "Zhengzhou", "济南": "Jinan",
    "合肥": "Hefei", "福州": "Fuzhou", "南昌": "Nanchang", "贵阳": "Guiyang",
    "哈尔滨": "Harbin", "长春": "Changchun", "沈阳": "Shenyang", "大连": "Dalian",
    "东京": "Tokyo", "巴黎": "Paris", "伦敦": "London", "纽约": "New York",
}


class TravelProviders:
    def __init__(self, settings: Settings, transport=None):
        self.settings, self.transport = settings, transport
        self._nominatim_lock = asyncio.Lock()
        self._last_nominatim = 0.0

    async def _get(self, url: str, params: dict | None = None) -> dict | list:
        try:
            async with httpx.AsyncClient(
                timeout=self.settings.request_timeout, transport=self.transport,
                headers={"User-Agent": "TravelMCPAssistant/1.0 (local educational travel planner)"},
                follow_redirects=True,
            ) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
                return response.json()
        except httpx.TimeoutException:
            raise AppError("upstream_timeout", "外部数据服务响应超时，请稍后重试。", 504) from None
        except (httpx.HTTPError, ValueError):
            raise AppError("upstream_unavailable", "外部数据服务暂时不可用，未获得有效的实时结果。", 503) from None

    @controlled_response
    async def weather(self, city: str, days: int = 3) -> dict:
        if not city.strip() or len(city) > 120 or not 1 <= days <= 16:
            raise AppError("invalid_weather_query", "请输入有效城市，并将预报天数设为 1 到 16。")
        name = CITY_ALIASES.get(city.strip().removesuffix("市"), city.strip())
        geodata = await self._get("https://geocoding-api.open-meteo.com/v1/search", {
            "name": name, "count": 1, "language": "zh", "format": "json",
        })
        places = geodata.get("results", [])
        if not places:
            raise AppError("place_not_found", "未找到这个城市，请提供省份、国家或英文城市名。", 404)
        place = places[0]
        params = {
            "latitude": place["latitude"], "longitude": place["longitude"],
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "forecast_days": days, "timezone": "auto",
        }
        url = "https://api.open-meteo.com/v1/forecast"
        data = await self._get(url, params)
        current, daily = data["current"], data["daily"]
        forecast = [{
            "date": day,
            "condition": WEATHER_CODES.get(daily["weather_code"][index], "未知天气"),
            "high_c": daily["temperature_2m_max"][index], "low_c": daily["temperature_2m_min"][index],
            "precipitation_probability": daily["precipitation_probability_max"][index],
        } for index, day in enumerate(daily["time"])]
        return {
            "ok": True, "city": place["name"], "region": place.get("admin1", ""), "country": place.get("country", ""),
            "latitude": place["latitude"], "longitude": place["longitude"], "timezone": data.get("timezone"),
            "current": {
                "time": current["time"], "temperature_c": current["temperature_2m"],
                "feels_like_c": current["apparent_temperature"], "humidity_percent": current["relative_humidity_2m"],
                "wind_kmh": current["wind_speed_10m"], "condition": WEATHER_CODES.get(current["weather_code"], "未知天气"),
            },
            "forecast": forecast, "provider": "Open-Meteo",
            "source": url + "?" + urlencode(params), "queried_at": datetime.now(timezone.utc).isoformat(),
            "notice": "天气为 Open-Meteo 数值模型当前估计与预报，时间以目标城市时区为准。",
        }

    @controlled_response
    async def search_places(self, query: str, city: str = "") -> dict:
        if not query.strip() or len(query) > 200 or len(city) > 120:
            raise AppError("invalid_place_query", "请输入有效地点名称。")
        if self.settings.amap_api_key:
            data = await self._get("https://restapi.amap.com/v3/place/text", {
                "key": self.settings.amap_api_key, "keywords": query, "city": city, "offset": 5,
            })
            if str(data.get("status")) != "1":
                raise AppError("amap_unavailable", "高德服务未返回有效结果，请检查高德服务权限。", 503)
            places = []
            for entry in data.get("pois", []):
                if not entry.get("location"):
                    continue
                lon, lat = map(float, entry["location"].split(","))
                places.append({"name": entry["name"], "address": entry.get("address", ""), "latitude": lat, "longitude": lon,
                               "map_url": f"https://uri.amap.com/marker?position={lon},{lat}"})
            return {"ok": True, "places": places, "provider": "高德地图", "source": "https://www.amap.com/", "queried_at": datetime.now(timezone.utc).isoformat()}
        # Public Nominatim policy: at most one query/second for this process.
        async with self._nominatim_lock:
            await asyncio.sleep(max(0, 1.1 - (time.monotonic() - self._last_nominatim)))
            data = await self._get("https://nominatim.openstreetmap.org/search", {
                "q": f"{city} {query}".strip(), "format": "jsonv2", "limit": 5,
                "accept-language": "zh-CN,zh,en", "addressdetails": 1,
            })
            self._last_nominatim = time.monotonic()
        places = [{
            "name": entry.get("name") or entry["display_name"].split(",")[0], "address": entry["display_name"],
            "latitude": float(entry["lat"]), "longitude": float(entry["lon"]),
            "map_url": f"https://www.openstreetmap.org/?mlat={entry['lat']}&mlon={entry['lon']}#map=15/{entry['lat']}/{entry['lon']}",
        } for entry in data]
        return {"ok": True, "places": places, "provider": "OpenStreetMap / Nominatim", "source": "https://www.openstreetmap.org/copyright", "queried_at": datetime.now(timezone.utc).isoformat()}

    @controlled_response
    async def plan_route(self, origin: str, destination: str, mode: str = "driving") -> dict:
        if mode not in {"driving", "walking"}:
            raise AppError("unsupported_route_mode", "支持 driving 驾车或 walking 步行；公共 OSRM 仅支持驾车。")
        if mode == "walking" and not self.settings.amap_api_key:
            raise AppError("unsupported_route_mode", "公共 OSRM 当前仅提供驾车路线；步行路线需要配置高德 Web 服务 Key。")
        starts, ends = await self.search_places(origin), await self.search_places(destination)
        if not starts["places"] or not ends["places"]:
            raise AppError("route_place_not_found", "未找到起点或终点，请补充城市与完整地名。", 404)
        start, end = starts["places"][0], ends["places"][0]
        start_coord = f"{start['longitude']},{start['latitude']}"
        end_coord = f"{end['longitude']},{end['latitude']}"
        if self.settings.amap_api_key:
            data = await self._get(f"https://restapi.amap.com/v3/direction/{mode}", {
                "key": self.settings.amap_api_key, "origin": start_coord, "destination": end_coord,
            })
            paths = data.get("route", {}).get("paths", [])
            if str(data.get("status")) != "1" or not paths:
                raise AppError("route_unavailable", "高德未找到可用路线。", 503)
            route = paths[0]
            distance, duration = float(route["distance"]), float(route["duration"])
            steps = [item.get("instruction", "") for item in route.get("steps", [])][:18]
            source, provider = "https://www.amap.com/", "高德地图"
            map_url = f"https://uri.amap.com/navigation?from={start_coord},起点&to={end_coord},终点&mode={'car' if mode == 'driving' else 'walk'}&coordinate=gaode"
        else:
            url = f"https://router.project-osrm.org/route/v1/driving/{start_coord};{end_coord}"
            data = await self._get(url, {"overview": "false", "steps": "true"})
            if data.get("code") != "Ok" or not data.get("routes"):
                raise AppError("route_unavailable", "公共路线服务没有找到可通行驾车路线。", 404)
            route = data["routes"][0]
            distance, duration = route["distance"], route["duration"]
            steps = [item.get("name", "") for leg in route.get("legs", []) for item in leg.get("steps", []) if item.get("name")][:18]
            source, provider = url, "OSRM / OpenStreetMap"
            map_url = f"https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route={start['latitude']}%2C{start['longitude']}%3B{end['latitude']}%2C{end['longitude']}"
        return {
            "ok": True, "origin": start, "destination": end, "mode": mode,
            "distance_km": round(distance / 1000, 2), "duration_minutes": round(duration / 60),
            "steps": steps, "provider": provider, "source": source,
            "map_url": map_url,
            "notice": "路线为路网估计，不含实时交通、封路、停车与等候时间；请核对起终点匹配位置。",
            "queried_at": datetime.now(timezone.utc).isoformat(),
        }
