"""Contract-conformant MOCK backend (tests and UI development only — AC-04: never shipped).

Implements the endpoints in packages/agent-contract/endpoints.json with canned, deterministic
behaviour so the web UI can be built and the contract test-suite can run without an engine.
The real backend must pass the very same contract tests (tests/integration/test_contract.py).

Run: python tests/fixtures/mock_backend.py --port 8790
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages" / "agent-contract"))
from contract import CONTRACT_VERSION  # noqa: E402

PROFILE = {"schema": "micro-agent-profile/v1", "id": "mock", "name": "Mock Profile",
           "modules": {"attachments": True, "artifacts": True, "sessions": True, "mcp": False},
           "ui": {"title": "Micro Agent (mock)", "density": "compact", "welcome": "mock backend", "locale": "ko-KR",
                  "suggestions": ["CALL calc", "APPROVE write"]}}


def create_app() -> FastAPI:
    app = FastAPI(title="Micro Agent MOCK backend")
    threads: dict[str, dict] = {}
    cancels: dict[str, asyncio.Event] = {}

    def ev(etype: str, run: str, tid: str, **f) -> dict:
        return {"type": etype, "run_id": run, "thread_id": tid, **f}

    def sse(events):
        async def gen():
            async for e in events:
                yield f"id: {e['run_id']}\nevent: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/healthz")
    async def health():
        return {"status": "ok", "mock": True}

    @app.get("/v1/capabilities")
    async def caps():
        return {"contract_version": CONTRACT_VERSION, "engine": {"name": "MOCK", "source_commit_sha": "mock"},
                "modules": {"chat": True, "attachments": True, "artifacts": True, "sessions": True, "mcp": False,
                            "shell": False}, "mcp_transports": [], "unsupported": ["shell", "execute"],
                "active_profile": "mock"}

    @app.get("/v1/profile/logo")
    async def profile_logo():
        raise HTTPException(status_code=404, detail="the active profile has no logo")

    @app.get("/v1/profile")
    async def profile():
        return PROFILE

    @app.get("/v1/providers")
    async def providers():
        return {"active": "mock", "providers": [{"name": "mock", "kind": "openai", "base_url": None,
                                                 "model": "mock-model", "api_key": "not-required", "ready": True}]}

    @app.get("/v1/sessions")
    async def sessions():
        return {"sessions": [{"thread_id": k, "title": v["title"], "provider": "mock", "model": "mock-model",
                              "turns": len(v["messages"]), "created_at": v["at"], "updated_at": v["at"]}
                             for k, v in sorted(threads.items(), key=lambda kv: -kv[1]["at"])]}

    @app.get("/v1/threads/{tid}")
    async def thread(tid: str):
        t = threads.get(tid) or {"messages": [], "files": {}, "pending": []}
        return {"thread_id": tid, "turns": len(t["messages"]), "messages": t["messages"],
                "files": sorted(t["files"]), "pending": t["pending"], "provider": "mock"}

    @app.get("/v1/threads/{tid}/files")
    async def files(tid: str):
        t = threads.get(tid, {"files": {}})
        return {"thread_id": tid, "files": [{"path": p, "encoding": "utf-8", "chars": len(c)} for p, c in t["files"].items()]}

    @app.get("/v1/threads/{tid}/files/{path:path}")
    async def file(tid: str, path: str):
        content = threads.get(tid, {"files": {}})["files"].get("/" + path)
        if content is None:
            raise HTTPException(404, "no such file")
        return Response(content.encode(), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{Path(path).name}"'})

    async def script(tid: str, run: str, text: str, atts: list):
        t = threads[tid]
        yield ev("run.start", run, tid, provider="mock", kind="openai", model="mock-model", at=time.time())
        stop = cancels.setdefault(tid, asyncio.Event())
        stop.clear()
        if text.startswith("CALL"):
            cid = "call_" + uuid.uuid4().hex[:6]
            yield ev("tool.call", run, tid, call_id=cid, name="calc", args={"expression": "6*7"})
            yield ev("tool.result", run, tid, call_id=cid, name="calc", content_head="6*7 = 42", status="success")
            answer = "결과는 42입니다."
        elif text.startswith("APPROVE"):
            t["pending"] = [{"tools": [{"name": "write_file", "args": {"file_path": "/report.md", "content": "# report"},
                                        "description": "write /report.md"}], "allowed_decisions": ["approve", "reject"]}]
            yield ev("tool.call", run, tid, call_id="call_w", name="write_file", args={"file_path": "/report.md"})
            yield ev("tool.approval.required", run, tid, interrupt_id="i1", **t["pending"][0])
            yield ev("run.end", run, tid, status="interrupted", finish_reason="stop", elapsed_ms=1, approvals=1)
            return
        elif text.startswith("SLOW"):
            answer = " ".join(f"tick{i}" for i in range(200))
        elif text.startswith("FAIL"):
            yield ev("run.error", run, tid, code="ProviderError", message="mock provider failure", retryable=True)
            return
        else:
            names = ", ".join(a.get("name", "") for a in atts)
            answer = f"ECHO: {text}" + (f" (attachments: {names})" if names else "")
        out = ""
        for i in range(0, len(answer), 8):
            if stop.is_set():
                yield ev("run.error", run, tid, code="Cancelled", message="run cancelled", retryable=False)
                return
            out += answer[i:i + 8]
            yield ev("message.delta", run, tid, delta=answer[i:i + 8], node="model")
            await asyncio.sleep(0.05 if text.startswith("SLOW") else 0)
        t["messages"].append({"role": "assistant", "parts": [{"type": "text", "text": out}]})
        yield ev("run.end", run, tid, status="completed", finish_reason="stop", usage={"input_tokens": 1},
                 elapsed_ms=5, approvals=0)

    @app.post("/v1/runs")
    async def runs(request: Request):
        body = await request.json()
        if not isinstance(body.get("message"), str) or not body["message"]:
            raise HTTPException(422, "message required")
        tid = body.get("thread_id") or uuid.uuid4().hex
        t = threads.setdefault(tid, {"title": body["message"][:40], "messages": [], "files": {}, "pending": [],
                                     "at": time.time()})
        t["messages"].append({"role": "user", "parts": [{"type": "text", "text": body["message"]}]})
        return sse(script(tid, uuid.uuid4().hex, body["message"], body.get("attachments") or []))

    @app.post("/v1/threads/{tid}/resume")
    async def resume(tid: str, request: Request):
        body = await request.json()
        t = threads.setdefault(tid, {"title": "", "messages": [], "files": {}, "pending": [], "at": time.time()})
        approve = any(d.get("type") == "approve" for d in body.get("decisions") or [])
        run = uuid.uuid4().hex

        async def gen():
            yield ev("run.start", run, tid, provider="mock", model="mock-model", at=time.time())
            t["pending"] = []
            if approve:
                t["files"]["/report.md"] = "# report"
            yield ev("tool.result", run, tid, call_id="call_w", name="write_file",
                     content_head="Updated file /report.md" if approve else "User rejected the tool call",
                     status="success" if approve else "error")
            text = "파일을 만들었습니다." if approve else "파일을 만들지 않았습니다."
            yield ev("message.delta", run, tid, delta=text)
            t["messages"].append({"role": "assistant", "parts": [{"type": "text", "text": text}]})
            yield ev("run.end", run, tid, status="completed", finish_reason="stop", elapsed_ms=1, approvals=0)
        return sse(gen())

    @app.post("/v1/threads/{tid}/cancel")
    async def cancel(tid: str):
        e = cancels.get(tid)
        if e is None:
            return {"thread_id": tid, "cancelled": False, "reason": "no run"}
        e.set()
        return {"thread_id": tid, "run_id": "mock", "cancelled": True}

    @app.get("/v1/settings")
    async def settings():
        return {"env": {}, "providers": [], "mock": True}

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    uvicorn.run(app, host="127.0.0.1", port=ap.parse_args().port)
