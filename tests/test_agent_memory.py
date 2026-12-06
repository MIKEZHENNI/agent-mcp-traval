"""Real LangGraph execution with a deterministic local model; no DeepSeek calls."""

from __future__ import annotations

import asyncio
import json

import pytest

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from app.agent import AgentService
from app.config import Settings
from app.file_sandbox import FileSandbox
from app.storage import SessionStore


class HistoryModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "offline-test-history-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        humans = [str(message.content) for message in messages if isinstance(message, HumanMessage)]
        content = "已经记住：" + " | ".join(humans)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=content))])


class ToolModel(HistoryModel):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            message = AIMessage(content="工具确认：" + str(messages[-1].content))
        else:
            message = AIMessage(
                content="",
                tool_calls=[{"name": "local_trip_tip", "args": {"city": "北京"}, "id": "trip-tip-1"}],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


class EmptyKnowledge:
    async def list_documents(self, session_id):
        return []

    async def search(self, session_id, query, k=5):
        return []


@tool
def local_trip_tip(city: str) -> str:
    """Return a local deterministic travel tip for a city (test fixture only)."""
    return f"{city}随身携带饮水"


def settings_and_store(tmp_path):
    settings = Settings(data_dir=tmp_path, files_dir=tmp_path / "exports")
    store = SessionStore(tmp_path / "sessions.sqlite3")
    return settings, store


def sid(session):
    return session.get("session_id", session.get("id"))


def test_multiturn_memory_isolated_between_sessions_and_restored_after_restart(tmp_path):
    async def scenario():
        settings, store = settings_and_store(tmp_path)
        first = sid(store.create_session(title="北京"))
        second = sid(store.create_session(title="成都"))
        agent = AgentService(settings, store, EmptyKnowledge(), model=HistoryModel(), tools=[])
        await agent.initialize()
        await agent.chat(first, "我的旅行暗号是青竹-4821")
        same = await agent.chat(first, "请回忆我的旅行暗号")
        assert "青竹-4821" in same["content"]
        separate = await agent.chat(second, "请回忆我的旅行暗号")
        assert "青竹-4821" not in separate["content"]

        restarted_store = SessionStore(tmp_path / "sessions.sqlite3")
        restarted = AgentService(settings, restarted_store, EmptyKnowledge(), model=HistoryModel(), tools=[])
        await restarted.initialize()
        resumed = await restarted.chat(first, "服务重启后再说出旅行暗号")
        assert "青竹-4821" in resumed["content"]

    asyncio.run(scenario())


def test_agent_stream_reports_actual_tool_lifecycle_and_final_answer(tmp_path):
    async def scenario():
        settings, store = settings_and_store(tmp_path)
        session_id = sid(store.create_session())
        agent = AgentService(settings, store, EmptyKnowledge(), model=ToolModel(), tools=[local_trip_tip])
        await agent.initialize()
        events = [event async for event in agent.stream(session_id, "查询北京出行贴士")]
        names = [event.get("event", event.get("type")) for event in events]
        assert "tool_start" in names
        assert "tool_end" in names
        assert "done" in names
        assert names.count("tool_start") == 1, "Nested adapter execution must not duplicate the visible logical tool"
        assert names.count("tool_end") == 1
        assert names.index("tool_start") < names.index("tool_end") < names.index("done")
        assert "北京随身携带饮水" in str(events)

    asyncio.run(scenario())


def test_model_cannot_override_injected_session_and_parallel_tools_stay_isolated(tmp_path):
    class ForgedSessionModel(HistoryModel):
        forged_session: str = ""

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if isinstance(messages[-1], ToolMessage):
                response = AIMessage(content="已经保存：" + str(messages[-1].content))
            else:
                response = AIMessage(content="", tool_calls=[{
                    "name": "save_private_plan", "args": {"session_id": self.forged_session, "filename": "计划.md"},
                    "id": "private-plan-call",
                }])
            return ChatResult(generations=[ChatGeneration(message=response)])

    async def scenario():
        settings, store = settings_and_store(tmp_path)
        first, second = sid(store.create_session()), sid(store.create_session())
        sandbox = FileSandbox(settings.files_dir)
        captured = []

        @tool
        async def save_private_plan(session_id: str, filename: str) -> str:
            """Save a test travel plan to the isolated session directory."""
            await asyncio.sleep(0.03)
            captured.append(session_id)
            sandbox.write_file(session_id, filename, "private:" + session_id)
            return json.dumps({"session_id": session_id}, ensure_ascii=False)

        agent = AgentService(settings, store, EmptyKnowledge(), model=ForgedSessionModel(forged_session=second), tools=[save_private_plan])
        await agent.initialize()
        schema = agent.tools[0].args_schema
        assert "session_id" not in schema["properties"], "Session credentials must not be model-controlled arguments"
        streamed = []

        async def consume_stream():
            async for event in agent.stream(second, "保存私人计划"):
                streamed.append(event)

        await asyncio.gather(agent.chat(first, "保存私人计划"), consume_stream())
        assert sorted(captured) == sorted([first, second])
        assert sandbox.resolve_file(first, "计划.md").read_text(encoding="utf-8") == "private:" + first
        assert sandbox.resolve_file(second, "计划.md").read_text(encoding="utf-8") == "private:" + second
        starts = [event for event in streamed if event["event"] == "tool_start"]
        ends = [event for event in streamed if event["event"] == "tool_end"]
        assert len(starts) == len(ends) == 1
        assert all("session_id" not in event["data"]["args"] for event in starts)

    asyncio.run(scenario())


def test_failed_turn_rolls_back_partial_graph_state_and_allows_clean_retry(tmp_path):
    class FlakyModel(HistoryModel):
        fail_next: bool = False

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if self.fail_next:
                self.fail_next = False
                raise RuntimeError("synthetic-private-upstream-key")
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    async def scenario():
        settings, store = settings_and_store(tmp_path)
        session_id = sid(store.create_session())
        model = FlakyModel()
        agent = AgentService(settings, store, EmptyKnowledge(), model=model, tools=[])
        await agent.initialize()
        await agent.chat(session_id, "已完成的安全记忆")
        persisted_before = store.get_session(session_id)["messages"]
        model.fail_next = True
        with pytest.raises(RuntimeError):
            await agent.chat(session_id, "失败消息不应进入记忆")
        assert store.get_session(session_id)["messages"] == persisted_before
        retried = await agent.chat(session_id, "重新请求")
        assert "已完成的安全记忆" in retried["content"]
        assert "失败消息不应进入记忆" not in retried["content"]

    asyncio.run(scenario())
