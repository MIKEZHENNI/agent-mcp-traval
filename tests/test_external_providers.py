"""HTTP protocol/error behavior with MockTransport, not live weather/map checks."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.config import Settings
from app.errors import AppError
from app.external import TravelProviders


def test_weather_normalizes_chinese_city_and_keeps_provider_time_and_source(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        if "geocoding-api" in request.url.host:
            return httpx.Response(200, json={"results": [{"name": "北京", "latitude": 39.9, "longitude": 116.4}]})
        return httpx.Response(200, json={
            "timezone": "Asia/Shanghai",
            "current": {"time": "2026-10-13T10:00", "temperature_2m": 20, "apparent_temperature": 19,
                        "relative_humidity_2m": 50, "wind_speed_10m": 9, "weather_code": 0},
            "daily": {"time": ["2026-10-13"], "weather_code": [0], "temperature_2m_max": [24],
                      "temperature_2m_min": [12], "precipitation_probability_max": [5]},
        })

    provider = TravelProviders(Settings(data_dir=tmp_path), transport=httpx.MockTransport(handler))
    result = asyncio.run(provider.weather("北京市", days=1))
    assert requests[0].url.params["name"] == "Beijing"
    assert result["current"]["temperature_c"] == 20
    assert result["current"]["condition"] == "晴"
    assert result["current"]["time"] == "2026-10-13T10:00"
    assert result["timezone"] == "Asia/Shanghai"
    assert result["provider"] == "Open-Meteo"
    assert result["source"].startswith("https://api.open-meteo.com/")
    assert result["queried_at"]


@pytest.mark.parametrize("failure", ["http_503", "timeout", "invalid_json"])
@pytest.mark.parametrize("operation", ["weather", "map"])
def test_external_failure_is_explicit_and_never_leaks_api_credentials(tmp_path, failure, operation):
    synthetic_secret = "synthetic-amap-token-only-for-test-98423"

    def handler(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("timeout " + synthetic_secret, request=request)
        if failure == "invalid_json":
            return httpx.Response(200, text="invalid " + synthetic_secret)
        return httpx.Response(503, text="upstream " + synthetic_secret)

    provider = TravelProviders(
        Settings(data_dir=tmp_path, amap_api_key=synthetic_secret),
        transport=httpx.MockTransport(handler),
    )
    request = provider.weather("北京") if operation == "weather" else provider.search_places("故宫", "北京")
    with pytest.raises(AppError) as raised:
        asyncio.run(request)
    assert raised.value.status_code in {503, 504}
    assert synthetic_secret not in str(raised.value)
    assert "http" not in str(raised.value)


def test_amap_business_error_does_not_become_a_success_or_expose_query_key(tmp_path):
    secret = "synthetic-amap-token-only-for-test"
    provider = TravelProviders(
        Settings(data_dir=tmp_path, amap_api_key=secret),
        transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json={"status": "0", "info": "INVALID_USER_KEY " + secret}
        )),
    )
    with pytest.raises(AppError) as raised:
        asyncio.run(provider.search_places("故宫", "北京"))
    assert raised.value.code == "amap_unavailable"
    assert secret not in str(raised.value)


def test_malformed_weather_payload_is_treated_as_unavailable_not_raw_keyerror(tmp_path):
    def handler(request):
        if "geocoding-api" in request.url.host:
            return httpx.Response(200, json={"results": [{"name": "北京", "latitude": 39.9, "longitude": 116.4}]})
        return httpx.Response(200, json={"unexpected": "provider schema changed"})

    provider = TravelProviders(Settings(data_dir=tmp_path), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError):
        asyncio.run(provider.weather("北京"))


def test_route_uses_provider_distance_and_never_invents_transit_mode(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/place/text"):
            return httpx.Response(200, json={"status": "1", "pois": [
                {"name": request.url.params["keywords"], "location": "116.4,39.9", "address": "北京"}
            ]})
        return httpx.Response(200, json={"status": "1", "route": {"paths": [
            {"distance": "12000", "duration": "2400", "steps": [{"instruction": "沿长安街行驶"}]}
        ]}})

    provider = TravelProviders(
        Settings(data_dir=tmp_path, amap_api_key="synthetic-amap-token"),
        transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(provider.plan_route("北京站", "故宫"))
    assert result["distance_km"] == 12
    assert result["duration_minutes"] == 40
    assert result["steps"] == ["沿长安街行驶"]
    assert "synthetic-amap-token" not in str(result)
    before = len(requests)
    with pytest.raises(AppError):
        asyncio.run(provider.plan_route("北京站", "故宫", mode="transit"))
    assert len(requests) == before
