"""SiliconFlow BAAI/bge-m3 → real Milvus, with mandatory session filters."""
from __future__ import annotations

import asyncio
import io
import math
from pathlib import Path
from uuid import uuid4

from langchain.embeddings import init_embeddings
from pymilvus import DataType, MilvusClient

from app.config import Settings
from app.errors import AppError
from app.storage import SessionStore, timestamp, validate_session_id


def split_text(text: str, chunk_size: int = 800, overlap: int = 120) -> list[str]:
    if chunk_size < 2 or overlap < 0 or overlap >= chunk_size:
        raise ValueError("chunk_size 必须大于 overlap，且 overlap 非负。")
    text = text.replace("\x00", "").strip()
    chunks, start = [], 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        if end < len(text):
            boundary = max(text.rfind("\n", start + chunk_size // 2, end), text.rfind("。", start + chunk_size // 2, end))
            if boundary >= 0:
                end = boundary + 1
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks


class KnowledgeService:
    def __init__(self, settings: Settings, store: SessionStore, embeddings=None, client_factory=None):
        self.settings, self.store = settings, store
        self.embeddings = embeddings
        self.client_factory = client_factory
        self.client = None
        self._ready = False
        self._lock = asyncio.Lock()
        self.connection_status = "not_checked"

    def _connect_sync(self):
        try:
            if self.client is None:
                if self.client_factory is not None:
                    self.client = self.client_factory()
                else:
                    kwargs = {"uri": self.settings.milvus_uri, "timeout": 5}
                    if self.settings.milvus_token:
                        kwargs["token"] = self.settings.milvus_token
                    self.client = MilvusClient(**kwargs)
            self.client.list_collections()
            self.connection_status = "connected"
            if self._ready:
                return
            collection = self.settings.milvus_collection
            if self.client.has_collection(collection):
                description = self.client.describe_collection(collection)
                fields = {field["name"]: field for field in description.get("fields", [])}
                expected = {"id", "session_id", "document_id", "title", "source", "content", "chunk_index", "embedding"}
                dimension = int(fields.get("embedding", {}).get("params", {}).get("dim", 0))
                if not expected.issubset(fields) or dimension != self.settings.embedding_dimension:
                    raise AppError("milvus_schema_mismatch", f"现有 Milvus 集合结构不兼容；需要 session_id 等字段及 {self.settings.embedding_dimension} 维 embedding。请改用新的 MILVUS_COLLECTION。", 503)
            else:
                schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
                schema.add_field("id", DataType.VARCHAR, max_length=64, is_primary=True)
                schema.add_field("session_id", DataType.VARCHAR, max_length=36)
                schema.add_field("document_id", DataType.VARCHAR, max_length=36)
                schema.add_field("title", DataType.VARCHAR, max_length=1024)
                schema.add_field("source", DataType.VARCHAR, max_length=1024)
                schema.add_field("content", DataType.VARCHAR, max_length=8192)
                schema.add_field("chunk_index", DataType.INT64)
                schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=self.settings.embedding_dimension)
                indexes = MilvusClient.prepare_index_params()
                indexes.add_index(field_name="embedding", index_type="AUTOINDEX", metric_type="COSINE")
                self.client.create_collection(collection_name=collection, schema=schema, index_params=indexes, consistency_level="Strong")
            self._ready = True
        except AppError:
            raise
        except Exception:
            self.connection_status = "unavailable"
            self._ready = False
            if self.client is not None:
                try:
                    self.client.close()
                except Exception:
                    pass
            self.client = None
            raise AppError("milvus_unavailable", "无法连接 Milvus。请启动 localhost:19530 的 Milvus 服务后重试；知识库没有写入或切换到内存。", 503) from None

    async def _connect(self):
        await asyncio.to_thread(self._connect_sync)

    def _embedding_model(self):
        if self.embeddings is None:
            if not self.settings.siliconflow_api_key:
                raise AppError("embedding_not_configured", "缺少 SILICONFLOW_API_KEY，无法导入或检索知识库。", 503)
            self.embeddings = init_embeddings(
                model="openai:BAAI/bge-m3",
                api_key=self.settings.siliconflow_api_key,
                base_url=self.settings.siliconflow_base_url,
                request_timeout=self.settings.request_timeout,
                max_retries=1,
                check_embedding_ctx_length=False,
            )
        return self.embeddings

    def _validate_vectors(self, vectors, expected_count: int) -> list[list[float]]:
        if len(vectors) != expected_count:
            raise AppError("embedding_invalid", "嵌入服务返回的向量数目与文本数目不一致。", 503)
        for vector in vectors:
            if len(vector) != self.settings.embedding_dimension or not all(math.isfinite(float(x)) for x in vector):
                raise AppError("embedding_dimension", f"嵌入向量必须是 {self.settings.embedding_dimension} 维有限数值，请确认模型为 BAAI/bge-m3。", 503)
        return vectors

    async def _embed_documents(self, chunks: list[str]) -> list[list[float]]:
        model = self._embedding_model()
        vectors = []
        try:
            for offset in range(0, len(chunks), 32):
                batch = chunks[offset:offset + 32]
                if hasattr(model, "aembed_documents"):
                    result = await model.aembed_documents(batch)
                else:
                    result = await asyncio.to_thread(model.embed_documents, batch)
                vectors.extend(self._validate_vectors(result, len(batch)))
        except AppError:
            raise
        except Exception:
            raise AppError("embedding_unavailable", "硅基流动嵌入服务调用失败，请检查网络、Key 和模型权限。", 503) from None
        return vectors

    async def add_text(self, session_id: str, title: str, text: str, source: str | None = None) -> dict:
        self.store.get_session(session_id)
        title = title.strip()
        if not title or len(title) > 160:
            raise AppError("invalid_document_title", "资料标题须为 1 到 160 个字符。", 422)
        if len(text) > self.settings.max_document_chars:
            raise AppError("document_too_large", f"文档文本不能超过 {self.settings.max_document_chars} 个字符。", 413)
        chunks = split_text(text)
        if not chunks:
            raise AppError("empty_document", "文档没有可读取的文本；扫描 PDF 请先进行 OCR。", 422)
        async with self._lock:
            await self._connect()
            vectors = await self._embed_documents(chunks)
            document_id = str(uuid4())
            source = (source or title)[:160]
            rows = [{
                "id": f"{document_id}:{index}", "session_id": session_id, "document_id": document_id,
                "title": title, "source": source, "content": chunk, "chunk_index": index, "embedding": vectors[index],
            } for index, chunk in enumerate(chunks)]
            document = {"id": document_id, "session_id": session_id, "title": title, "source": source, "chunks": len(chunks), "created_at": timestamp()}
            try:
                await asyncio.to_thread(self.client.insert, collection_name=self.settings.milvus_collection, data=rows)
                await asyncio.to_thread(self.client.flush, collection_name=self.settings.milvus_collection)
                self.store.add_document(document)
            except Exception:
                try:
                    await asyncio.to_thread(self.client.delete, collection_name=self.settings.milvus_collection, filter=f'document_id == "{document_id}" and session_id == "{session_id}"')
                except Exception:
                    pass
                raise AppError("knowledge_write_failed", "知识库写入失败，请检查 Milvus 状态后重试。", 503) from None
        return document

    async def add_file(self, session_id: str, filename: str, data: bytes) -> dict:
        self.store.get_session(session_id)
        if len(data) > self.settings.max_upload_bytes:
            raise AppError("upload_too_large", "上传文件不能超过 10 MB。", 413)
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        extension = Path(filename).suffix.lower()
        if extension not in {".txt", ".md", ".pdf"}:
            raise AppError("unsupported_document", "知识库支持 UTF-8 TXT、Markdown 和可提取文本的 PDF。", 415)
        if extension == ".pdf":
            try:
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(data))
                if reader.is_encrypted:
                    raise AppError("encrypted_pdf", "暂不支持加密 PDF，请先解密。", 422)
                if len(reader.pages) > 200:
                    raise AppError("document_too_large", "PDF 不能超过 200 页。", 413)
                pieces, count = [], 0
                for index, page in enumerate(reader.pages):
                    piece = f"\n[第 {index + 1} 页]\n" + (page.extract_text() or "")
                    count += len(piece)
                    if count > self.settings.max_document_chars:
                        raise AppError("document_too_large", "PDF 提取文本过长，请分批上传。", 413)
                    pieces.append(piece)
                text = "\n".join(pieces)
                if not any((page.extract_text() or "").strip() for page in reader.pages):
                    raise AppError("empty_document", "PDF 没有可提取的文字；扫描件请先进行 OCR。", 422)
            except AppError:
                raise
            except Exception:
                raise AppError("invalid_pdf", "无法读取这个 PDF，请确认文件完整且未加密。", 422) from None
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise AppError("invalid_encoding", "TXT/Markdown 文件请使用 UTF-8 编码。", 422) from None
        return await self.add_text(session_id, filename[:160], text, filename)

    async def list_documents(self, session_id: str) -> list[dict]:
        return self.store.list_documents(session_id)

    async def search(self, session_id: str, query: str, k: int = 5) -> list[dict]:
        self.store.get_session(session_id)
        if not query.strip() or len(query) > 3000 or not 1 <= k <= 10:
            raise AppError("invalid_knowledge_query", "检索问题须为 1–3000 字符，k 须为 1–10。", 422)
        if not self.store.list_documents(session_id):
            return []
        async with self._lock:
            await self._connect()
            model = self._embedding_model()
            try:
                if hasattr(model, "aembed_query"):
                    vector = await model.aembed_query(query)
                else:
                    vector = await asyncio.to_thread(model.embed_query, query)
                self._validate_vectors([vector], 1)
            except AppError:
                raise
            except Exception:
                raise AppError("embedding_unavailable", "硅基流动嵌入服务调用失败，请稍后重试。", 503) from None
            try:
                results = await asyncio.to_thread(
                    self.client.search, collection_name=self.settings.milvus_collection,
                    data=[vector], anns_field="embedding", filter=f'session_id == "{session_id}"',
                    limit=k, output_fields=["document_id", "title", "source", "content", "chunk_index"],
                    search_params={"metric_type": "COSINE"}, consistency_level="Strong",
                )
            except Exception:
                raise AppError("knowledge_search_failed", "Milvus 检索失败，请确认集合和服务状态。", 503) from None
        return [{"citation": f"资料{index + 1}", "score": float(hit["distance"]), **hit["entity"]} for index, hit in enumerate(results[0])]

    async def delete_document(self, session_id: str, document_id: str) -> None:
        self.store.get_session(session_id)
        validate_session_id(document_id)
        if not any(document["id"] == document_id for document in self.store.list_documents(session_id)):
            raise AppError("document_not_found", "当前会话中没有这份资料。", 404)
        async with self._lock:
            await self._connect()
            try:
                await asyncio.to_thread(self.client.delete, collection_name=self.settings.milvus_collection,
                                        filter=f'session_id == "{session_id}" and document_id == "{document_id}"')
                await asyncio.to_thread(self.client.flush, collection_name=self.settings.milvus_collection)
            except Exception:
                raise AppError("knowledge_delete_failed", "Milvus 删除失败，资料记录暂时保留，请稍后重试。", 503) from None
            self.store.delete_document(session_id, document_id)

    async def probe(self) -> dict:
        try:
            async with self._lock:
                await self._connect()
            return {"status": "connected", "collection": self.settings.milvus_collection, "dimension": self.settings.embedding_dimension}
        except AppError as exc:
            return {"status": "unavailable", "code": exc.code, "message": exc.message}

    async def close(self):
        if self.client is not None:
            await asyncio.to_thread(self.client.close)
