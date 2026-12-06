"""Real state graph, SQLite checkpoints and file exports with an offline planner."""
import asyncio
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agent import AgentService
from app.context import compact_result, encode, model_history
from app.errors import AppError
from app.planning import is_itinerary, limits_from
from tests.test_agent_memory import EmptyKnowledge, HistoryModel, settings_and_store


class PlannerModel(HistoryModel):
    costs: list[int]
    calls: int = 0
    fail_next: bool = False

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("offline planner failure")
        self.calls += 1
        cost = self.costs[min(self.calls, len(self.costs)) - 1]
        day = {"tasks": [{"task": "博物馆和午休", "cost_yuan": cost, "travel_minutes": 30, "activity_minutes": 90}]}
        draft = {"title": "北京慢游", "days": [day, day, day]}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=encode(draft)))])


def test_replan_review_edit_restart_and_export(tmp_path):
    async def scenario():
        settings, store = settings_and_store(tmp_path)
        sid = store.create_session()["id"]
        model = PlannerModel(costs=[1200, 700, 300])
        agent = AgentService(settings, store, EmptyKnowledge(), model=model, tools=[])
        await agent.initialize()
        events = [e async for e in agent.stream(sid, "北京 3 天预算 3000 元带老人")]
        first = events[-1]["data"]
        assert model.calls == 2 and first["review_id"] and "2100 元" in first["content"]
        assert [e["data"]["passed"] for e in events if e["event"] == "plan_check"] == [False, True]
        assert not any(e["event"] == "token" for e in events)
        assert not list(settings.files_dir.rglob("*.md"))
        await agent.close()

        agent = AgentService(settings, store, EmptyKnowledge(), model=model, tools=[])
        await agent.initialize()
        with pytest.raises(AppError, match="大纲已更新"):
            await agent.chat(store.create_session()["id"], "确认导出", first["review_id"])
        updated = await agent.chat(sid, "预算改为 1000 元", first["review_id"])
        assert updated["review_id"] != first["review_id"] and "900 元" in updated["content"]
        with pytest.raises(AppError, match="大纲已更新"):
            await agent.chat(sid, "确认导出", first["review_id"])
        assert not list(settings.files_dir.rglob("*.md"))
        result = await agent.chat(sid, "确认导出", updated["review_id"])
        assert result["review_id"] is None and "下载 Markdown" in result["content"]
        [output] = (settings.files_dir / sid).glob("*.md")
        assert output.read_text(encoding="utf8") == updated["content"].split("\n\n请回复")[0]
        with pytest.raises(AppError):
            await agent.chat(sid, "确认导出")
        await agent.close()
    asyncio.run(scenario())


def test_time_limit_stops_replanning_and_cancel_has_no_side_effect(tmp_path):
    async def scenario():
        settings, store = settings_and_store(tmp_path)
        model = PlannerModel(costs=[5])
        agent = AgentService(settings, store, EmptyKnowledge(), model=model, tools=[])
        await agent.initialize()
        sid = store.create_session()["id"]
        blocked = await agent.chat(sid, "北京三天旅行，每天不超过1小时")
        assert model.calls == 3 and "超过 60 分钟" in blocked["content"] and not blocked["review_id"]
        preview = await agent.chat(sid, "北京三天旅行，每天不超过3小时")
        assert preview["review_id"]
        canceled = await agent.chat(sid, "取消规划")
        assert not canceled["review_id"] and "已取消" in canceled["content"]
        assert not list(settings.files_dir.rglob("*.md"))
        await agent.close()
    asyncio.run(scenario())


def test_failed_revision_preserves_last_review_for_retry(tmp_path):
    async def scenario():
        settings, store = settings_and_store(tmp_path)
        model = PlannerModel(costs=[900, 600])
        agent = AgentService(settings, store, EmptyKnowledge(), model=model, tools=[])
        sid = store.create_session()["id"]
        await agent.initialize()
        first = await agent.chat(sid, "北京三天预算三千，帮我安排行程")
        pending = first["review_id"]
        model.fail_next = True
        with pytest.raises(RuntimeError, match="offline planner failure"):
            await agent.chat(sid, "预算改为 2000 元", pending)
        assert store.get_session(sid)["review_id"] == pending
        revised = await agent.chat(sid, "预算改为 1900 元", pending)
        assert revised["review_id"] and revised["review_id"] != pending
        assert "总预算 1900 元" in revised["content"]
        assert not list(settings.files_dir.rglob("*.md"))
        await agent.close()
    asyncio.run(scenario())


def test_model_context_bounds_complete_tool_pairs_and_keeps_early_request():
    messages = [HumanMessage(content="带老人，每天车程不超过2小时")]
    for i in range(20):
        messages.extend([HumanMessage(content=f"问题{i}"), AIMessage(content="", tool_calls=[
            {"name": "search_places", "id": str(i), "args": {"query": "景点"}}]),
            ToolMessage(content="景点" * 800, tool_call_id=str(i)), AIMessage(content="建议" * 100)])
    messages.append(HumanMessage(content="调整第三天行程"))
    selected = model_history(messages)
    assert selected[-1].content == messages[-1].content
    assert "带老人" in selected[0].content
    assert sum(len(m.content.encode()) for m in selected) < 24000
    assert {c["id"] for m in selected if isinstance(m, AIMessage) for c in m.tool_calls} == {
        m.tool_call_id for m in selected if isinstance(m, ToolMessage)}
    raw = {"ok": True, "places": [{"name": "景点", "address": "北京", "unused": "x"*2000}], "source": "map"}
    slim = json.loads(compact_result("search_places", encode(raw)))
    assert slim == {"ok": True, "source": "map", "places": [{"name": "景点", "address": "北京"}]}
    assert not is_itinerary("请帮我规划驾车路线")
    assert limits_from("三天，总预算1.2万，每天交通不超过两小时，单段最多30分钟") == {
        "days": 3, "yuan": 12000, "daily_travel": 120, "leg": 30}


def test_critic_uses_queried_route_time_and_chinese_daily_budget():
    from app.planning import critic
    route = {"ok": True, "route_ref": "A → B (driving)", "duration_minutes": 85}
    limits = limits_from("每天预算两百元，每段不超过60分钟")
    assert limits == {"daily_yuan": 200, "leg": 60}
    task = {"task": "游览", "cost_yuan": 250, "activity_minutes": 60, "travel_minutes": 10, "route_ref": route["route_ref"]}
    result = critic({"limits": limits, "draft": {"title": "试行", "days": [{"tasks": [task]}]},
                     "plan_start": 0, "messages": [ToolMessage(content=encode(route), name="plan_route", tool_call_id="route")]})
    assert "交通 85 分钟" in result["outline"]
    assert len(result["issues"]) == 2
