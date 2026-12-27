"""LangGraph 스트림 -> 제품 SSE 7종 매핑.

계약 (docs/ARCHITECTURE_PROPOSAL.md §4.3):
  run.start · message.delta · tool.call · tool.approval.required · tool.result · run.end · run.error

LangGraph `astream_events` 원문을 그대로 노출하지 않고 여기서 얇게 매핑한다.
reasoning(content block type != text)은 message.delta에 섞지 않는다 — 계약에 없는 이벤트다.
"""

from __future__ import annotations

import json
import time
from typing import Any, AsyncIterator

from .config import ProviderProfile, redact

EVENT_TYPES = (
    "run.start",
    "message.delta",
    "tool.call",
    "tool.approval.required",
    "tool.result",
    "run.end",
    "run.error",
)

REPLY_CHAR_LIMIT = 500
TASK_RESULT_CHAR_LIMIT = 8000
TOOL_RESULT_LIMIT = 200_000


def format_sse(event: dict) -> str:
    """SSE wire: event 이름 + JSON data. data 안의 type과 event 필드는 항상 같다."""
    payload = json.dumps(event, ensure_ascii=False, default=str)
    return f"event: {event['type']}\ndata: {payload}\n\n"


def text_of(content: Any) -> str:
    """str / content-block list / list[str] 모두 텍스트로 평탄화 (reasoning 제외)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out: list[str] = []
        for block in content:
            if isinstance(block, str):
                out.append(block)
            elif isinstance(block, dict) and block.get("type") in ("text", "output_text"):
                out.append(str(block.get("text", "")))
        return "".join(out)
    return str(content)


def _event(event_type: str, run_id: str, thread_id: str, **fields) -> dict:
    return {"type": event_type, "run_id": run_id, "thread_id": thread_id, **fields}


def _usage_of(msg: Any) -> dict | None:
    usage = getattr(msg, "usage_metadata", None)
    return dict(usage) if usage else None


def _field(msg: Any, name: str, default: Any = "") -> Any:
    """체크포인트에서 복원된 메시지가 dict/객체 어느 쪽이어도 같은 값을 읽는다(B0.1 데이터 경계)."""
    if isinstance(msg, dict):
        return msg.get(name, default)
    return getattr(msg, name, default)


def _is_ai(msg: Any) -> bool:
    """langchain-core 1.x: chunk는 type이 'AIMessageChunk', 집계 메시지는 'ai'."""
    marker = _field(msg, "type", "") or type(msg).__name__
    return marker in ("ai", "chat", "AIMessage", "AIMessageChunk")


def _is_tool(msg: Any) -> bool:
    marker = _field(msg, "type", "") or type(msg).__name__
    return marker in ("tool", "ToolMessage")


def _tool_calls_of(msg: Any) -> list[dict]:
    calls = _field(msg, "tool_calls", None) or []
    out = []
    for call in calls:
        if isinstance(call, dict):
            out.append({"call_id": call.get("id") or "", "name": call.get("name") or "",
                        "args": call.get("args") or {}})
        else:  # langchain ToolCall 객체 등 구버전 표현
            out.append({"call_id": getattr(call, "id", "") or "", "name": getattr(call, "name", "") or "",
                        "args": getattr(call, "args", {}) or {}})
    return out


def _interrupt_payload(value: Any) -> dict:
    """HumanInTheLoopMiddleware(batched)의 HITLRequest를 UI가 쓸 수 있는 형태로 축약."""
    if isinstance(value, dict):
        actions = value.get("action_requests") or []
        configs = value.get("review_configs") or []
        allowed = [c.get("allowed_decisions") or [] for c in configs if isinstance(c, dict)]
        tools = []
        for action in actions:
            if isinstance(action, dict):
                tools.append({"name": action.get("name"), "args": action.get("args") or {},
                              "description": str(action.get("description") or "")[:600]})
        if not tools:
            tools = [{"name": None, "args": {}, "description": ""}]
        return {"tools": tools, "allowed_decisions": next(iter(allowed), ["approve", "reject"]),
                "raw_keys": sorted(value.keys())}
    return {"tools": [{"name": str(value)[:80], "args": {}, "description": ""}],
            "allowed_decisions": ["approve", "reject"], "raw_type": type(value).__name__}


def _plain(content: Any) -> str:
    """user/system 메시지를 프런트 복원용 텍스트로 평탄화 (이미지 블록은 자리표시)."""
    if isinstance(content, dict):
        return text_of(content)
    if isinstance(content, list):
        notes = [f"[이미지 첨부 {i + 1}]" for i, block in enumerate(content)
                 if isinstance(block, dict) and block.get("type") == "image_url"]
        base = text_of(content)
        return " ".join(x for x in [base, *notes] if x)
    return text_of(content)


def history_of(messages: list) -> list[dict]:
    """checkpointer의 messages -> 프런트 복원용 {role, parts} (assistant-ui ThreadMessageLike 호환)."""
    out: list[dict] = []
    by_call: dict[str, dict] = {}
    plan_part: dict | None = None
    for msg in messages:
        if not isinstance(msg, (dict,)) and not hasattr(msg, "content"):
            continue
        kind = _field(msg, "type", "") or type(msg).__name__
        if _is_ai(msg):
            parts: list[dict] = []
            text = _plain(_field(msg, "content", ""))
            if text:
                parts.append({"type": "text", "text": text})
            for call in _tool_calls_of(msg):
                if call["name"] == "write_todos" and plan_part is not None:
                    # 한 턴 안의 write_todos 갱신은 하나의 계획 카드로 합친다(최신 native 상태).
                    plan_part["toolCallId"] = call["call_id"] or plan_part["toolCallId"]
                    plan_part["args"] = call["args"]
                    plan_part["argsText"] = json.dumps(call["args"], ensure_ascii=False, default=str)[:2000]
                    if call["call_id"]:
                        by_call[call["call_id"]] = plan_part
                    continue
                part = {"type": "tool-call", "toolCallId": call["call_id"], "toolName": call["name"],
                        "args": call["args"],
                        "argsText": json.dumps(call["args"], ensure_ascii=False, default=str)[:2000]}
                if call["name"] == "write_todos":
                    plan_part = part
                if call["call_id"]:
                    by_call[call["call_id"]] = part
                parts.append(part)
            if parts:
                out.append({"role": "assistant", "parts": parts})
        elif _is_tool(msg):
            part = by_call.get(_field(msg, "tool_call_id", "") or "")
            if part is not None:
                full = text_of(_field(msg, "content", ""))
                # SSE와 복원이 같은 길이를 보여야 한다. task는 스트리밍과 동일한 상한을 쓴다.
                limit = TASK_RESULT_CHAR_LIMIT if _field(msg, "name", "") == "task" else TOOL_RESULT_LIMIT
                part["result"] = full[:limit]
                part["resultChars"] = len(full)
                part["resultTruncated"] = len(full) > limit
                part["isError"] = (_field(msg, "status", "success") or "success") != "success"
        else:
            plan_part = None
            text = _plain(_field(msg, "content", ""))
            if text:
                out.append({"role": "user" if kind in ("human", "chat") else "system",
                            "parts": [{"type": "text", "text": text[:8000]}]})
    return out


async def stream_run(
    graph,
    *,
    inputs: Any,
    profile: ProviderProfile,
    thread_id: str,
    run_id: str,
    secrets: list[str],
    recursion_limit: int = 40,
    on_approval=None,
) -> AsyncIterator[dict]:
    """한 번의 run을 7종 이벤트 스트림으로 변환한다. run.error로 끝나도 예외를 바깥에 던지지 않는다."""
    started = time.monotonic()
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    deltas = 0
    tools_seen: set[str] = set()
    approvals: list[dict] = []
    finish_reason: str | None = None  # provider가 보고한 마지막 종료 사유 (observed)

    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit}
    try:
        yield _event("run.start", run_id, thread_id, provider=profile.name, kind=profile.kind,
                     model=profile.model, at=time.time())

        async for item in graph.astream(inputs, config, stream_mode=["messages", "updates"], subgraphs=True):
            if isinstance(item, tuple) and len(item) == 3:
                namespace, mode, chunk = item
            elif isinstance(item, tuple) and len(item) == 2:
                namespace, mode, chunk = (), item[0], item[1]
            else:
                continue

            node = ""
            if namespace:
                node = "/".join(str(part).split(":")[0] for part in namespace)

            if mode == "messages":
                msg, meta = chunk if isinstance(chunk, tuple) and len(chunk) == 2 else (chunk, {})
                meta = meta if isinstance(meta, dict) else {}
                if not _is_ai(msg):
                    continue
                text = text_of(msg.content)
                # 서브그래프(namespace가 비어 있지 않음)의 AI 텍스트는 Subagent 실행 행의 상세로만 남긴다.
                # 부모 타임라인에는 부모 그래프의 응답만 흘려보낸다 — 위임 결과는 task
                # ToolMessage 하나로 이미 부모에 전달된다(중복 결과 금지).
                if text and not namespace:
                    deltas += 1
                    yield _event("message.delta", run_id, thread_id, delta=text,
                                 node=node or meta.get("langgraph_node", ""))
                usage = _usage_of(msg)
                if usage:
                    totals["input_tokens"] += int(usage.get("input_tokens") or 0)
                    totals["output_tokens"] += int(usage.get("output_tokens") or 0)
                    totals["total_tokens"] += int(usage.get("total_tokens") or 0)
                chunk_reason = (getattr(msg, "response_metadata", None) or {}).get("finish_reason")
                if chunk_reason and not namespace:
                    finish_reason = str(chunk_reason)

            elif mode == "updates" and isinstance(chunk, dict):
                for key, update in chunk.items():
                    if key == "__interrupt__":
                        interrupts = update if isinstance(update, (list, tuple)) else [update]
                        for intr in interrupts:
                            value = getattr(intr, "value", intr)
                            payload = _interrupt_payload(value)
                            approvals.append(payload)
                            if on_approval is not None:
                                await on_approval(payload)
                            yield _event("tool.approval.required", run_id, thread_id,
                                         interrupt_id=getattr(intr, "id", None), **payload)
                        continue
                    if namespace:
                        # 서브그래프 내부의 tool.call/tool.result 는 부모 실행 행이 아니다.
                        # (승인 인터럽트는 위에서 namespace와 무관하게 전달한다.)
                        continue
                    if not isinstance(update, dict):
                        continue
                    for msg in update.get("messages") or []:
                        if _is_ai(msg):
                            # provider가 보고한 실제 종료 사유를 보존한다. 하드코딩하면
                            # reasoning이 max_tokens를 다 써 텍스트가 0개인 run도 "stop"으로 보였다 (Phase 3 결함).
                            reason = (getattr(msg, "response_metadata", None) or {}).get("finish_reason")
                            if reason:
                                finish_reason = str(reason)
                            for call in _tool_calls_of(msg):
                                if call["call_id"] and call["call_id"] in tools_seen:
                                    continue
                                tools_seen.add(call["call_id"] or call["name"])
                                yield _event("tool.call", run_id, thread_id, **call)
                        elif _is_tool(msg):
                            name = getattr(msg, "name", "") or ""
                            # task 결과는 Subagent 행의 상세에서 실제 반환 내용을 확인해야 하므로
                            # 더 넓게 전달한다. 다른 도구는 기존 500자 미리보기를 유지한다.
                            limit = TASK_RESULT_CHAR_LIMIT if name == "task" else REPLY_CHAR_LIMIT
                            yield _event("tool.result", run_id, thread_id,
                                         call_id=getattr(msg, "tool_call_id", "") or "",
                                         name=name,
                                         content_head=text_of(msg.content)[:limit],
                                         status=getattr(msg, "status", "success"))

        status = "interrupted" if approvals else "completed"
        yield _event("run.end", run_id, thread_id, status=status,
                     finish_reason=finish_reason or "stop",
                     truncated=finish_reason == "length",
                     delta_count=deltas, usage=totals,
                     elapsed_ms=round((time.monotonic() - started) * 1000), approvals=len(approvals))
    except Exception as exc:  # noqa: BLE001 - 진단을 SSE 이벤트로 변환한다
        message = redact(f"{type(exc).__name__}: {exc}", secrets)[:400]
        yield _event("run.error", run_id, thread_id, code=type(exc).__name__, message=message,
                     elapsed_ms=round((time.monotonic() - started) * 1000), retryable=True)
