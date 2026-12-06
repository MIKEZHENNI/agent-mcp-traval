"""Weather MCP server; stdout is reserved for the MCP protocol."""
from mcp.server.fastmcp import FastMCP

from app.config import Settings
from app.errors import public_error
from app.external import TravelProviders

mcp = FastMCP("TravelWeather")
providers = TravelProviders(Settings.from_env())


@mcp.tool()
async def query_weather(city: str, days: int = 3) -> dict:
    """查询指定中英文城市的当前天气与未来 1–16 天预报，返回时间与真实来源。查询失败时绝不返回虚构天气。"""
    try:
        return await providers.weather(city, days)
    except Exception as exc:
        return {"ok": False, "error": public_error(exc)}


@mcp.tool()
def get_weather_tips(season: str) -> dict:
    """获取春夏秋冬的一般出行提示。此工具不是实时天气预报，season 可为 spring/summer/autumn/winter 或中文。"""
    tips = {
        "spring": "春季天气变化较快，准备薄外套与雨具，花粉敏感者留意当地花粉预警。",
        "summer": "夏季注意补水、防晒与高温预警，户外行程尽量避开午后高温。",
        "autumn": "秋季留意昼夜温差，准备分层衣物，山区行程提前确认天气。",
        "winter": "冬季注意保暖、防滑，遇雨雪冰冻及时调整交通与户外安排。",
    }
    names = {"春": "spring", "春季": "spring", "夏": "summer", "夏季": "summer", "秋": "autumn", "秋季": "autumn", "冬": "winter", "冬季": "winter"}
    key = names.get(season, season.lower())
    if key not in tips:
        return {"ok": False, "error": {"code": "invalid_season", "message": "请输入春、夏、秋、冬或对应英文季节。"}}
    return {"ok": True, "season": key, "tips": tips[key], "notice": "一般季节性提示，不代表目标城市当前天气。"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
