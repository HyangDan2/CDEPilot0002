"""MCP sessions per conversation and MCP servers inside a page (scripted mock LLM, a scripted page)."""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import time

import pytest
import websockets
from conftest import ROOT, sse_events, start_real

PROFILE = f"""schema: micro-agent-profile/v1
id: page-test
name: Page test
system_prompt_file: system.md
modules: {{attachments: false, artifacts: false, sessions: false, mcp: true}}
tools:
  allow: ["office_*", "counter_*"]
  approval_required: [write_file, counter_crash]
mcp:
  servers:
    office: {{transport: page}}
    counter:
      transport: stdio
      command: {json.dumps(sys.executable)}
      args: [{json.dumps(str(ROOT / "tests/fixtures/counter_mcp.py"))}]
security: {{shell: false, filesystem: none, allow_settings_edit: true}}
"""


class FakePage:
    """What an open page does: connect, then answer MCP requests as the server."""

    def __init__(self, backend, page_id=None, origin=None, ticket=None):
        with backend.client() as c:
            self.reg = c.post("/v1/page", json={"page_id": page_id} if page_id else {}).json()
        self.ticket = ticket or self.reg["ticket"]
        self.url = backend.url.replace("http", "ws") + "/v1/page/ws"
        self.origin = origin or backend.url
        self.cells = {"A1": "120"}
        self.extra: list[dict] = []
        self.sent: list[dict] = []
        self.big = ""
        self.drop_on_write = False
        self.closed = None
        self._up = threading.Event()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=lambda: self._loop.run_until_complete(self._run()), daemon=True)

    @property
    def id(self):
        return self.reg["page_id"]

    def tools(self):
        obj = {"type": "object", "properties": {"cell": {"type": "string"}, "value": {"type": "string"}}}
        return [{"name": "cell_get", "description": "read", "inputSchema": obj, "annotations": {"readOnlyHint": True}},
                {"name": "office_cell_set", "description": "write", "inputSchema": obj,
                 "annotations": {"readOnlyHint": False}},
                {"name": "unmarked", "description": "no hint", "inputSchema": obj}, *self.extra]

    async def _run(self):
        try:
            async with websockets.connect(self.url, subprotocols=["mcp", f"ticket.{self.ticket}"],
                                          origin=self.origin, max_size=None) as ws:
                self.ws = ws
                assert ws.subprotocol == "mcp"
                async for raw in ws:
                    await self._answer(ws, json.loads(raw))
        except Exception as exc:  # noqa: BLE001 - the test reads it
            self.closed = exc
        self._up.set()

    async def _answer(self, ws, m):
        self.sent.append(m)
        method, args = m["method"], (m.get("params") or {}).get("arguments") or {}
        if "id" not in m:
            self._up.set()
            return
        if method == "initialize":
            result = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {"listChanged": True}},
                      "serverInfo": {"name": "fake-page", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": self.tools()}
        elif method == "tools/call":
            name = m["params"]["name"]
            if name == "office_cell_set":
                self.cells[args["cell"]] = args["value"]
                if self.drop_on_write:
                    return await ws.close()
            if name == "office_apply":
                for change in args["changes"]:
                    self.cells[change["cell"]] = change["value"]
            result = {"content": [{"type": "text", "text": f"{args.get('cell')}={self.cells.get(args.get('cell'))}{self.big}"}]}
        else:
            result = {}
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": result}))

    def start(self):
        self._thread.start()
        assert self._up.wait(15)
        time.sleep(0.2)
        return self

    def send(self, text):
        asyncio.run_coroutine_threadsafe(self.ws.send(text), self._loop)

    def stop(self):
        if self._thread.is_alive():   # do not wait for the result: the loop ends with the connection
            asyncio.run_coroutine_threadsafe(self.ws.close(), self._loop)
        self._thread.join(10)

    def calls(self, name):
        return [m for m in self.sent if m["method"] == "tools/call" and m["params"]["name"] == name]


@pytest.fixture(scope="module")
def be(tmp_path_factory, mock_llm):
    tmp = tmp_path_factory.mktemp("page")
    prof = tmp / "page-test"
    prof.mkdir()
    (prof / "profile.yaml").write_text(PROFILE)
    (prof / "system.md").write_text("Help with the page.")
    b = start_real(tmp / "be", mock_llm, str(prof))
    yield b
    b.proc.terminate()
    b.proc.wait(20)


@pytest.fixture
def page(be):
    p = FakePage(be).start()
    assert p.closed is None, p.closed
    yield p
    p.stop()


_n = iter(range(1000))


def new_thread(c, page=None):
    tid = f"t{next(_n)}-{time.time_ns()}"
    if page:
        r = c.post("/v1/page/bind", json={"page_id": page.id, "thread_id": tid})
        assert r.status_code == 200, r.text
    return tid


def run(c, tid, message):
    return sse_events(c, "/v1/runs", {"message": message, "thread_id": tid})


def call(c, tid, tool, **args):
    return run(c, tid, f"CALL {tool} {json.dumps(args)}")


def text(ev):
    return "".join(e.get("delta", "") for e in ev if e["type"] == "message.delta")


def offered(mock_llm):
    return json.loads(mock_llm["log"].read_text().splitlines()[-1])["tools"]


def test_stdio_state_survives_between_calls_and_turns(be):
    with be.client() as c:
        a, b = new_thread(c), new_thread(c)
        ev = run(c, a, 'STEPS [["counter_add", {"n": 2}], ["counter_add", {"n": 3}]]')
        assert "total=2" in text(ev) and "total=5" in text(ev)
        assert "total=6" in text(call(c, a, "counter_add", n=1))
        assert "total=1" in text(call(c, b, "counter_add", n=1))      # another conversation, another session


def test_per_tool_approval_can_be_resumed_and_a_dead_server_is_reported(be):
    with be.client() as c:
        t = new_thread(c)
        assert call(c, t, "counter_crash")[-1]["status"] == "interrupted"
        r = c.post(f"/v1/threads/{t}/resume", json={"decisions": [{"type": "approve"}]})
        assert r.status_code == 200, r.text                            # was 409: "Approval 정책 변경"
        assert "CONNECTION_LOST" in r.text
        assert "total=4" in text(call(c, t, "counter_add", n=4))       # next turn: a fresh session


def test_page_tools_read_without_and_write_with_approval(be, page, mock_llm):
    with be.client() as c:
        t = new_thread(c, page)
        assert "A1=120" in text(call(c, t, "office_cell_get", cell="A1"))
        assert {"office_cell_get", "office_cell_set", "office_unmarked"} <= set(offered(mock_llm))
        ev = call(c, t, "office_cell_set", cell="B1", value="7")
        assert ev[-1]["status"] == "interrupted" and not page.calls("office_cell_set")
        ev = sse_events(c, f"/v1/threads/{t}/resume", {"decisions": [{"type": "approve"}]})
        assert ev[-1]["status"] == "completed" and page.cells["B1"] == "7"
        assert len(page.calls("office_cell_set")) == 1
        assert call(c, t, "office_unmarked", cell="A1")[-1]["status"] == "interrupted"
        ev = sse_events(c, f"/v1/threads/{t}/resume", {"decisions": [{"type": "reject"}]})
        assert not page.calls("unmarked")


def test_the_model_is_not_told_about_tools_it_does_not_have(be, page, mock_llm, real_backend):
    system = lambda: json.dumps(json.loads(mock_llm["log"].read_text(encoding="utf-8").splitlines()[-1])["system"])
    with be.client() as c:
        run(c, new_thread(c, page), "hi")
        assert not [w for w in ("write_todos", "Skills System", "agent_memory", "edit_file") if w in system()]
    with real_backend.client() as c:                                   # the general profile offers them
        run(c, new_thread(c), "hi")
        assert "write_todos" in system() and "Skills System" in system()


APPLY = {"name": "office_apply", "description": "apply", "annotations": {"readOnlyHint": False},
         "inputSchema": {"type": "object", "required": ["changes"], "properties": {"changes": {
             "type": "array", "items": {"type": "object", "required": ["cell", "value"]}}}}}


@pytest.fixture
def list_page(be):
    p = FakePage(be)
    p.extra = [APPLY]
    yield p.start()
    p.stop()


def test_a_list_sent_as_text_is_opened_before_the_approval(be, list_page):
    broken = '[{"cell": "B1", "value": "]}"}, {"cell": "B2", "value": "2"}'  # the last bracket is missing
    with be.client() as c:
        t = new_thread(c, list_page)
        ev = call(c, t, "office_apply", changes=broken)
        card = next(e for e in ev if e["type"] == "tool.approval.required")
        assert [x["cell"] for x in card["tools"][0]["args"]["changes"]] == ["B1", "B2"]
        assert not list_page.calls("office_apply")
        sse_events(c, f"/v1/threads/{t}/resume", {"decisions": [{"type": "approve"}]})
        assert (list_page.cells["B1"], list_page.cells["B2"]) == ("]}", "2")


@pytest.mark.parametrize("changes", ['[{"cell": "B1", "value": "1"]', '[{"cell": "B1", "value": "1', "B1=1",
                                     [{"cell": "B1"}]])
def test_a_malformed_change_is_refused_without_an_approval(be, list_page, changes):
    with be.client() as c:
        ev = call(c, new_thread(c, list_page), "office_apply", changes=changes)
        assert ev[-1]["status"] == "completed" and not any(e["type"] == "tool.approval.required" for e in ev)
        assert "INVALID_ARGUMENTS" in text(ev) and not list_page.calls("office_apply")


def test_model_gets_the_whole_result(be, page):
    page.big = "x" * 380
    with be.client() as c:
        said = text(call(c, new_thread(c, page), "office_cell_get", cell="A1"))
    assert said.count("x") >= 370      # the mock itself echoes at most 400 characters


def test_conversations_see_only_their_page(be, page, mock_llm):
    other = FakePage(be).start()
    try:
        other.cells["A1"] = "other"
        with be.client() as c:
            mine, theirs, none = new_thread(c, page), new_thread(c, other), new_thread(c)
            assert "A1=120" in text(call(c, mine, "office_cell_get", cell="A1"))
            assert "A1=other" in text(call(c, theirs, "office_cell_get", cell="A1"))
            run(c, none, "hello")
            assert not [t for t in offered(mock_llm) if t.startswith("office_")]
            r = c.post("/v1/page/bind", json={"page_id": other.id, "thread_id": mine})
            assert r.status_code == 409
            assert c.post("/v1/page/bind", json={"page_id": "guess", "thread_id": "x"}).status_code == 404
    finally:
        other.stop()


def test_lost_connection_is_not_retried_and_the_page_can_return(be, page, mock_llm):
    with be.client() as c:
        t = new_thread(c, page)
        page.drop_on_write = True
        call(c, t, "office_cell_set", cell="A1", value="9")
        ev = sse_events(c, f"/v1/threads/{t}/resume", {"decisions": [{"type": "approve"}]})
        assert ev[-1]["status"] == "completed" and "CONNECTION_LOST" in text(ev)
        assert len(page.calls("office_cell_set")) == 1
        run(c, t, "hello")
        assert not [x for x in offered(mock_llm) if x.startswith("office_")]
        again = FakePage(be, page_id=page.id).start()
        try:
            assert again.id == page.id
            assert "A1=120" in text(call(c, t, "office_cell_get", cell="A1"))
        finally:
            again.stop()


def test_pending_approval_is_refused_when_the_tool_changed(be, page):
    with be.client() as c:
        t = new_thread(c, page)
        page.extra = [{"name": "late", "description": "v1", "inputSchema": {"type": "object", "properties": {}}}]
        page.send(json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}))
        time.sleep(0.5)
        assert call(c, t, "office_late")[-1]["status"] == "interrupted"
        page.extra[0]["inputSchema"]["properties"]["target"] = {"type": "string"}
        r = c.post(f"/v1/threads/{t}/resume", json={"decisions": [{"type": "approve"}]})
        assert r.status_code == 409 and not page.calls("late")


@pytest.mark.parametrize("kw", [{"origin": "https://evil.example"}, {"ticket": "wrong"}])
def test_bad_origin_or_ticket_is_refused(be, kw):
    p = FakePage(be, **kw).start()
    assert isinstance(p.closed, websockets.exceptions.InvalidStatus), p.closed


def test_a_ticket_works_once(be, page):
    p = FakePage(be, ticket=page.ticket).start()
    assert isinstance(p.closed, websockets.exceptions.InvalidStatus)


@pytest.mark.parametrize("frame", ["x" * (1024 * 1024 + 1), "not json"])
def test_bad_frames_end_only_that_connection(be, page, frame):
    p = FakePage(be).start()
    p.send(frame)
    p._thread.join(10)
    assert not p._thread.is_alive()
    with be.client() as c:
        assert "A1=120" in text(call(c, new_thread(c, page), "office_cell_get", cell="A1"))


def test_profile_without_a_page_server_refuses_pages(real_backend):
    with real_backend.client() as c:
        assert c.post("/v1/page", json={}).status_code == 403
