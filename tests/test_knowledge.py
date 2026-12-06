"""Real parsing/service behavior, with explicit offline embedding and Milvus doubles."""

from __future__ import annotations

import asyncio
import io

import pytest
from pypdf import PdfWriter

from app.config import Settings
from app.errors import AppError
from app.knowledge import KnowledgeService
from app.storage import SessionStore
from tests.fakes import FakeEmbeddings, FakeMilvus


def setup_knowledge(tmp_path, embeddings=None, client=None, **options):
    settings = Settings(data_dir=tmp_path, files_dir=tmp_path / "exports", **options)
    store = SessionStore(tmp_path / "sessions.sqlite3")
    database = client or FakeMilvus()
    service = KnowledgeService(settings, store, embeddings=embeddings or FakeEmbeddings(), client_factory=lambda: database)
    return store, service, database


def test_knowledge_retrieval_has_citations_and_never_crosses_session_filter(tmp_path):
    async def scenario():
        store, service, database = setup_knowledge(tmp_path)
        first, second = store.create_session()["id"], store.create_session()["id"]
        first_doc = await service.add_text(first, "北京私人行程", "北京景点开放信息。" * 120)
        second_doc = await service.add_text(second, "成都私人行程", "成都熊猫基地参观安排。" * 100)
        assert first_doc["chunks"] > 1
        first_hits = await service.search(first, "北京景点", k=3)
        second_hits = await service.search(second, "成都熊猫", k=3)
        assert first_hits and second_hits
        assert all(hit["document_id"] == first_doc["id"] for hit in first_hits)
        assert all(hit["document_id"] == second_doc["id"] for hit in second_hits)
        assert all(hit["citation"] and hit["source"] and hit["content"] for hit in first_hits)
        assert all(first in expression or second in expression for expression in database.search_filters)

        with pytest.raises(AppError) as raised:
            await service.delete_document(first, second_doc["id"])
        assert raised.value.status_code == 404
        await service.delete_document(first, first_doc["id"])
        assert await service.list_documents(first) == []
        assert await service.search(first, "北京景点") == []
        assert len(await service.list_documents(second)) == 1
        assert all(row["session_id"] == second for row in database.rows)

    asyncio.run(scenario())


@pytest.mark.parametrize("dimension", [3, 768, 1023, 1025])
def test_wrong_embedding_dimension_never_writes_a_document(tmp_path, dimension):
    async def scenario():
        store, service, database = setup_knowledge(tmp_path, embeddings=FakeEmbeddings(dimension))
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_text(session_id, "测试资料", "北京旅行知识")
        assert raised.value.code == "embedding_dimension"
        assert database.rows == []
        assert store.list_documents(session_id) == []

    asyncio.run(scenario())


def test_nonfinite_embedding_is_rejected_before_milvus_insert(tmp_path):
    class InvalidEmbeddings(FakeEmbeddings):
        def _embed(self, text):
            return [float("nan")] + [0.0] * 1023

    async def scenario():
        store, service, database = setup_knowledge(tmp_path, embeddings=InvalidEmbeddings())
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_text(session_id, "非有限向量", "北京旅行知识")
        assert raised.value.code == "embedding_dimension"
        assert not database.rows

    asyncio.run(scenario())


def test_incompatible_existing_collection_is_not_reused_or_modified(tmp_path):
    async def scenario():
        database = FakeMilvus(dimension=768)
        database.exists = True
        store, service, _ = setup_knowledge(tmp_path, client=database)
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_text(session_id, "新旅行资料", "北京旅行知识")
        assert raised.value.code == "milvus_schema_mismatch"
        assert database.dimension == 768
        assert database.rows == []

    asyncio.run(scenario())


def test_milvus_outage_returns_actionable_error_and_never_falls_back_to_fake_storage(tmp_path):
    async def scenario():
        database = FakeMilvus()
        database.fail = ConnectionError("upstream secret synthetic-test-key")
        store, service, _ = setup_knowledge(tmp_path, client=database)
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_text(session_id, "旅行资料", "北京旅行知识")
        assert raised.value.code == "milvus_unavailable"
        assert "synthetic-test-key" not in str(raised.value)
        assert store.list_documents(session_id) == []

    asyncio.run(scenario())


def test_failed_milvus_delete_keeps_metadata_for_retry(tmp_path, monkeypatch):
    async def scenario():
        store, service, database = setup_knowledge(tmp_path)
        session_id = store.create_session()["id"]
        document = await service.add_text(session_id, "北京资料", "北京景点预约信息")

        def fail_delete(*args, **kwargs):
            raise RuntimeError("secret from failed delete synthetic-test-key")

        monkeypatch.setattr(database, "delete", fail_delete)
        with pytest.raises(AppError) as raised:
            await service.delete_document(session_id, document["id"])
        assert raised.value.code == "knowledge_delete_failed"
        assert "synthetic-test-key" not in str(raised.value)
        assert store.list_documents(session_id)[0]["id"] == document["id"]
        assert database.rows

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("filename", "data", "error_code"),
    [
        ("binary.exe", b"content", "unsupported_document"),
        ("chinese.txt", b"\xff\xfe\x00", "invalid_encoding"),
        ("empty.md", b"   \n", "empty_document"),
        ("broken.pdf", b"not a valid pdf", "invalid_pdf"),
    ],
)
def test_invalid_documents_are_rejected_without_metadata_or_vectors(tmp_path, filename, data, error_code):
    async def scenario():
        store, service, database = setup_knowledge(tmp_path)
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_file(session_id, filename, data)
        assert raised.value.code == error_code
        assert store.list_documents(session_id) == []
        assert database.rows == []

    asyncio.run(scenario())


def test_upload_size_limit_precedes_parsing_and_embedding(tmp_path):
    async def scenario():
        store, service, database = setup_knowledge(tmp_path, max_upload_bytes=8)
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_file(session_id, "too-big.txt", b"123456789")
        assert raised.value.status_code == 413
        assert not database.rows
        assert not service.embeddings.document_batches

    asyncio.run(scenario())


def test_scanned_empty_pdf_requires_ocr_instead_of_indexing_page_labels(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    stream = io.BytesIO()
    writer.write(stream)

    async def scenario():
        store, service, database = setup_knowledge(tmp_path)
        session_id = store.create_session()["id"]
        with pytest.raises(AppError) as raised:
            await service.add_file(session_id, "scanned.pdf", stream.getvalue())
        assert raised.value.code == "empty_document"
        assert "OCR" in str(raised.value)
        assert database.rows == []

    asyncio.run(scenario())
