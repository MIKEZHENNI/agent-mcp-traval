"""FastAPI API and same-origin, zero-build Chinese frontend."""
from __future__ import annotations

import inspect
import json
from contextlib import asynccontextmanager
from typing import Callable

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent import AgentService, content_text
from app.config import BASE_DIR, Settings
from app.errors import AppError, public_error
from app.file_sandbox import FileSandbox
from app.knowledge import KnowledgeService
from app.mcp_gateway import MCPGateway
from app.storage import SessionStore, validate_session_id


class Runtime:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = SessionStore(settings.data_dir / "travel.sqlite3")
        self.files = FileSandbox(settings.files_dir)
        self.knowledge = KnowledgeService(settings, self.store)
        self.gateway = MCPGateway(settings)
        self.agent = AgentService(settings, self.store, self.knowledge, gateway=self.gateway)

    async def initialize(self):
        await self.agent.initialize()

    async def close(self):
        await self.agent.close()
        await self.knowledge.close()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ChatRequest(StrictModel):
    message: str = Field(min_length=1, max_length=12000)
    review_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    session_id: str | None = None
    thread_id: str | None = None

    @field_validator("session_id", "thread_id")
    @classmethod
    def valid_id(cls, value):
        if value is not None:
            validate_session_id(value)
        return value

    @model_validator(mode="after")
    def matching_ids(self):
        if self.review_id and not (self.session_id or self.thread_id):
            raise ValueError("确认大纲需要会话 ID。")
        if self.session_id and self.thread_id and self.session_id != self.thread_id:
            raise ValueError("session_id 和 thread_id 必须一致。")
        return self


class SessionRequest(StrictModel):
    title: str = Field(default="新旅程", min_length=1, max_length=80)


class TextRequest(StrictModel):
    session_id: str
    title: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=400000)


class SearchRequest(StrictModel):
    session_id: str
    query: str = Field(min_length=1, max_length=3000)
    k: int = Field(default=5, ge=1, le=10, strict=True)


