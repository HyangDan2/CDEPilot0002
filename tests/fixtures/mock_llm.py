"""Scripted OpenAI-compatible mock LLM for tests ONLY (AC-04: never shipped, never a runtime).

Derived from CHAI benchmarks/harness/mock_llm_server.py (QBPilot0001@3b0f934), extended with
scripts driven by the last user message:

  CALL <tool> <json-args>   -> one tool call, then final "RESULT: <tool output>"
  LOOP <tool> <json-args>   -> calls the tool on every turn (exercises the step limit)
  STEPS [[tool, args], ...]  -> calls the tools one after another, then "RESULT: <outputs joined by |>"
  RECALL                    -> "RECALL: <every user message so far, joined by |>" (multi-turn context)
  SLOW <n>                  -> streams n chunks 0.2s apart (exercises cancel)
  FAIL                      -> HTTP 400 from the provider (exercises error path)
  anything else             -> streams "ECHO: <text>"

Every request is appended (path, model, tool names, last user text) to $MOCK_LLM_LOG if set.
Run: python tests/fixtures/mock_llm.py --port 8765
"""
from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def last_user(messages: list[dict]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return _text(m.get("content")).strip()
    return ""


def last_tool_result(messages: list[dict]) -> str | None:
    """Tool output that arrived after the last user message, if any."""
    for m in reversed(messages):
        if m.get("role") == "user":
            return None
        if m.get("role") == "tool":
            return _text(m.get("content"))
    return None


def tool_results(messages: list[dict]) -> list[str]:
    """All tool outputs after the last user message, oldest first."""
    out: list[str] = []
    for m in reversed(messages):
        if m.get("role") == "user":
            break
        if m.get("role") == "tool":
            out.append(_text(m.get("content")))
    return out[::-1]


def user_texts(messages: list[dict]) -> list[str]:
    return [_text(m.get("content")).split("\n", 1)[0].strip() for m in messages if m.get("role") == "user"]


def tool_params(payload: dict) -> dict:
    out = {}
    for t in payload.get("tools") or []:
        fn = t.get("function") or t
        out[fn.get("name") or ""] = sorted(((fn.get("parameters") or {}).get("properties") or {}))
    return out


def tool_names(payload: dict) -> list[str]:
    out = []
    for t in payload.get("tools") or []:
        fn = t.get("function") or {}
        out.append(fn.get("name") or t.get("name") or "")
    return out


def plan(payload: dict) -> dict:
    msgs = payload.get("messages") or []
    full = last_user(msgs)
    user = full.split("\n", 1)[0].strip()   # the engine appends attachment notes after a blank line
    result = last_tool_result(msgs)
    words = user.split(" ", 2)
    head = words[0].upper() if words else ""
    if head in ("CALL", "LOOP") and len(words) >= 2:
        args = words[2] if len(words) > 2 else "{}"
        if head == "CALL" and result is not None:
            return {"text": f"RESULT: {result[:400]}"}
        return {"tool": words[1], "args": args}
    if head == "STEPS":
        steps = json.loads(user[len("STEPS"):].strip() or "[]")
        done = tool_results(msgs)
        if len(done) < len(steps):
            tool, args = steps[len(done)]
            return {"tool": tool, "args": json.dumps(args) if not isinstance(args, str) else args}
        return {"text": "RESULT: " + " | ".join(r[:200] for r in done)}
    if head == "RECALL":
        return {"text": "RECALL: " + " | ".join(user_texts(msgs))}
    if head == "FAIL":
        return {"fail": True}
    if head == "SLOW":
        n = int(words[1]) if len(words) > 1 and words[1].isdigit() else 50
        return {"text": "".join(f"tick{i} " for i in range(n)), "delay": 0.2, "chunk": 6}
    if "[attachment" in user.lower() or "attachment" in user.lower():
        return {"text": f"ECHO: {user[-300:]}"}
    return {"text": f"ECHO: {full[:300]}"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj: dict, code: int = 200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/") in ("/v1/models", "/models"):
            return self._json({"object": "list", "data": [{"id": "mock-model", "object": "model"}]})
        return self._json({"status": "ok"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(n) or b"{}")
        path = self.path.split("?")[0].rstrip("/")
        log = os.environ.get("MOCK_LLM_LOG")
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"path": path, "model": payload.get("model"),
                                     "tools": tool_names(payload), "tool_params": tool_params(payload),
                                     "system": [m.get("content") for m in payload.get("messages") or [] if m.get("role") == "system"],
                                     "user": last_user(payload.get("messages") or [])}, ensure_ascii=False) + "\n")
        if path.endswith("/embeddings"):
            inputs = payload.get("input")
            inputs = [inputs] if isinstance(inputs, str) else (inputs or [""])
            data = [{"object": "embedding", "index": i,
                     "embedding": [((sum(map(ord, str(t))) + j * 7) % 23) / 23 for j in range(8)]}
                    for i, t in enumerate(inputs)]
            return self._json({"object": "list", "data": data, "model": "mock-embed",
                               "usage": {"prompt_tokens": 1, "total_tokens": 1}})
        if path.endswith("/chat/completions"):
            return self._chat(payload)
        return self._json({"error": {"message": f"unsupported {path}"}}, 404)

    def _chat(self, payload: dict):
        p = plan(payload)
        if p.get("fail"):
            return self._json({"error": {"message": "mock upstream failure", "type": "invalid_request_error"}}, 400)
        if (payload.get("response_format") or {}).get("type") in ("json_object", "json_schema"):
            p = {"text": json.dumps({"memory": []})}
        cid = "chatcmpl-" + uuid.uuid4().hex[:10]
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        call_id = "call_" + uuid.uuid4().hex[:8]
        if not payload.get("stream"):
            if "tool" in p:
                msg = {"role": "assistant", "content": None, "tool_calls": [
                    {"id": call_id, "type": "function", "function": {"name": p["tool"], "arguments": p["args"]}}]}
                fin = "tool_calls"
            else:
                msg, fin = {"role": "assistant", "content": p["text"]}, "stop"
            return self._json({"id": cid, "object": "chat.completion", "created": int(time.time()),
                               "model": payload.get("model"), "choices": [{"index": 0, "message": msg,
                                                                            "finish_reason": fin}], "usage": usage})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def emit(delta, finish=None, use=None):
            chunk = {"id": cid, "object": "chat.completion.chunk", "created": int(time.time()),
                     "model": payload.get("model"), "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if use:
                chunk["usage"] = use
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.flush()

        try:
            emit({"role": "assistant", "content": ""})
            if "tool" in p:
                emit({"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                      "function": {"name": p["tool"], "arguments": p["args"]}}]})
                emit({}, "tool_calls", usage)
            else:
                text, step = p["text"], p.get("chunk", 12)
                for i in range(0, len(text), step):
                    emit({"content": text[i:i + step]})
                    if p.get("delay"):
                        time.sleep(p["delay"])
                emit({}, "stop", usage)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
