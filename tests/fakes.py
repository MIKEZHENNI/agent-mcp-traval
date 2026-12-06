"""Explicit offline doubles: these do not establish remote API or Milvus health."""

from __future__ import annotations

import re
from typing import Any


class FakeEmbeddings:
    def __init__(self, dimension: int = 1024):
        self.dimension = dimension
        self.document_batches: list[list[str]] = []

    def _embed(self, text: str) -> list[float]:
        values = [float(text.count("北京")), float(text.count("成都")), 1.0]
        return (values + [0.0] * self.dimension)[: self.dimension]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.document_batches.append(list(texts))
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)


class FakeMilvus:
    """Small strict metadata-filtering double for document lifecycle tests."""

    def __init__(self, dimension: int = 1024):
        self.dimension = dimension
        self.exists = False
        self.rows: list[dict[str, Any]] = []
        self.search_filters: list[str] = []
        self.delete_filters: list[str] = []
        self.fail: Exception | None = None

    def _check(self):
        if self.fail is not None:
            raise self.fail

    def has_collection(self, *args, **kwargs):
        self._check()
        return self.exists

    def list_collections(self):
        self._check()
        return ["offline-test-collection"] if self.exists else []

    def create_collection(self, *args, **kwargs):
        self._check()
        self.exists = True
        self.dimension = kwargs.get("dimension", self.dimension)

    def describe_collection(self, *args, **kwargs):
        self._check()
        scalar_names = ["id", "session_id", "document_id", "title", "source", "content", "chunk_index"]
        return {"fields": [{"name": name} for name in scalar_names] + [
            {"name": "embedding", "type": 101, "params": {"dim": self.dimension}}
        ]}

    def insert(self, collection_name=None, data=None, **kwargs):
        self._check()
        batch = data or []
        for row in batch:
            assert len(row["embedding"]) == self.dimension, "Milvus double rejects invalid vector shape"
            self.rows.append(dict(row))
        return {"insert_count": len(batch)}

    @staticmethod
    def _matches(row: dict, expression: str) -> bool:
        if not expression:
            return True
        clauses = re.split(r"\s+(?:and|&&)\s+", expression)
        for clause in clauses:
            equal = re.fullmatch(r'\s*(\w+)\s*==\s*[\"\']([^\"\']+)[\"\']\s*', clause)
            if equal:
                if str(row.get(equal[1])) != equal[2]:
                    return False
                continue
            raise AssertionError(f"Unsupported test filter; extend the double explicitly: {clause!r}")
        return True

    def search(self, collection_name=None, data=None, filter="", limit=5, output_fields=None, **kwargs):
        self._check()
        self.search_filters.append(filter)
        results = []
        for vector in data:
            matching = [row for row in self.rows if self._matches(row, filter)]
            ranking = sorted(
                matching,
                key=lambda row: sum(left * right for left, right in zip(vector, row["embedding"])),
                reverse=True,
            )[:limit]
            results.append([
                {"id": row.get("id"), "distance": 0.9,
                 "entity": {name: row[name] for name in (output_fields or row.keys())}}
                for row in ranking
            ])
        return results

    def query(self, collection_name=None, filter="", **kwargs):
        self._check()
        return [dict(row) for row in self.rows if self._matches(row, filter)]

    def delete(self, collection_name=None, filter="", **kwargs):
        self._check()
        self.delete_filters.append(filter)
        before = len(self.rows)
        self.rows = [row for row in self.rows if not self._matches(row, filter)]
        return {"delete_count": before - len(self.rows)}

    def close(self):
        pass

    def flush(self, *args, **kwargs):
        self._check()
