"""Real MCP STDIO subprocesses. Tool calls here deliberately avoid external APIs."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def decoded(result):
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads("".join(part.text for part in result.content if part.type == "text"))


@pytest.mark.local_integration
def test_real_mcp_file_server_lists_calls_and_closes_process(tmp_path, monkeypatch):
    stdio_module = importlib.import_module("mcp.client.stdio")
    real_create = stdio_module._create_platform_compatible_process
    processes = []

    async def track_process(*args, **kwargs):
        process = await real_create(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(stdio_module, "_create_platform_compatible_process", track_process)
    export_dir = tmp_path / "exports"
    bootstrap = (
        "from pathlib import Path; from app.config import Settings; "
        f"Settings.from_env=classmethod(lambda cls: Settings(files_dir=Path({str(export_dir)!r}),data_dir=Path({str(tmp_path)!r}))); "
        "import runpy; runpy.run_module('mcp_servers.files',run_name='__main__')"
    )
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-X", "utf8", "-c", bootstrap],
        cwd=Path(__file__).resolve().parent.parent,
        env={"PYTHONUTF8": "1"},
    )
    session_id = str(uuid4())

    async def scenario():
        async with asyncio.timeout(90):
            async with stdio_client(parameters) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    assert {"write_file", "list_files"}.issubset({tool.name for tool in tools.tools})
                    written = decoded(await session.call_tool("write_file", {
                        "session_id": session_id, "filename": "计划.md", "content": "真实 MCP 传输：北京两日游"
                    }))
                    assert written["ok"] is True
                    assert (export_dir / session_id / "计划.md").read_text(encoding="utf-8") == "真实 MCP 传输：北京两日游"
                    rejected = decoded(await session.call_tool("write_file", {
                        "session_id": session_id, "filename": "../escape.md", "content": "越界尝试"
                    }))
                    assert rejected["ok"] is False
                    listing = decoded(await session.call_tool("list_files", {"session_id": session_id}))
                    assert [entry["filename"] for entry in listing["files"]] == ["计划.md"]
        assert processes and all(process.returncode is not None for process in processes)

    asyncio.run(scenario())


@pytest.mark.local_integration
@pytest.mark.parametrize(
    ("module", "expected", "name", "arguments"),
    [
        ("mcp_servers.weather", {"query_weather", "get_weather_tips"}, "get_weather_tips", {"season": "冬季"}),
        ("mcp_servers.maps", {"search_places", "plan_route"}, "plan_route", {"origin": "北京", "destination": "上海", "mode": "transit"}),
    ],
)
def test_real_mcp_weather_and_map_tools_are_discoverable_without_fake_network(module, expected, name, arguments):
    async def scenario():
        async with asyncio.timeout(90):
            parameters = StdioServerParameters(
                command=sys.executable, args=["-X", "utf8", "-m", module],
                cwd=Path(__file__).resolve().parent.parent, env={"PYTHONUTF8": "1"},
            )
            async with stdio_client(parameters) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    assert expected.issubset({tool.name for tool in tools.tools})
                    result = decoded(await session.call_tool(name, arguments))
                    if name == "get_weather_tips":
                        assert result["ok"] is True and "当前天气" in result["notice"]
                    else:
                        assert result["ok"] is False and result["error"]["code"] == "unsupported_route_mode"

    asyncio.run(scenario())
