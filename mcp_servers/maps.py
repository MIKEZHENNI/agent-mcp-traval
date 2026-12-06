"""OpenStreetMap/OSRM and optional Amap MCP server."""
from mcp.server.fastmcp import FastMCP

from app.config import Settings
from app.errors import public_error
from app.external import TravelProviders

mcp = FastMCP("TravelMaps")
providers = TravelProviders(Settings.from_env())


@mcp.tool()
async def search_places(query: str, city: str = "") -> dict:
    """搜索真实地点、地址、经纬度和地图链接。可指定城市减少歧义；默认使用 OpenStreetMap，配置高德 Key 后使用高德。"""
    try:
        return await providers.search_places(query, city)
    except Exception as exc:
        return {"ok": False, "error": public_error(exc)}


@mcp.tool()
async def plan_route(origin: str, destination: str, mode: str = "driving") -> dict:
    """规划包含城市的起终点路线，返回距离、估计时间与地图链接。默认 driving 驾车，不含实时交通；walking 步行需配置高德 Key。"""
    try:
        return await providers.plan_route(origin, destination, mode)
    except Exception as exc:
        return {"ok": False, "error": public_error(exc)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
