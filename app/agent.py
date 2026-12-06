"""Durable travel graph for free-form chat and human-reviewed itineraries."""
from __future__ import annotations

import asyncio
import copy
import json
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from zoneinfo import ZoneInfo
from filelock import FileLock, Timeout as LockTimeout

from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, messages_from_dict, messages_to_dict
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode
from langgraph.types import Command

from app.config import BASE_DIR, Settings
from app.errors import AppError, public_error, redact
from app.mcp_gateway import MCPGateway
from app.context import compact_result, content_text, encode, model_history
from app import planning
from app.file_sandbox import FileSandbox
from app.storage import validate_session_id

CURRENT_SESSION: ContextVar[str] = ContextVar("travel_session", default="")


class AgentService:
    def __init__(self, settings, store, knowledge, gateway=None, model=None, tools=None):
        self.settings, self.store, self.knowledge = settings, store, knowledge
        self.gateway = gateway or MCPGateway(settings)
        self.model = model
        self._provided_tools = tools
        self.tools = []
        self.graph = None
        self.checkpoint_path = str(store.path.with_suffix(".checkpoints.sqlite3"))
        self._locks = {}
        self.last_model_success = None
        self.initialization_error = None

    @asynccontextmanager
    async def lock(self, session_id: str):
        validate_session_id(session_id)
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            # The CLI and web server may operate on the same checkpoint file.
            guard = FileLock(self.settings.data_dir / f"{session_id}.lock", timeout=0)
            try:
                guard.acquire()
            except LockTimeout:
                raise AppError("session_busy", "该旅程正在处理另一条请求，请稍后重试。", 409) from None
            try:
                yield
            finally:
                guard.release()

    async def initialize(self):
        raw_tools = self._provided_tools
        if raw_tools is None:
            raw_tools = await self.gateway.initialize()
        self.tools = [self._wrap_tool(tool) for tool in raw_tools]

        async def knowledge_search(query: str, k: int = 5) -> str:
            """检索用户上传到当前会话的私有旅行资料。涉及资料、预算、偏好或用户文档时优先调用；引用返回的资料标签与来源，切勿当作实时信息。"""
            try:
                matches = await self.knowledge.search(CURRENT_SESSION.get(), query, k)
                return compact_result("knowledge_search", encode({"ok": True, "matches": matches}))
            except Exception as exc:
                return json.dumps({"ok": False, "error": public_error(exc)}, ensure_ascii=False)

        self.tools.append(StructuredTool.from_function(coroutine=knowledge_search, name="knowledge_search", description=knowledge_search.__doc__))
        if self.model is None:
            if not self.settings.deepseek_api_key:
                self.initialization_error = "缺少 DEEPSEEK_API_KEY，请配置 .env 后重启服务。"
                return
            try:
                self.model = init_chat_model(
                    model="deepseek:deepseek-flash",
                    api_key=self.settings.deepseek_api_key,
                    base_url=self.settings.deepseek_base_url or None,
                    timeout=self.settings.request_timeout,
                    max_retries=1,
                    streaming=True,
                )
            except Exception:
                self.initialization_error = "聊天模型初始化失败，请检查 DeepSeek 配置与依赖。"
                return
        read_tools = [t for t in self.tools if t.name in {"query_weather", "search_places", "plan_route", "knowledge_search", "get_weather_tips"}]
        chat_model = self.model.bind_tools(self.tools)
        planner_model = self.model.bind_tools(read_tools)

        async def assistant(state):
            response = await chat_model.ainvoke(self._prompt(state))
            return {"messages": [response]}

        async def planner(state):
            instruction = (
                "你是行程规划师。依据用户最新意见逐日拆解活动、用餐、住宿与交通，计入全程开支。"
                "需要天气、地点、实际路线或用户资料时先用只读工具查证。工具失败时只给标明估算的安排。"
                "每个 task 的 travel_minutes 表示前往该活动的一段交通时间。引用路线工具时复制其 route_ref。"
                "最后只输出符合下列 schema 的 JSON。\n" + encode(planning.Itinerary.model_json_schema())
                + "\n已识别约束（元、天、分钟）：" + encode(state["limits"])
                + "\n上轮校验意见：" + encode(state["issues"][:8])[:1800]
                + "\n上轮草案摘录：" + state["outline"][:1800]
            )
            response = await planner_model.ainvoke(self._prompt(state, instruction))
            if response.tool_calls:
                return {"messages": [response], "decision": "research"}
            return {"draft": planning.read_draft(content_text(response.content)), "attempt": state["attempt"] + 1, "decision": "critic"}

        def export(state):
            sandbox = FileSandbox(self.settings.files_dir)
            session = CURRENT_SESSION.get()
            name, outline = state["filename"], state["outline"]
            path = sandbox.resolve_file(session, name)
            # A retry after a crash may find the already approved, identical export.
            if path.is_file() and path.read_bytes() == outline.encode():
                url = sandbox.download_url(session, name)
            else:
                url = sandbox.write_file(session, name, outline)["download_url"]
            return {"messages": [AIMessage(content=f"已保存确认的行程。[下载 Markdown]({url})")]}

        graph = StateGraph(planning.TripState)
        graph.add_node("assistant", assistant)
        graph.add_node("tools", ToolNode(self.tools))
        graph.add_node("start_plan", planning.start_plan)
        graph.add_node("planner", planner)
        graph.add_node("research", ToolNode(read_tools))
        graph.add_node("critic", planning.critic)
        graph.add_node("preview", planning.preview)
        graph.add_node("review", planning.review)
        graph.add_node("export", export)
        graph.add_node("blocked", planning.blocked)
        graph.add_conditional_edges(START, lambda s: "start_plan" if planning.is_itinerary(s["messages"][-1].content) else "assistant")
        graph.add_conditional_edges("assistant", lambda s: "tools" if s["messages"][-1].tool_calls else END)
        graph.add_edge("tools", "assistant")
        graph.add_edge("start_plan", "planner")
        graph.add_conditional_edges("planner", lambda s: "research" if s["decision"] == "research" else "critic")
        graph.add_edge("research", "planner")
        graph.add_conditional_edges("critic", planning.after_critic)
        graph.add_edge("preview", "review")
        graph.add_conditional_edges("review", lambda s: END if s["decision"] == "end" else s["decision"])
        graph.add_edge("blocked", END)
        graph.add_edge("export", END)
        self.graph = graph

    def _prompt(self, state, instruction=""):
        path = BASE_DIR / "agent_prompts.txt"
        prompt = path.read_text(encoding="utf-8") if path.exists() else "你是专业的中文旅行助手。对天气、地点与路线使用工具获取真实信息，失败时明确告知，不编造。"
        now = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M %Z")
        return [SystemMessage(content=f"{prompt}\n当前北京时间：{now}。\n{instruction}"), *model_history(state["messages"])]

    def _wrap_tool(self, tool):
        # UUID is injected by the server, never accepted from model-generated arguments.
        schema = copy.deepcopy(tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else tool.args_schema)
        inject_session = "session_id" in schema.get("properties", {})
        if inject_session:
            schema["properties"].pop("session_id")
            schema["required"] = [field for field in schema.get("required", []) if field != "session_id"]
        schema["additionalProperties"] = False

        async def invoke(**kwargs):
            kwargs = {key: value for key, value in kwargs.items() if key in schema.get("properties", {})}
            if inject_session:
                kwargs["session_id"] = CURRENT_SESSION.get()
            try:
                result = await asyncio.wait_for(tool.ainvoke(kwargs), timeout=self.settings.request_timeout + 25)
                return compact_result(tool.name, redact(content_text(result)))
            except Exception as exc:
                return json.dumps({"ok": False, "error": public_error(exc)}, ensure_ascii=False)

        return StructuredTool.from_function(name=tool.name, description=tool.description or tool.name, args_schema=schema, coroutine=invoke)

    def _result(self, session_id, messages, previous_count: int):
        content = ""
        for message in reversed(messages):
            if isinstance(message, AIMessage) and not message.tool_calls:
                content = redact(content_text(message.content))
                break
        tool_calls, sources = [], []
        calls = {}
        for message in messages[previous_count:]:
            if isinstance(message, AIMessage):
                for call in message.tool_calls:
                    calls[call["id"]] = call
            if isinstance(message, ToolMessage):
                call = calls.get(message.tool_call_id, {})
                text = redact(content_text(message.content))
                tool_calls.append({"name": call.get("name", message.name or "tool"), "args": {key: value for key, value in call.get("args", {}).items() if key != "session_id"}, "result": text})
                try:
                    payload = json.loads(text)
                    if isinstance(payload, dict) and payload.get("source"):
                        sources.append({"title": payload.get("provider", "数据来源"), "url": payload["source"]})
                    for match in payload.get("matches", []) if isinstance(payload, dict) else []:
                        sources.append({"title": match.get("title"), "citation": match.get("citation"), "document_id": match.get("document_id")})
                except (ValueError, TypeError):
                    pass
        return {"session_id": session_id, "thread_id": session_id, "content": content, "tool_calls": tool_calls, "sources": sources}

    async def _events(self, session_id, message, review_id):
        if self.graph is None:
            raise AppError("model_not_ready", self.initialization_error or "聊天模型暂不可用。", 503)
        async with self.lock(session_id), AsyncSqliteSaver.from_conn_string(self.checkpoint_path) as saver:
            session = self.store.get_session(session_id)
            head, pending = self.store.graph_head(session_id)
            if review_id is not None and review_id != pending:
                raise AppError("stale_review", "行程大纲已更新，请重新打开旅程确认当前版本。", 409)
            if message in {planning.CONFIRM, planning.CANCEL} and not pending:
                raise AppError("no_review", "当前没有待确认的行程。", 409)
            graph = self.graph.compile(checkpointer=saver)
            current = {"configurable": {"thread_id": session_id, "checkpoint_ns": ""}, "recursion_limit": 48}
            # Start at the committed boundary even if a previous request died mid-node.
            config = {**current, "configurable": {**current["configurable"], "checkpoint_id": head or "initial"}}
            if pending:
                saved = await saver.aget_tuple(config)
                if saved is None:
                    raise AppError("checkpoint_missing", "找不到待确认大纲的检查点。", 503)
                if any(channel != "__interrupt__" for _, channel, _ in saved.pending_writes or ()):
                    # A failed resume can leave a cached decision on the old
                    # interrupt. Fork the committed preview without replaying it.
                    fork = await graph.aupdate_state(config, {"outline": saved.checkpoint["channel_values"]["outline"]}, as_node="preview")
                    paused = await graph.ainvoke(None, fork)
                    pending = paused["__interrupt__"][0].id
                    config = current
                inputs = Command(resume={pending: message})
            else:
                legacy = messages_from_dict(session["messages"]) if not head else []
                for i, msg in enumerate(legacy):
                    if isinstance(msg, ToolMessage):
                        legacy[i] = msg.model_copy(update={"content": compact_result(msg.name, content_text(msg.content)), "artifact": None})
                inputs = {"messages": [*legacy, HumanMessage(content=message)]}
            token = CURRENT_SESSION.set(session_id)
            try:
                yield {"event": "session", "data": {"session_id": session_id, "thread_id": session_id}}
                visible_tool_runs = set()
                async with asyncio.timeout(self.settings.chat_timeout):
                    async for event in graph.astream_events(inputs, config, version="v2"):
                        kind, data = event["event"], event.get("data", {})
                        if kind == "on_chat_model_end":
                            self.last_model_success = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
                        elif kind == "on_chain_end" and event["name"] == "critic":
                            issues = data.get("output", {}).get("issues", [])
                            yield {"event": "plan_check", "data": {"passed": not issues, "issues": issues[:3]}}
                        elif kind == "on_tool_start":
                            if not any(parent in visible_tool_runs for parent in event.get("parent_ids", [])):
                                visible_tool_runs.add(event["run_id"])
                                arguments = data.get("input", {})
                                if isinstance(arguments, dict):
                                    arguments = {key: value for key, value in arguments.items() if key != "session_id"}
                                yield {"event": "tool_start", "data": {"name": event["name"], "args": arguments}}
                        elif kind == "on_tool_end":
                            if event["run_id"] in visible_tool_runs:
                                visible_tool_runs.discard(event["run_id"])
                                output = data.get("output")
                                text = content_text(output.content if isinstance(output, ToolMessage) else output)
                                yield {"event": "tool_end", "data": {"name": event["name"], "result": redact(text)}}
                        elif kind == "on_chat_model_stream" and event.get("metadata", {}).get("langgraph_node") == "assistant":
                            chunk = data.get("chunk")
                            text = content_text(getattr(chunk, "content", ""))
                            if text:
                                yield {"event": "token", "data": {"text": redact(text)}}
                snapshot = await graph.aget_state(current)
                messages = snapshot.values["messages"]
                pending = next((item.id for item in snapshot.interrupts), None)
                self.store.commit_turn(session_id, messages_to_dict(messages), snapshot.config["configurable"]["checkpoint_id"], pending, message)
                result = self._result(session_id, messages, len(session["messages"]))
                yield {"event": "done", "data": {**result, "review_id": pending}}
            finally:
                CURRENT_SESSION.reset(token)

    async def chat(self, session_id: str, message: str, review_id=None) -> dict:
        async with aclosing(self._events(session_id, message, review_id)) as events:
            async for event in events:
                if event["event"] == "done":
                    return event["data"]

    async def stream(self, session_id: str, message: str, review_id=None):
        try:
            async with aclosing(self._events(session_id, message, review_id)) as events:
                async for event in events:
                    yield event
        except Exception as exc:
            yield {"event": "error", "data": public_error(exc)}

    async def forget(self, session_id):
        async with AsyncSqliteSaver.from_conn_string(self.checkpoint_path) as saver:
            await saver.setup()
            await saver.adelete_thread(session_id)

    async def close(self):
        await self.gateway.close()
