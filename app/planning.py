"""Itinerary constraints, model output contract, and deterministic review nodes."""
import json
import re
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import MessagesState
from langgraph.types import interrupt
from pydantic import BaseModel, Field, ValidationError

MAX_ATTEMPTS = 3
CONFIRM = "确认导出"
CANCEL = "取消规划"
NUMBER = r"((?:\d{1,3}(?:,\d{3}){1,3}|\d{1,12})(?:\.\d{1,2})?|[零一二两三四五六七八九十百千万]{1,12})"


def number(value):
    if value[0].isdigit():
        return float(value.replace(",", ""))
    digits = "零一二三四五六七八九"
    value = value.replace("两", "二")
    if "万" in value:
        high, _, low = value.partition("万")
        return number(high or "一") * 10000 + (number(low) if low else 0)
    total = current = 0
    for char in value:
        if char in digits:
            current = digits.index(char)
        else:
            total += (current or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            current = 0
    return total + current


def is_itinerary(text):
    days = re.search(NUMBER + r"\s*(?:天|日游)", text)
    intent = re.search(r"规划|行程|攻略|安排|游玩|旅游|旅行|自由行|日游|怎么玩", text)
    constraints = re.search(r"预算|老人|老年人|亲子|带娃|\d+\s*元", text)
    trip = re.search(r"行程|攻略|游玩|旅游|旅行|自由行|日游|多日", text)
    return bool((days and (intent or constraints)) or
                (trip and (constraints or re.search(r"制定|设计|规划|大纲|多日|安排|生成|做[个份]|做一[个份]", text))))


def limits_from(text, previous=None):
    limits = dict(previous or {})
    days = re.search(NUMBER + r"\s*(?:天|日游)", text)
    if days:
        limits["days"] = int(number(days[1]))
    for budget in re.finditer(r"(每天|每日|单日)?\s*(?:总预算|预算|总费用|总花费)\s*(?:改为|降到|调整为|不超过|上限|控制在|为|是|约|[:：])?\s*[¥￥]?\s*" + NUMBER + r"\s*(万|千)?", text):
        key = "daily_yuan" if budget[1] else "yuan"
        limits[key] = number(budget[2]) * {None: 1, "万": 10000, "千": 1000}[budget[3]]
    for match in re.finditer(r"(每天|每日|单日|单段|单程|每段|路线|车程|交通|路上)([^，。；\n\d]{0,16}?)" + NUMBER + r"\s*(小时|分钟)", text):
        scope, qualifier, amount, unit = match.groups()
        if scope in {"每天", "每日", "单日"}:
            key = "daily_travel" if re.search(r"路上|车程|交通|通勤|路线", qualifier) else "daily"
        else:
            key = "leg"
        limits[key] = round(number(amount) * (60 if unit == "小时" else 1))
    return limits


class Activity(BaseModel):
    task: str = Field(min_length=1, max_length=200)
    cost_yuan: int = Field(ge=0)
    activity_minutes: int = Field(ge=0)
    travel_minutes: int = Field(ge=0)
    route_ref: str | None = Field(default=None, max_length=250)


class Day(BaseModel):
    tasks: list[Activity] = Field(min_length=1, max_length=12)


class Itinerary(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    days: list[Day] = Field(min_length=1, max_length=60)


class TripState(MessagesState):
    limits: dict
    attempt: int
    draft: dict
    issues: list[str]
    outline: str
    decision: str
    filename: str
    plan_start: int


def start_plan(state):
    limits = {}
    # Carry forward explicit travel constraints from the current discussion.
    # A forecast horizon such as “未来三天天气” is not a requested trip length.
    for msg in state["messages"][state.get("plan_start", 0):-1]:
        if isinstance(msg, HumanMessage):
            previous = limits_from(msg.content)
            if not is_itinerary(msg.content):
                previous.pop("days", None)
            limits.update(previous)
    return {"limits": limits_from(state["messages"][-1].content, limits), "attempt": 0, "draft": {},
            "issues": [], "outline": "", "plan_start": len(state["messages"]),
            "filename": f"行程-{uuid4().hex[:16]}.md"}


def read_draft(text):
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.I)
    try:
        return Itinerary.model_validate_json(text).model_dump()
    except ValidationError:
        return {}


def critic(state):
    draft, limits = state["draft"], state["limits"]
    if not draft:
        return {"issues": ["请按规定的 JSON 格式输出完整的逐日费用和活动、交通分钟数。"]}
    days = draft["days"]
    issues = []
    routes = {}
    for msg in state["messages"][state["plan_start"]:]:
        if isinstance(msg, ToolMessage) and msg.name == "plan_route":
            try:
                result = json.loads(msg.content)
                if result.get("ok"):
                    routes[result["route_ref"]] = result["duration_minutes"]
            except (TypeError, ValueError, KeyError):
                continue
    if "days" in limits and len(days) != limits["days"]:
        issues.append(f"要求 {limits['days']} 天，草案有 {len(days)} 天")
    labels = {"days": ("行程", "天"), "yuan": ("总预算", "元"), "daily_yuan": ("每日预算", "元"),
              "daily": ("每日总时长上限", "分钟"), "daily_travel": ("每日交通上限", "分钟"), "leg": ("单段交通上限", "分钟")}
    checked = "，".join(f"{labels[k][0]} {v:g} {labels[k][1]}" for k, v in limits.items())
    lines = [f"# {draft['title']}", "", "费用和耗时均为规划估算。"]
    if checked:
        lines.append("本次校验条件：" + checked + "。")
    total = 0
    for i, day in enumerate(days, 1):
        tasks = []
        for task in day["tasks"]:
            ref = task.get("route_ref")
            if ref and ref not in routes:
                issues.append(f"第 {i} 天引用的路线 {ref} 尚未查到，请查询或改为明确估算。")
            minutes = routes.get(ref, task["travel_minutes"])
            tasks.append({**task, "travel_minutes": minutes})
        cost = sum(t["cost_yuan"] for t in tasks)
        travel = sum(t["travel_minutes"] for t in tasks)
        minutes = travel + sum(t["activity_minutes"] for t in tasks)
        lines += ["", f"## 第 {i} 天（约 {cost} 元，共 {minutes} 分钟）"]
        for task in tasks:
            lines.append(f"- {task['task']} · 约 {task['cost_yuan']} 元，活动 {task['activity_minutes']} 分钟，交通 {task['travel_minutes']} 分钟")
        total += cost
        if "daily_yuan" in limits and cost > limits["daily_yuan"]:
            issues.append(f"第 {i} 天预计 {cost} 元，超过每日预算 {limits['daily_yuan']:g} 元")
        for key, actual, label in (("daily", minutes, "总时长"), ("daily_travel", travel, "交通"), ("leg", max(t["travel_minutes"] for t in tasks), "最长单段交通")):
            cap = limits.get(key, 1440 if key == "daily" else None)
            if cap is not None and actual > cap:
                issues.append(f"第 {i} 天{label} {actual} 分钟，超过 {cap} 分钟")
    if "yuan" in limits and total > limits["yuan"]:
        issues.append(f"预计 {total} 元，超过总预算 {limits['yuan']:g} 元")
    lines.extend(["", f"预计总费用 {total} 元。"])
    return {"outline": "\n".join(lines), "issues": issues}


def after_critic(state):
    if not state["issues"]:
        return "preview"
    return "planner" if state["attempt"] < MAX_ATTEMPTS else "blocked"


def preview(state):
    content = state["outline"] + f"\n\n请回复修改意见，或回复「{CONFIRM}」保存 Markdown。「{CANCEL}」可结束本次规划。"
    return {"messages": [AIMessage(content=content)]}


def review(state):
    reply = interrupt({"outline": state["outline"], "actions": [CONFIRM, CANCEL]})
    result = {"messages": [HumanMessage(content=reply)]}
    if reply == CONFIRM:
        result["decision"] = "export"
    elif reply == CANCEL:
        result.update(decision="end", messages=[*result["messages"], AIMessage(content="本次行程规划已取消。")])
    else:
        result.update(decision="planner", limits=limits_from(reply, state["limits"]), attempt=0, issues=[],
                      filename=f"行程-{uuid4().hex[:16]}.md")
    return result


def blocked(state):
    return {"messages": [AIMessage(content="草案经过三次规划仍未通过校验。请补充或调整条件后重新规划。\n" + "\n".join("- " + i for i in state["issues"]))]}
