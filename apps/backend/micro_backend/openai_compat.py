"""Protocol-level OpenAI-compatible bridge for provider tool_call extra_content.

Some OpenAI-compatible endpoints (e.g. Gemini 3.x via AI Gateway) attach provider-specific
metadata such as ``extra_content.google.thought_signature`` to assistant ``tool_calls``
chunks and require the exact ``extra_content`` object to be echoed back on subsequent
turns. Standard ``langchain-openai`` drops unknown ``tool_call`` fields during message
serialization.

This module wraps the underlying ``httpx`` transport on OpenAI-compatible chat models
created by ``chai_host.model.build_chat_model`` so any ``extra_content`` returned on a
``tool_call`` is cached by ``tool_call.id`` (bounded LRU) and transparently re-attached
when that ``tool_call`` is sent back in a later ``/chat/completions`` request.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
from typing import Any

import httpx

log = logging.getLogger("micro_backend.openai_compat")

_MAX_CACHE_ENTRIES = 512
_INSTALLED = False


class _ExtraCache:
    """Bounded LRU mapping ``tool_call_id -> extra_content``."""

    def __init__(self, maxsize: int = _MAX_CACHE_ENTRIES) -> None:
        self._maxsize = maxsize
        self._data: OrderedDict[str, Any] = OrderedDict()

    def put(self, call_id: str, extra_content: Any) -> None:
        if not call_id or extra_content is None:
            return
        self._data[call_id] = extra_content
        self._data.move_to_end(call_id)
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def get(self, call_id: str) -> Any | None:
        val = self._data.get(call_id)
        if val is not None:
            self._data.move_to_end(call_id)
        return val


_SHARED_CACHE = _ExtraCache()


def _extract_from_payload(payload: Any, cache: _ExtraCache, idx_to_id: dict[int, str]) -> None:
    if not isinstance(payload, dict):
        return
    choices = payload.get("choices")
    if not isinstance(choices, list):
        return
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        for container_key in ("delta", "message"):
            container = choice.get(container_key)
            if not isinstance(container, dict):
                continue
            tcs = container.get("tool_calls")
            if not isinstance(tcs, list):
                continue
            for pos, tc in enumerate(tcs):
                if not isinstance(tc, dict):
                    continue
                idx = tc.get("index")
                key_idx = idx if isinstance(idx, int) else pos
                cid = tc.get("id")
                if isinstance(cid, str) and cid:
                    idx_to_id[key_idx] = cid
                else:
                    cid = idx_to_id.get(key_idx)
                extra = tc.get("extra_content")
                if cid and extra is not None:
                    cache.put(cid, extra)


def _inject_into_request_bytes(body: bytes, cache: _ExtraCache) -> bytes | None:
    if not body:
        return None
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    messages = data.get("messages")
    if not isinstance(messages, list):
        return None
    modified = False
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        tcs = msg.get("tool_calls")
        if not isinstance(tcs, list):
            continue
        for tc in tcs:
            if not isinstance(tc, dict) or "extra_content" in tc:
                continue
            cid = tc.get("id")
            if isinstance(cid, str):
                extra = cache.get(cid)
                if extra is not None:
                    tc["extra_content"] = extra
                    modified = True
    if not modified:
        return None
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def _rebuild_request(request: httpx.Request, new_body: bytes) -> httpx.Request:
    headers = httpx.Headers(
        [(k, v) for k, v in request.headers.multi_items() if k.lower() != "content-length"]
    )
    return httpx.Request(
        method=request.method,
        url=request.url,
        headers=headers,
        content=new_body,
        extensions=request.extensions,
    )


class _InspectingAsyncByteStream(httpx.AsyncByteStream):
    def __init__(self, inner: httpx.AsyncByteStream, cache: _ExtraCache, *, is_sse: bool) -> None:
        self._inner = inner
        self._cache = cache
        self._is_sse = is_sse
        self._buf = bytearray()
        self._idx_to_id: dict[int, str] = {}

    def _process_sse_lines(self) -> None:
        while True:
            nl = self._buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(self._buf[:nl]).decode("utf-8", errors="replace").strip()
            del self._buf[: nl + 1]
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            try:
                _extract_from_payload(json.loads(raw), self._cache, self._idx_to_id)
            except (ValueError, TypeError):
                pass

    async def __aiter__(self):
        async for chunk in self._inner:
            if chunk:
                if self._is_sse:
                    self._buf.extend(chunk)
                    self._process_sse_lines()
                elif len(self._buf) < 2 * 1024 * 1024:
                    self._buf.extend(chunk)
            yield chunk
        if self._is_sse and self._buf:
            self._buf.append(ord("\n"))
            self._process_sse_lines()
        elif not self._is_sse and self._buf:
            try:
                _extract_from_payload(json.loads(bytes(self._buf)), self._cache, self._idx_to_id)
            except (ValueError, TypeError):
                pass

    async def aclose(self) -> None:
        await self._inner.aclose()


class _InspectingSyncByteStream(httpx.SyncByteStream):
    def __init__(self, inner: httpx.SyncByteStream, cache: _ExtraCache, *, is_sse: bool) -> None:
        self._inner = inner
        self._cache = cache
        self._is_sse = is_sse
        self._buf = bytearray()
        self._idx_to_id: dict[int, str] = {}

    def _process_sse_lines(self) -> None:
        while True:
            nl = self._buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(self._buf[:nl]).decode("utf-8", errors="replace").strip()
            del self._buf[: nl + 1]
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            try:
                _extract_from_payload(json.loads(raw), self._cache, self._idx_to_id)
            except (ValueError, TypeError):
                pass

    def __iter__(self):
        for chunk in self._inner:
            if chunk:
                if self._is_sse:
                    self._buf.extend(chunk)
                    self._process_sse_lines()
                elif len(self._buf) < 2 * 1024 * 1024:
                    self._buf.extend(chunk)
            yield chunk
        if self._is_sse and self._buf:
            self._buf.append(ord("\n"))
            self._process_sse_lines()
        elif not self._is_sse and self._buf:
            try:
                _extract_from_payload(json.loads(bytes(self._buf)), self._cache, self._idx_to_id)
            except (ValueError, TypeError):
                pass

    def close(self) -> None:
        self._inner.close()


class _ToolCallExtraAsyncTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, cache: _ExtraCache) -> None:
        self._inner = inner
        self._cache = cache

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        is_chat = request.method == "POST" and request.url.path.endswith("/chat/completions")
        if is_chat:
            body = await request.aread()
            patched = _inject_into_request_bytes(body, self._cache)
            if patched is not None:
                request = _rebuild_request(request, patched)
        response = await self._inner.handle_async_request(request)
        if is_chat and response.status_code == 200:
            ctype = response.headers.get("content-type", "").lower()
            is_sse = "text/event-stream" in ctype
            return httpx.Response(
                status_code=response.status_code,
                headers=response.headers,
                stream=_InspectingAsyncByteStream(response.stream, self._cache, is_sse=is_sse),
                extensions=response.extensions,
            )
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


class _ToolCallExtraSyncTransport(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport, cache: _ExtraCache) -> None:
        self._inner = inner
        self._cache = cache

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        is_chat = request.method == "POST" and request.url.path.endswith("/chat/completions")
        if is_chat:
            body = request.read()
            patched = _inject_into_request_bytes(body, self._cache)
            if patched is not None:
                request = _rebuild_request(request, patched)
        response = self._inner.handle_request(request)
        if is_chat and response.status_code == 200:
            ctype = response.headers.get("content-type", "").lower()
            is_sse = "text/event-stream" in ctype
            return httpx.Response(
                status_code=response.status_code,
                headers=response.headers,
                stream=_InspectingSyncByteStream(response.stream, self._cache, is_sse=is_sse),
                extensions=response.extensions,
            )
        return response

    def close(self) -> None:
        self._inner.close()


def _wrap_chat_model_transports(model: Any) -> Any:
    """Wrap underlying httpx transports on a ChatOpenAI instance if present."""
    for attr in ("root_async_client", "root_client"):
        root = getattr(model, attr, None)
        http_client = getattr(root, "_client", None) if root is not None else None
        transport = getattr(http_client, "_transport", None) if http_client is not None else None
        if transport is None:
            continue
        if isinstance(transport, (_ToolCallExtraAsyncTransport, _ToolCallExtraSyncTransport)):
            continue
        if isinstance(transport, httpx.AsyncBaseTransport):
            http_client._transport = _ToolCallExtraAsyncTransport(transport, _SHARED_CACHE)
        elif isinstance(transport, httpx.BaseTransport):
            http_client._transport = _ToolCallExtraSyncTransport(transport, _SHARED_CACHE)
    return model


def install_tool_call_extra_bridge() -> None:
    """Idempotently wrap ``chai_host.model.build_chat_model`` (and ``chai_host.agent``)."""
    global _INSTALLED
    if _INSTALLED:
        return
    from chai_host import agent as chai_agent, model as chai_model

    orig = chai_model.build_chat_model

    def _wrapped_build_chat_model(*args: Any, **kwargs: Any) -> Any:
        chat_model = orig(*args, **kwargs)
        try:
            _wrap_chat_model_transports(chat_model)
        except Exception as exc:  # noqa: BLE001 - best-effort transport wrapper
            log.warning("tool_call extra_content bridge wrap skipped: %s", exc)
        return chat_model

    chai_model.build_chat_model = _wrapped_build_chat_model
    if getattr(chai_agent, "build_chat_model", None) is orig:
        chai_agent.build_chat_model = _wrapped_build_chat_model
    _INSTALLED = True
    log.info("installed OpenAI-compatible tool_call extra_content roundtrip bridge")
