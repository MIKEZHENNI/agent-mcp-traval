"""SQLite metadata and durable conversation transcripts, isolated by UUID."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from app.errors import AppError


def validate_session_id(value: str) -> str:
    try:
        parsed = UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise AppError("invalid_session", "会话 ID 格式无效。", 422) from None
    if str(parsed) != value:
        raise AppError("invalid_session", "会话 ID 必须使用标准 UUID 格式。", 422)
    return value


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class SessionStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    messages TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                    title TEXT NOT NULL, source TEXT NOT NULL,
                    chunks INTEGER NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS doc_session ON documents(session_id);
            """)
            db.execute("""CREATE TABLE IF NOT EXISTS graph_heads (
                session_id TEXT PRIMARY KEY, checkpoint_id TEXT NOT NULL, review_id TEXT
            )""")

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def create_session(self, title: str = "新旅程") -> dict:
        session_id, now = str(uuid4()), timestamp()
        title = title.strip()[:80] or "新旅程"
        with self._lock, self._connection() as db:
            db.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (session_id, title, now, now, "[]"))
        return self.get_session(session_id)

    def get_session(self, session_id: str) -> dict:
        validate_session_id(session_id)
        with self._lock, self._connection() as db:
            row = db.execute("""SELECT sessions.*, graph_heads.review_id FROM sessions
                LEFT JOIN graph_heads ON sessions.id=graph_heads.session_id WHERE sessions.id=?""", (session_id,)).fetchone()
        if not row:
            raise AppError("session_not_found", "会话不存在，请新建旅程。", 404)
        result = dict(row)
        result["messages"] = json.loads(result["messages"])
        return result

    def list_sessions(self) -> list[dict]:
        with self._lock, self._connection() as db:
            rows = db.execute("SELECT id,title,created_at,updated_at FROM sessions ORDER BY updated_at DESC").fetchall()
        return [dict(row) for row in rows]

    def save_messages(self, session_id: str, messages: list) -> None:
        self.get_session(session_id)
        with self._lock, self._connection() as db:
            db.execute("UPDATE sessions SET messages=?,updated_at=? WHERE id=?", (
                json.dumps(messages, ensure_ascii=False), timestamp(), session_id,
            ))

    def graph_head(self, session_id):
        with self._connection() as db:
            row = db.execute("SELECT checkpoint_id, review_id FROM graph_heads WHERE session_id=?", (session_id,)).fetchone()
            return tuple(row) if row else (None, None)

    def commit_turn(self, session_id, messages, checkpoint_id, review_id, title):
        with self._lock, self._connection() as db:
            updated = db.execute("""UPDATE sessions SET messages=?, updated_at=?,
                title=CASE WHEN title='新旅程' THEN ? ELSE title END WHERE id=?""",
                (json.dumps(messages, ensure_ascii=False), timestamp(), title[:32], session_id))
            if not updated.rowcount:
                raise AppError("session_not_found", "会话不存在。", 404)
            db.execute("INSERT OR REPLACE INTO graph_heads VALUES (?, ?, ?)", (session_id, checkpoint_id, review_id))

    def update_title(self, session_id: str, title: str) -> None:
        self.get_session(session_id)
        with self._lock, self._connection() as db:
            db.execute("UPDATE sessions SET title=?,updated_at=? WHERE id=?", (title.strip()[:80], timestamp(), session_id))

    def delete_session(self, session_id: str) -> None:
        self.get_session(session_id)
        with self._lock, self._connection() as db:
            db.execute("DELETE FROM documents WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM graph_heads WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM sessions WHERE id=?", (session_id,))

    def add_document(self, document: dict) -> None:
        with self._lock, self._connection() as db:
            db.execute("INSERT INTO documents VALUES (?,?,?,?,?,?)", (
                document["id"], document["session_id"], document["title"],
                document["source"], document["chunks"], document["created_at"],
            ))

    def list_documents(self, session_id: str) -> list[dict]:
        self.get_session(session_id)
        with self._lock, self._connection() as db:
            rows = db.execute("SELECT * FROM documents WHERE session_id=? ORDER BY created_at DESC", (session_id,)).fetchall()
        return [dict(row) for row in rows]

    def delete_document(self, session_id: str, document_id: str) -> None:
        with self._lock, self._connection() as db:
            db.execute("DELETE FROM documents WHERE id=? AND session_id=?", (document_id, session_id))
