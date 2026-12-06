"""Session-scoped file export MCP server."""
from mcp.server.fastmcp import FastMCP

from app.config import Settings
from app.errors import public_error
from app.file_sandbox import FileSandbox

mcp = FastMCP("TravelFiles")
sandbox = FileSandbox(Settings.from_env().files_dir)


@mcp.tool()
def write_file(session_id: str, filename: str, content: str) -> dict:
    """将用户明确要求保存的行程写入当前会话 UTF-8 文件，返回下载链接。filename 只能为 .md/.txt/.json/.csv 单文件名，禁止覆盖已有文件。"""
    try:
        return {"ok": True, **sandbox.write_file(session_id, filename, content)}
    except Exception as exc:
        return {"ok": False, "error": public_error(exc)}


@mcp.tool()
def list_files(session_id: str) -> dict:
    """列出当前会话已保存的旅行文件和下载链接。"""
    try:
        return {"ok": True, "files": sandbox.list_files(session_id)}
    except Exception as exc:
        return {"ok": False, "error": public_error(exc)}


if __name__ == "__main__":
    mcp.run(transport="stdio")
