"""Actual FastAPI routes with real local services and explicit offline model/DB doubles."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage, messages_to_dict

from app.agent import AgentService
from app.api import Runtime, create_app
from app.config import Settings
from app.knowledge import KnowledgeService
from tests.fakes import FakeEmbeddings, FakeMilvus
from tests.test_agent_memory import HistoryModel


@pytest.fixture
def app_client(tmp_path):
    settings = Settings(
        data_dir=tmp_path, files_dir=tmp_path / "exports", max_upload_bytes=64,
        deepseek_api_key="synthetic-deepseek-secret-only-for-test",
        siliconflow_api_key="synthetic-siliconflow-secret-only-for-test",
    )
    database = FakeMilvus()

    class OfflineRuntime(Runtime):
        def __init__(self, config):
            super().__init__(config)
            self.knowledge = KnowledgeService(config, self.store, embeddings=FakeEmbeddings(), client_factory=lambda: database)
            self.agent = AgentService(config, self.store, self.knowledge, model=HistoryModel(), tools=[])
            self.initialized = False
            self.closed = False

        async def initialize(self):
            await super().initialize()
            self.initialized = True

        async def close(self):
            await super().close()
            self.closed = True

    runtime = OfflineRuntime(settings)
    application = create_app(settings, service_factory=lambda config: runtime)
    with TestClient(application, raise_server_exceptions=False) as client:
        assert runtime.initialized
        yield client, runtime, database
    assert runtime.closed, "The FastAPI lifespan must close owned resources"


def create_session(client, title="测试旅程"):
    response = client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"message": ""},
        {"message": "   "},
        {"message": "行" * 12001},
        {"message": 123},
        {"message": "北京出行", "unknown": "synthetic-private-request-value"},
        {"message": "北京出行", "session_id": "../escape"},
        {"message": "北京出行", "session_id": ""},
        {"message": "北京出行", "thread_id": ""},
        {"message": "北京出行", "session_id": str(uuid4()), "thread_id": str(uuid4())},
    ],
)
def test_chat_rejects_invalid_input_without_reflecting_submitted_data(app_client, payload):
    client, _, _ = app_client
    response = client.post("/api/chat", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] in {"validation_error", "invalid_session"}
    assert "synthetic-private-request-value" not in response.text


def test_chat_creates_session_and_legacy_thread_id_keeps_same_history(app_client):
    client, _, _ = app_client
    first = client.post("/api/chat", json={"message": "我的暗号是雨巷-7284"})
    assert first.status_code == 200
    session_id = first.json()["session_id"]
    assert first.json()["thread_id"] == session_id
    continued = client.post("/chat", json={"message": "回忆暗号", "thread_id": session_id})
    assert continued.status_code == 200
    assert "雨巷-7284" in continued.json()["content"]
    separate = create_session(client, "另一旅程")
    isolated = client.post("/api/chat", json={"message": "回忆暗号", "session_id": separate})
    assert "雨巷-7284" not in isolated.json()["content"]
    history = client.get(f"/api/sessions/{session_id}").json()["messages"]
    assert [message["role"] for message in history] == ["user", "assistant", "user", "assistant"]


def test_unknown_session_is_not_implicitly_created(app_client):
    client, _, _ = app_client
    unknown = str(uuid4())
    response = client.post("/api/chat", json={"message": "旅行计划", "session_id": unknown})
    assert response.status_code == 404
    assert client.get(f"/api/sessions/{unknown}").status_code == 404


def test_session_history_only_shows_user_and_final_assistant_messages(app_client):
    client, runtime, _ = app_client
    session_id = create_session(client)
    runtime.store.save_messages(session_id, messages_to_dict([
        SystemMessage(content="synthetic-private-system-prompt"),
        HumanMessage(content="查询天气"),
        AIMessage(content="synthetic-private-tool-preamble", tool_calls=[
            {"name": "weather", "args": {}, "id": "weather-1"}
        ]),
        ToolMessage(content="synthetic-private-tool-result", tool_call_id="weather-1"),
        AIMessage(content="天气已查询"),
    ]))
    response = client.get(f"/api/sessions/{session_id}")
    assert response.status_code == 200
    assert response.json()["messages"] == [
        {"role": "user", "content": "查询天气"}, {"role": "assistant", "content": "天气已查询"}
    ]
    assert "synthetic-private" not in response.text


def decode_sse(text):
    events = []
    for frame in text.replace("\r\n", "\n").split("\n\n"):
        if not frame.strip():
            continue
        lines = frame.splitlines()
        kind = next(line[7:] for line in lines if line.startswith("event: "))
        data = json.loads("\n".join(line[6:] for line in lines if line.startswith("data: ")))
        events.append((kind, data))
    return events


def test_sse_is_valid_framed_json_and_finishes_with_persisted_answer(app_client):
    client, _, _ = app_client
    session_id = create_session(client)
    response = client.post("/api/chat/stream", json={"message": "流式返回北京行程", "session_id": session_id})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    events = decode_sse(response.text)
    assert events[0] == ("session", {"session_id": session_id, "thread_id": session_id})
    assert events[-1][0] == "done"
    assert events[-1][1]["session_id"] == session_id
    assert "流式返回北京行程" in events[-1][1]["content"]
    assert not any(kind == "error" for kind, _ in events)
    history = client.get(f"/api/sessions/{session_id}").json()["messages"]
    assert history[-1]["content"] == events[-1][1]["content"]


def test_sse_upstream_failure_sends_one_redacted_error_and_terminates(app_client, monkeypatch):
    client, runtime, _ = app_client
    session_id = create_session(client)
    secret = "synthetic-upstream-secret-never-echo"

    async def failing_stream(*args, **kwargs):
        yield {"event": "session", "data": {"session_id": session_id}}
        raise RuntimeError(".env contains " + secret)

    monkeypatch.setattr(runtime.agent, "stream", failing_stream)
    response = client.post("/api/chat/stream", json={"message": "失败重试", "session_id": session_id})
    events = decode_sse(response.text)
    assert [kind for kind, _ in events] == ["session", "error"]
    assert secret not in response.text
    assert ".env" not in response.text
    assert events[-1][1]["code"] == "service_error"


def test_knowledge_api_upload_search_delete_is_session_scoped(app_client):
    client, _, database = app_client
    first, second = create_session(client, "北京"), create_session(client, "成都")
    uploaded = client.post("/api/knowledge/documents", data={"session_id": first},
                           files={"file": ("北京.md", "北京旅行指南".encode(), "text/markdown")})
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]
    own = client.get("/api/knowledge/documents", params={"session_id": first}).json()["documents"]
    other = client.get("/api/knowledge/documents", params={"session_id": second}).json()["documents"]
    assert len(own) == 1 and other == []
    results = client.post("/api/knowledge/search", json={"session_id": first, "query": "北京", "k": 2})
    assert results.status_code == 200
    assert results.json()["matches"][0]["document_id"] == document_id
    assert client.post("/api/knowledge/search", json={"session_id": second, "query": "北京"}).json()["matches"] == []
    denied = client.delete(f"/api/knowledge/documents/{document_id}", params={"session_id": second})
    assert denied.status_code == 404
    assert client.delete(f"/api/knowledge/documents/{document_id}", params={"session_id": first}).status_code == 200
    assert database.rows == []


@pytest.mark.parametrize("k", [0, 11, "5", True])
def test_knowledge_search_rejects_invalid_limit_before_service_call(app_client, k):
    client, _, _ = app_client
    session_id = create_session(client)
    response = client.post("/api/knowledge/search", json={"session_id": session_id, "query": "北京", "k": k})
    assert response.status_code == 422


def test_api_upload_limit_is_enforced_before_document_parsing(app_client):
    client, runtime, database = app_client
    session_id = create_session(client)
    response = client.post("/api/knowledge/documents", data={"session_id": session_id},
                           files={"file": ("big.txt", b"x" * 65, "text/plain")})
    assert response.status_code == 413
    assert database.rows == []
    assert runtime.store.list_documents(session_id) == []


def test_session_delete_removes_documents_history_and_file_access(app_client):
    client, runtime, database = app_client
    session_id = create_session(client)
    response = client.post("/api/knowledge/text", json={"session_id": session_id, "title": "北京资料", "text": "北京旅行私有知识"})
    assert response.status_code == 201
    runtime.files.write_file(session_id, "private.md", "私人行程")
    assert client.get(f"/api/files/{session_id}/private.md").status_code == 200
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    assert client.get(f"/api/sessions/{session_id}").status_code == 404
    assert client.get(f"/api/files/{session_id}/private.md").status_code == 404
    assert client.get("/api/knowledge/documents", params={"session_id": session_id}).status_code == 404
    assert database.rows == []


def test_failed_session_delete_keeps_session_and_documents_for_retry(app_client, monkeypatch):
    client, runtime, database = app_client
    session_id = create_session(client)
    client.post("/api/knowledge/text", json={"session_id": session_id, "title": "北京资料", "text": "北京旅行私有知识"})

    def fail_delete(*args, **kwargs):
        raise RuntimeError("synthetic-milvus-secret-from-server")

    monkeypatch.setattr(database, "delete", fail_delete)
    response = client.delete(f"/api/sessions/{session_id}")
    assert response.status_code == 503
    assert "synthetic-milvus-secret" not in response.text
    assert client.get(f"/api/sessions/{session_id}").status_code == 200
    assert len(runtime.store.list_documents(session_id)) == 1


def test_health_reports_configuration_without_leaking_keys_or_claiming_verification(app_client):
    client, _, _ = app_client
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["models"]["chat"]["status"] == "configured"
    assert data["models"]["embedding"]["dimension"] == 1024
    assert data["milvus"]["status"] == "not_checked"
    assert "synthetic-deepseek-secret" not in response.text
    assert "synthetic-siliconflow-secret" not in response.text


def test_api_download_rejects_windows_ads_and_mismatched_session(app_client):
    client, runtime, _ = app_client
    first, second = create_session(client), create_session(client)
    runtime.files.write_file(first, "report.md", "仅第一会话可下载")
    assert client.get(f"/api/files/{second}/report.md").status_code == 404
    assert client.get(f"/api/files/{first}/report.md:private").status_code == 400