def create_app(settings: Settings | None = None, service_factory: Callable | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(application):
        runtime = (service_factory or Runtime)(settings)
        if inspect.isawaitable(runtime):
            runtime = await runtime
        application.state.runtime = runtime
        if hasattr(runtime, "initialize"):
            result = runtime.initialize()
            if inspect.isawaitable(result):
                await result
        try:
            yield
        finally:
            if hasattr(runtime, "close"):
                result = runtime.close()
                if inspect.isawaitable(result):
                    await result

    application = FastAPI(title="行旅 · 智能出行 Agent", version="1.0.0", lifespan=lifespan)

    @application.exception_handler(AppError)
    async def app_error_handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content={"error": public_error(exc)})

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(request, exc):
        # Pydantic's raw errors include submitted values; never reflect keys/text.
        fields = [".".join(str(part) for part in item["loc"]) for item in exc.errors()]
        return JSONResponse(status_code=422, content={"error": {"code": "validation_error", "message": "请求参数格式不正确，请检查输入长度、会话 ID 与必填字段。", "fields": fields}})

    @application.exception_handler(Exception)
    async def unexpected_error_handler(request, exc):
        return JSONResponse(status_code=503, content={"error": public_error(exc)})

    def runtime(request):
        return request.app.state.runtime

    def resolve_session(body, rt):
        session_id = body.session_id or body.thread_id
        if session_id:
            rt.store.get_session(session_id)
            return session_id
        return rt.store.create_session()["id"]

    @application.get("/api/health")
    async def health(request: Request, check: bool = False):
        rt = runtime(request)
        kb = rt.knowledge
        milvus = await kb.probe() if check and hasattr(kb, "probe") else {"status": getattr(kb, "connection_status", "not_checked")}
        gateway = getattr(rt, "gateway", None)
        agent = rt.agent
        graph_ready = getattr(agent, "graph", None) is not None
        return {
            "status": "ok" if graph_ready else "degraded", "configured": settings.configured(),
            "models": {
                "chat": {"name": settings.model_name, "status": "verified" if getattr(agent, "last_model_success", None) else ("configured" if settings.deepseek_api_key else "not_configured"), "last_success": getattr(agent, "last_model_success", None)},
                "embedding": {"name": settings.embedding_model, "dimension": settings.embedding_dimension, "status": "configured" if settings.siliconflow_api_key else "not_configured"},
            },
            "agent_ready": graph_ready,
            "mcp": getattr(gateway, "status", {}), "milvus": milvus,
            "notice": "configured 仅表示配置存在；verified 表示本进程已成功调用，Milvus 检测可使用 ?check=true。",
        }

    @application.get("/api/tools")
    async def tools(request: Request):
        rt = runtime(request)
        return {"tools": [{"name": tool.name, "description": tool.description, "server": getattr(getattr(rt, "gateway", None), "server_for_tool", {}).get(tool.name, "knowledge"),
                           "input_schema": tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else tool.args_schema} for tool in getattr(rt.agent, "tools", [])]}

    @application.post("/api/sessions", status_code=201)
    async def new_session(request: Request, body: SessionRequest | None = None):
        return runtime(request).store.create_session(body.title if body else "新旅程")

    @application.get("/api/sessions")
    async def sessions(request: Request):
        return {"sessions": runtime(request).store.list_sessions()}

    @application.get("/api/sessions/{session_id}")
    async def get_session(session_id: str, request: Request):
        session = runtime(request).store.get_session(session_id)
        messages = []
        for message in session["messages"]:
            kind, data = message.get("type"), message.get("data", {})
            if kind == "human":
                messages.append({"role": "user", "content": content_text(data.get("content", ""))})
            elif kind == "ai" and not data.get("tool_calls") and content_text(data.get("content", "")):
                messages.append({"role": "assistant", "content": content_text(data.get("content", ""))})
        return {**session, "messages": messages}

    @application.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str, request: Request):
        rt = runtime(request)
        rt.store.get_session(session_id)
        lock = rt.agent.lock(session_id) if hasattr(rt.agent, "lock") else None

        async def remove():
            for document in rt.store.list_documents(session_id):
                await rt.knowledge.delete_document(session_id, document["id"])
            if hasattr(rt.agent, "forget"):
                await rt.agent.forget(session_id)
            rt.store.delete_session(session_id)

        if lock:
            async with lock:
                await remove()
        else:
            await remove()
        return {"deleted": True, "session_id": session_id}

    @application.post("/chat")
    @application.post("/api/chat")
    async def chat(body: ChatRequest, request: Request):
        rt = runtime(request)
        return await rt.agent.chat(resolve_session(body, rt), body.message, review_id=body.review_id)

    @application.post("/api/chat/stream")
    async def stream(body: ChatRequest, request: Request):
        rt = runtime(request)
        session_id = resolve_session(body, rt)

        async def generate():
            try:
                async for event in rt.agent.stream(session_id, body.message, review_id=body.review_id):
                    yield f"event: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
            except Exception as exc:
                yield f"event: error\ndata: {json.dumps(public_error(exc), ensure_ascii=False)}\n\n"

        return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @application.post("/api/knowledge/documents", status_code=201)
    async def upload_document(request: Request, session_id: str = Form(...), file: UploadFile = File(...)):
        rt = runtime(request)
        rt.store.get_session(session_id)
        try:
            data = await file.read(settings.max_upload_bytes + 1)
            if len(data) > settings.max_upload_bytes:
                raise AppError("upload_too_large", "上传文件不能超过 10 MB。", 413)
            return await rt.knowledge.add_file(session_id, file.filename or "document.txt", data)
        finally:
            await file.close()

    @application.post("/api/knowledge/text", status_code=201)
    async def add_text(body: TextRequest, request: Request):
        return await runtime(request).knowledge.add_text(body.session_id, body.title, body.text)

    @application.get("/api/knowledge/documents")
    async def documents(request: Request, session_id: str = Query(...)):
        return {"documents": await runtime(request).knowledge.list_documents(session_id)}

    @application.post("/api/knowledge/search")
    async def search_knowledge(body: SearchRequest, request: Request):
        return {"matches": await runtime(request).knowledge.search(body.session_id, body.query, body.k)}

    @application.delete("/api/knowledge/documents/{document_id}")
    async def delete_document(document_id: str, request: Request, session_id: str = Query(...)):
        await runtime(request).knowledge.delete_document(session_id, document_id)
        return {"deleted": True, "document_id": document_id}

    @application.get("/api/files")
    async def files(request: Request, session_id: str = Query(...)):
        rt = runtime(request)
        rt.store.get_session(session_id)
        sandbox = getattr(rt, "files", None) or FileSandbox(settings.files_dir)
        return {"files": sandbox.list_files(session_id)}

    @application.get("/api/files/{session_id}/{filename}")
    async def download_file(session_id: str, filename: str, request: Request):
        rt = runtime(request)
        rt.store.get_session(session_id)
        sandbox = getattr(rt, "files", None) or FileSandbox(settings.files_dir)
        path = sandbox.resolve_file(session_id, filename)
        if not path.is_file():
            raise AppError("file_not_found", "导出文件不存在。", 404)
        return FileResponse(path, filename=path.name, media_type="application/octet-stream")

    frontend = BASE_DIR / "frontend"
    frontend.mkdir(exist_ok=True)
    application.mount("/static", StaticFiles(directory=frontend), name="static")

    @application.get("/", include_in_schema=False)
    async def index():
        return FileResponse(frontend / "index.html")

    return application


app = create_app()
