"""워크스페이스 레지스트리 + 실제 파일 접근 (WO-CHAI-B02-S01 U01/U02).

- 레지스트리는 SQLite(`workspaces.sqlite3`)에 둔다. 세션/체크포인트/스토어와 같은 데이터 폴더.
- 등록 해제는 레지스트리 행만 지운다 — 실제 폴더·파일은 절대 건드리지 않는다 (U01).
- 모든 파일 연산은 등록된 루트 아래로만 해석한다: `..`, `~`, 루트 밖 절대경로,
  심볼릭 링크로 루트를 벗어나는 경로를 거부한다 (U02 경계).
- 에이전트는 같은 루트를 Deep Agents `FilesystemBackend(virtual_mode=True)`의 `/workspace/`
  라우트로 본다 — UI와 에이전트가 같은 실제 파일을 참조한다.
"""

from __future__ import annotations

import base64
import os
import shutil
import time
import uuid
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
  id             TEXT PRIMARY KEY,
  name           TEXT NOT NULL,
  path           TEXT NOT NULL,
  created_at     REAL NOT NULL,
  updated_at     REAL NOT NULL,
  last_opened_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);
"""

MAX_PREVIEW_BYTES = 2 * 1024 * 1024
MAX_WRITE_CHARS = 2_000_000


class WorkspaceError(ValueError):
    """사용자에게 그대로 보여줄 수 있는 워크스페이스/경로 오류."""


def normalize_root(raw: str) -> Path:
    text = (raw or "").strip()
    if not text:
        raise WorkspaceError("폴더 경로가 비어 있습니다")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise WorkspaceError("절대 경로만 등록할 수 있습니다")
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise WorkspaceError(f"경로 해석 실패: {exc}") from exc
    if not resolved.is_dir():
        raise WorkspaceError(f"폴더가 없습니다: {resolved}")
    return resolved


def resolve_inside(root: str | Path, rel: str) -> Path:
    """가상 경로(/a/b) -> 루트 안의 실제 경로. 탈출 시 WorkspaceError."""
    base = Path(root).expanduser().resolve()
    vpath = "/" + (rel or "").lstrip("/")
    parts = [p for p in vpath.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or vpath.startswith("~"):
        raise WorkspaceError("경로 이동(..)은 허용되지 않습니다")
    try:
        full = (base / Path(*parts)).resolve()
    except OSError as exc:
        raise WorkspaceError(f"경로 해석 실패: {exc}") from exc
    try:
        full.relative_to(base)
    except ValueError:
        raise WorkspaceError("워크스페이스 밖 경로는 접근할 수 없습니다") from None
    return full


def _rel(root: str | Path, path: Path) -> str:
    base = Path(root).expanduser().resolve()
    return "/" + path.relative_to(base).as_posix()


def _entry(root: str | Path, path: Path) -> dict:
    stat = path.stat()
    return {
        "name": path.name,
        "path": _rel(root, path),
        "type": "dir" if path.is_dir() else "file",
        "size": None if path.is_dir() else stat.st_size,
        "mtime": stat.st_mtime,
    }


def list_dir(root: str | Path, rel: str = "/") -> dict:
    target = resolve_inside(root, rel)
    if not target.is_dir():
        raise WorkspaceError(f"폴더가 아닙니다: {rel}")
    entries = [_entry(root, child) for child in target.iterdir()]
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return {"path": _rel(root, target), "entries": entries}


def read_file(root: str | Path, rel: str) -> dict:
    target = resolve_inside(root, rel)
    if not target.is_file():
        raise WorkspaceError(f"파일이 없습니다: {rel}")
    size = target.stat().st_size
    if size > MAX_PREVIEW_BYTES:
        raise WorkspaceError(f"미리보기는 {MAX_PREVIEW_BYTES // (1024 * 1024)}MB 이하만 지원합니다")
    data = target.read_bytes()
    try:
        if b"\x00" in data:
            raise UnicodeDecodeError("utf-8", data, 0, 1, "NUL")
        return {"path": _rel(root, target), "encoding": "utf-8", "content": data.decode("utf-8"),
                "size": size, "mtime": target.stat().st_mtime}
    except UnicodeDecodeError:
        return {"path": _rel(root, target), "encoding": "base64",
                "content": base64.b64encode(data).decode("ascii"), "size": size,
                "mtime": target.stat().st_mtime}


def _decode(content: str, encoding: str) -> bytes:
    if encoding == "base64":
        try:
            return base64.b64decode(content, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise WorkspaceError(f"base64 디코딩 실패: {exc}") from exc
    return content.encode("utf-8")


def write_file(root: str | Path, rel: str, content: str, encoding: str = "utf-8") -> dict:
    if len(content) > MAX_WRITE_CHARS * 2:
        raise WorkspaceError("파일 내용이 너무 큽니다")
    target = resolve_inside(root, rel)
    if target == Path(root).expanduser().resolve():
        raise WorkspaceError("루트 경로에는 파일을 쓸 수 없습니다")
    if target.is_dir():
        raise WorkspaceError(f"폴더입니다: {rel}")
    data = _decode(content, encoding)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.chai-tmp-{uuid.uuid4().hex[:8]}")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return _entry(root, target)


def mkdir(root: str | Path, rel: str) -> dict:
    target = resolve_inside(root, rel)
    if target.exists():
        raise WorkspaceError(f"이미 있습니다: {rel}")
    if target == Path(root).expanduser().resolve():
        raise WorkspaceError("루트 경로입니다")
    target.mkdir(parents=True)
    return _entry(root, target)


def rename(root: str | Path, src: str, dst: str) -> dict:
    source = resolve_inside(root, src)
    target = resolve_inside(root, dst)
    base = Path(root).expanduser().resolve()
    if source == base or target == base:
        raise WorkspaceError("루트 경로는 이름을 바꿀 수 없습니다")
    if not source.exists():
        raise WorkspaceError(f"대상이 없습니다: {src}")
    if target.exists():
        raise WorkspaceError(f"이미 있습니다: {dst}")
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    return _entry(root, target)


def delete(root: str | Path, rel: str) -> dict:
    target = resolve_inside(root, rel)
    if target == Path(root).expanduser().resolve():
        raise WorkspaceError("루트 경로는 삭제할 수 없습니다")
    if not target.exists() and not target.is_symlink():
        raise WorkspaceError(f"대상이 없습니다: {rel}")
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"path": rel, "deleted": True}


def upload(root: str | Path, dir_rel: str, name: str, data_b64: str) -> dict:
    safe = Path(name or "").name.strip()
    if not safe or safe in (".", ".."):
        raise WorkspaceError("파일 이름이 올바르지 않습니다")
    parent = resolve_inside(root, dir_rel)
    if not parent.is_dir():
        raise WorkspaceError(f"업로드 폴더가 없습니다: {dir_rel}")
    target = resolve_inside(root, f"{_rel(root, parent).rstrip('/')}/{safe}")
    try:
        data = base64.b64decode(data_b64, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise WorkspaceError(f"base64 디코딩 실패: {exc}") from exc
    if len(data) > MAX_PREVIEW_BYTES * 4:
        raise WorkspaceError("업로드 파일이 너무 큽니다")
    target.write_bytes(data)
    return _entry(root, target)


class WorkspaceStore:
    def __init__(self, path: Path):
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def startup(self) -> None:
        self._db = await aiosqlite.connect(self.path)
        await self._db.executescript(SCHEMA)
        await self._db.commit()

    async def shutdown(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    def _require(self) -> aiosqlite.Connection:
        assert self._db is not None, "startup() 전에 호출했다"
        return self._db

    async def list(self) -> list[dict]:
        cursor = await self._require().execute(
            "SELECT id,name,path,created_at,updated_at,last_opened_at FROM workspaces "
            "ORDER BY last_opened_at DESC, name ASC")
        rows = await cursor.fetchall()
        out = []
        for row in rows:
            item = {"id": row[0], "name": row[1], "path": row[2], "created_at": row[3],
                    "updated_at": row[4], "last_opened_at": row[5]}
            path = Path(item["path"])
            item["exists"] = path.is_dir()
            item["writable"] = item["exists"] and os.access(path, os.W_OK)
            out.append(item)
        return out

    async def get(self, workspace_id: str) -> dict | None:
        cursor = await self._require().execute(
            "SELECT id,name,path,created_at,updated_at,last_opened_at FROM workspaces WHERE id=?",
            (workspace_id,))
        row = await cursor.fetchone()
        if row is None:
            return None
        return {"id": row[0], "name": row[1], "path": row[2], "created_at": row[3],
                "updated_at": row[4], "last_opened_at": row[5]}

    async def find_by_path(self, path: Path) -> dict | None:
        cursor = await self._require().execute(
            "SELECT id,name,path,created_at,updated_at,last_opened_at FROM workspaces WHERE path=?",
            (str(path),))
        row = await cursor.fetchone()
        if row is None:
            return None
        return {"id": row[0], "name": row[1], "path": row[2], "created_at": row[3],
                "updated_at": row[4], "last_opened_at": row[5]}

    async def add(self, raw_path: str, name: str | None = None) -> tuple[dict, bool]:
        root = normalize_root(raw_path)
        existing = await self.find_by_path(root)
        if existing is not None:
            await self.touch(existing["id"])
            return existing, True
        label = (name or root.name or str(root)).strip()[:80]
        now = time.time()
        workspace_id = uuid.uuid4().hex
        await self._require().execute(
            "INSERT INTO workspaces(id,name,path,created_at,updated_at,last_opened_at) VALUES(?,?,?,?,?,?)",
            (workspace_id, label, str(root), now, now, now))
        await self._set_meta("active_workspace_id", workspace_id)
        await self._require().commit()
        return {"id": workspace_id, "name": label, "path": str(root), "created_at": now,
                "updated_at": now, "last_opened_at": now}, False

    async def rename(self, workspace_id: str, name: str) -> dict:
        label = (name or "").strip()
        if not label:
            raise WorkspaceError("이름이 비어 있습니다")
        label = label[:80]
        db = self._require()
        await db.execute("UPDATE workspaces SET name=?, updated_at=? WHERE id=?",
                         (label, time.time(), workspace_id))
        await db.commit()
        item = await self.get(workspace_id)
        if item is None:
            raise WorkspaceError("워크스페이스가 없습니다")
        return item

    async def remove(self, workspace_id: str) -> dict:
        """등록 해제 — 레지스트리 행만 지운다. 실제 폴더/파일에는 손대지 않는다."""
        item = await self.get(workspace_id)
        if item is None:
            raise WorkspaceError("워크스페이스가 없습니다")
        db = self._require()
        await db.execute("DELETE FROM workspaces WHERE id=?", (workspace_id,))
        await db.execute("DELETE FROM meta WHERE key='active_workspace_id' AND value=?", (workspace_id,))
        await db.commit()
        return {"id": workspace_id, "removed": True, "path": item["path"], "files_deleted": False}

    async def touch(self, workspace_id: str) -> dict:
        item = await self.get(workspace_id)
        if item is None:
            raise WorkspaceError("워크스페이스가 없습니다")
        now = time.time()
        db = self._require()
        await db.execute("UPDATE workspaces SET last_opened_at=?, updated_at=? WHERE id=?",
                         (now, now, workspace_id))
        await self._set_meta("active_workspace_id", workspace_id)
        await db.commit()
        item["last_opened_at"] = now
        return item

    async def active_id(self) -> str | None:
        cursor = await self._require().execute("SELECT value FROM meta WHERE key='active_workspace_id'")
        row = await cursor.fetchone()
        return row[0] if row else None

    async def _set_meta(self, key: str, value: str) -> None:
        await self._require().execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
