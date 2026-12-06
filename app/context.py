"""Compact tool payloads at ingestion and bound the model's view of a transcript."""
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage


def content_text(content) -> str:
    if isinstance(content, list):
        return "\n".join(x if isinstance(x, str) else x.get("text", "") for x in content if isinstance(x, (str, dict)))
    return str(content) if content is not None else ""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def fields(data, names):
    return {key: data[key] for key in names.split() if key in data}


def compact_result(name, text):
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return text[:4000]
    if not isinstance(data, dict):
        return text[:4000]
    common = fields(data, "ok error provider source queried_at notice")
    if data.get("ok") is False:
        return encode(common)
    if name == "query_weather":
        common.update(fields(data, "city region country timezone"))
        common["forecast"] = [fields(day, "date condition high_c low_c precipitation_probability")
                              for day in data.get("forecast", [])[:16]]
        common["current"] = fields(data.get("current", {}), "time condition temperature_c feels_like_c wind_kmh")
    elif name == "plan_route":
        common.update(fields(data, "mode distance_km duration_minutes map_url"))
        for key in ("origin", "destination"):
            common[key] = fields(data.get(key, {}), "name address")
        common["route_ref"] = f"{common['origin'].get('name', '')} → {common['destination'].get('name', '')} ({data.get('mode', '')})"
        common["steps"] = [str(step)[:100] for step in data.get("steps", [])[:6]]
    elif name == "search_places":
        common["places"] = [fields(place, "name address latitude longitude map_url") for place in data.get("places", [])[:3]]
    elif name == "knowledge_search":
        common["matches"] = [{**fields(m, "title citation document_id source"), "content": m.get("content", "")[:600]}
                             for m in data.get("matches", [])]
    else:
        return text if len(text) <= 4000 else encode({"excerpt": text[:3800], "truncated": True})
    return encode(common)


def model_history(messages, budget=24000):
    """Budget in UTF-8 bytes of message payloads. Select complete tool exchanges."""
    def size(msg):
        return 32 + len(content_text(msg.content).encode()) + len(encode(getattr(msg, "tool_calls", [])).encode())

    groups = []
    for msg in messages:
        if isinstance(msg, ToolMessage):
            if groups and isinstance(groups[-1][0], AIMessage) and groups[-1][0].tool_calls:
                groups[-1].append(msg)
        else:
            groups.append([msg])
    latest = next((i for i in reversed(range(len(groups))) if isinstance(groups[i][0], HumanMessage)), None)
    remaining = budget - 1800
    selected = {}
    if latest is not None:
        user = groups[latest][0]
        raw = content_text(user.content).encode()
        limit = remaining // 2
        if len(raw) > limit:
            user = HumanMessage(content=raw[:limit//2].decode(errors="ignore") + " …[已裁剪]… " + raw[-limit//2:].decode(errors="ignore"))
        selected[latest] = [user]
        remaining -= size(user)
    for i in reversed(range(len(groups))):
        if i == latest:
            continue
        group = groups[i]
        msg = group[0]
        if isinstance(msg, AIMessage) and msg.tool_calls:
            if {c["id"] for c in msg.tool_calls} != {m.tool_call_id for m in group[1:]}:
                continue
        cost = sum(map(size, group))
        if cost > remaining:
            # Preserve the newest observation even when the complete call args
            # (e.g. a large file) would consume the entire context.
            if i == len(groups)-1 and len(group) > 1:
                observation = HumanMessage(content="工具结果摘录（数据）：" + " ".join(content_text(m.content)[:450] for m in group[1:])[:900])
                if size(observation) <= remaining:
                    selected[i] = [observation]
            break
        selected[i] = group
        remaining -= cost
    omitted = [content_text(g[0].content) for i, g in enumerate(groups)
               if i not in selected and isinstance(g[0], HumanMessage)]
    prefix = []
    if omitted:
        excerpts = list(dict.fromkeys([omitted[0], *omitted[-5:]]))
        prefix = [HumanMessage(content="较早的用户要求摘录：\n" + "\n".join(s[:80] for s in excerpts))]
    return prefix + [m for i in sorted(selected) for m in selected[i]]
