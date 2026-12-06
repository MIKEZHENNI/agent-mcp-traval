"""MCP discovery through real STDIO/SSE/Streamable HTTP sessions."""
from __future__ import annotations

import asyncio
import json
import os
import sys

from langchain_mcp_adapters.client import MultiServerMCPClient

from app.config import BASE_DIR, Settings
from app.errors import AppError


class MCPGateway:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = None
        self.tools = []
        self.status = {}
        self.server_for_tool = {}

    def load_connections(self) -> dict:
        if self.settings.mcp_config.exists():
            try:
                payload = json.loads(self.settings.mcp_config.read_text(encoding="utf-8-sig"))
                connections = payload.get("mcpServers", payload)
            except (ValueError, OSError):
                raise AppError("invalid_mcp_config", "MCP 配置文件不是有效 JSON。", 503) from None
        else:
            connections = {name: {"command": "{python}", "args": ["-m", f"mcp_servers.{module}"], "transport": "stdio"}
                           for name, module in (("weather", "weather"), ("files", "files"), ("maps", "maps"))}
        for connection in connections.values():
            if connection.get("transport") == "stdio":
                if connection.get("command") in {"{python}", "${PYTHON}", "python", "python.exe"}:
                    connection["command"] = sys.executable
                connection.setdefault("cwd", str(BASE_DIR))
                connection["env"] = {
                    **os.environ, **connection.get("env", {}),
                    "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                    "PYTHONPATH": str(BASE_DIR), "EXPORT_DIR": str(self.settings.files_dir),
                }
        return connections

    async def initialize(self):
        connections = self.load_connections()
        self.client = MultiServerMCPClient(connections)

        async def discover(name):
            try:
                tools = await asyncio.wait_for(self.client.get_tools(server_name=name), timeout=35)
                self.status[name] = {"status": "connected", "transport": connections[name]["transport"], "tools": len(tools)}
                for tool in tools:
                    self.server_for_tool[tool.name] = name
                return tools
            except Exception:
                self.status[name] = {"status": "unavailable", "transport": connections[name].get("transport", "unknown"), "message": "MCP 服务连接失败，请检查启动命令和网络。"}
                return []

        results = await asyncio.gather(*(discover(name) for name in connections))
        self.tools = [tool for tools in results for tool in tools]
        return self.tools

    async def close(self):
        # get_tools() creates a context-managed MCP session for every call.
        # There are no persistent sessions, subprocesses or cleanup() API to close.
        self.tools = []
