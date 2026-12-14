"""파생 임베딩 인덱스 — 원문은 LangGraph store가 소유하고 여기는 검색용 사본만.

- reindex(): store의 메모리 파일(/memories/…)을 청크로 쪼개 임베딩한다.
- search(): 쿼리 임베딩과 코사인 유사도 상위 k를 돌려준다.
- 인덱스는 언제든 버리고 다시 만들 수 있다(이중 저장·이중 권위 아님).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import struct
import threading
import time
from pathlib import Path

from .config import MEMORY_NAMESPACE, memory_path_for_namespace
from .embeddings import EmbeddingClient, cosine

CHUNK_CHARS = 900
SCHEMA = """
CREATE TABLE IF NOT EXISTS recall_index (
  ns       TEXT NOT NULL,
  key      TEXT NOT NULL,
  ord      INTEGER NOT NULL,
  text     TEXT NOT NULL,
  vec      BLOB NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (ns, key, ord)
);
CREATE TABLE IF NOT EXISTS recall_meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);
"""


def _ns_list(namespaces, default) -> tuple[str, ...]:
    """네임스페이스 튜플들을 문자열 목록으로 정규화한다(중복 제거, 순서 유지)."""
    out: list[str] = []
    for ns in namespaces or (default,):
        text = ns if isinstance(ns, str) else "/".join(ns)
        if text not in out:
            out.append(text)
    return tuple(out)


def _placeholders(values) -> str:
    return ",".join("?" for _ in values)


def _chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    parts = [text[i:i + size] for i in range(0, len(text), size)]
    return parts or []


def _pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _unpack(blob: bytes) -> list[float]:
    count = len(blob) // 4
    return list(struct.unpack(f"{count}f", blob))


class RecallIndex:
    """파생 인덱스 전용 SQLite. 이벤트 루프 외 스레드(to_thread)에서 쓰므로 check_same_thread=False + 락."""

    def __init__(self, path: Path, namespace: tuple[str, ...] = ("chai", "memories")):
        self.path = path
        self.namespace = namespace
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    async def reindex(self, store, client: EmbeddingClient, namespaces=None) -> dict:
        """지정 네임스페이스(User/Workspace)의 메모리 항목을 다시 임베딩해 인덱스를 교체한다.

        네임스페이스별 행만 지우므로 다른 Scope의 인덱스는 그대로 둔다. 임베딩이 실패하면
        기존 인덱스를 지우기 전에 예외가 나므로 데이터/검색 상태가 보존된다.
        """
        scopes = _ns_list(namespaces, self.namespace)
        items: list[tuple[str, object]] = []
        for ns in scopes:
            for item in await store.asearch(tuple(ns.split("/")), limit=100):
                items.append((ns, item))
        rows: list[tuple[str, str, int, str, bytes]] = []
        for ns, item in items:
            value = item.value if isinstance(item.value, dict) else {}
            text = str(value.get("content", ""))
            for ordinal, chunk in enumerate(_chunks(text)):
                rows.append((ns, item.key, ordinal, chunk, b""))
        if not rows:
            with self._lock:
                self._db.execute(f"DELETE FROM recall_index WHERE ns IN ({_placeholders(scopes)})", scopes)
                self._db.commit()
            return {"indexed": 0, "sources": len(items), "dim": None, "namespaces": list(scopes)}

        vectors = await asyncio.to_thread(client.embed, [r[3] for r in rows])
        now = time.time()
        with self._lock:
            self._db.execute(f"DELETE FROM recall_index WHERE ns IN ({_placeholders(scopes)})", scopes)
            self._db.executemany(
                "INSERT INTO recall_index(ns,key,ord,text,vec,updated_at) VALUES(?,?,?,?,?,?)",
                [(r[0], r[1], r[2], r[3], _pack(v), now) for r, v in zip(rows, vectors, strict=True)],
            )
            self._db.commit()
        return {"indexed": len(rows), "sources": len(items), "dim": len(vectors[0]),
                "namespaces": list(scopes)}

    async def sync(self, store, client: EmbeddingClient, namespaces=None) -> bool:
        """원본 Store와 Index 지문을 비교해 변경 시에만 재색인한다(삭제/수정 반영).

        지문은 Scope 집합별로 따로 저장한다 — Workspace A의 변경이 B의 지문을 흔들지 않는다.
        """
        scopes = _ns_list(namespaces, self.namespace)
        items: list[tuple[str, object]] = []
        for ns in scopes:
            for item in await store.asearch(tuple(ns.split("/")), limit=100):
                items.append((ns, item))
        digest = hashlib.sha256()
        for ns, item in items:
            value = item.value if isinstance(item.value, dict) else {}
            digest.update(ns.encode())
            digest.update(item.key.encode())
            digest.update(str(value.get("content", "")).encode())
        signature = digest.hexdigest()
        signature_key = "signature::" + "|".join(scopes)
        with self._lock:
            row = self._db.execute("SELECT value FROM recall_meta WHERE key=?", (signature_key,)).fetchone()
            chunks = self._db.execute(
                f"SELECT COUNT(*) FROM recall_index WHERE ns IN ({_placeholders(scopes)})", scopes
            ).fetchone()[0]
        if row and row[0] == signature and chunks:
            return False
        await self.reindex(store, client, scopes)
        with self._lock:
            self._db.execute("INSERT INTO recall_meta(key,value) VALUES(?,?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (signature_key, signature))
            self._db.commit()
        return True

    def search(self, client: EmbeddingClient, query: str, k: int = 3,
               min_score: float = 0.2, namespaces=None) -> list[dict]:
        scopes = _ns_list(namespaces, self.namespace)
        qvec = client.embed([query])[0]
        out = []
        with self._lock:
            rows = self._db.execute(
                f"SELECT ns,key,ord,text,vec FROM recall_index WHERE ns IN ({_placeholders(scopes)})",
                scopes,
            ).fetchall()
        for ns, key, ordinal, text, blob in rows:
            score = round(cosine(qvec, _unpack(blob)), 4)
            if score < min_score:
                continue
            out.append({"namespace": ns, "key": key, "path": memory_path_for_namespace(key, ns),
                        "chunk": ordinal, "scope": "user" if ns == "/".join(MEMORY_NAMESPACE) else "workspace",
                        "score": score, "text": text[:400]})
        out.sort(key=lambda x: -x["score"])
        return out[:max(0, min(k, 10))]

    def drop(self, key: str, namespaces=None) -> int:
        """원본 삭제 시 파생 Index도 즉시 제거한다. 원본이 없으면 검색에서도 제외된다."""
        scopes = _ns_list(namespaces, self.namespace)
        with self._lock:
            cursor = self._db.execute(
                f"DELETE FROM recall_index WHERE key=? AND ns IN ({_placeholders(scopes)})",
                (key, *scopes),
            )
            self._db.commit()
            return cursor.rowcount or 0

    def stats(self, namespaces=None) -> dict:
        scopes = _ns_list(namespaces, self.namespace)
        with self._lock:
            rows = self._db.execute(
                f"SELECT ns, COUNT(*), COALESCE(MAX(updated_at),0) FROM recall_index "
                f"WHERE ns IN ({_placeholders(scopes)}) GROUP BY ns",
                scopes,
            ).fetchall()
        chunks = sum(row[1] for row in rows)
        indexed_at = max((row[2] for row in rows), default=0) or None
        return {"chunks": chunks, "indexed_at": indexed_at,
                "namespaces": {row[0]: row[1] for row in rows}}

    def __repr__(self) -> str:  # pragma: no cover
        return json.dumps(self.stats())
