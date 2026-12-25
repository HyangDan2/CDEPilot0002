"""Host 런타임 조립 — create_deep_agent() 단일 실행 권위 (R04).

- LangGraph graph를 직접 만들지 않는다.
- backend는 CompositeBackend: 기본은 StateBackend(graph state), `/memories/`만 StoreBackend(SQLite store).
  `execute`는 non-sandbox backend에서 오류 응답 → 호스트 셸 미노출 (graph.py:437, SECURITY_REVIEW).
- checkpointer는 SQLite: 멀티턴/재개/아티팩트 상태의 단일 저장소.
- memory는 Deep Agents `memory=` + store가 **단일 소유**. 임베딩(recall)은 그 store의 파생 인덱스일 뿐
  원문을 두 곳에 쓰지 않는다.
- compaction은 Deep Agents SummarizationMiddleware 1개만 (env로 임계 조정, 재구현 없음).
- 계획은 LangChain TodoListMiddleware의 Native `write_todos` 하나만 쓴다 — 별도 Planner/DB/Runtime 없음(D01).
- MCP 서버는 기존 설정(registry)에서 읽고, Scope Override(workspace/session)는 상태만 저장한다(D02).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend, StoreBackend
from deepagents.middleware.summarization import SummarizationMiddleware
from langchain.agents.middleware import TodoListMiddleware
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp

from .config import (MEMORY_NAMESPACE, MEMORY_ROUTE, ProviderProfile, Settings, SKILLS_NAMESPACE, SKILLS_ROUTE,
                     WORKSPACE_MEMORY_ROUTE, WORKSPACE_ROUTE, memory_namespaces, workspace_memory_namespace,
                     workspace_memory_sources)
from .mcp import gate_names, load_mcp_tools_status, merge_tools, probe_servers, tools_of_server  # [MA-P06]
from .mcp_scope import McpOverrideStore, approval_servers, policy_of, resolve, schema_hash, scoped_view
from .micro_policy import allowlisted  # [MA-P04]
from .model import build_chat_model
from .recall import RecallIndex
from .sessions import SessionStore
from .tool_args import ToolArgumentsMiddleware
from .tools import TOOLS, make_recall_tool
from .workspaces import WorkspaceStore

log = logging.getLogger("chai.host.agent")

BASE_PROMPT = """너는 ChunHyang(CHAI) 에이전트다.
- 사용자 요청에 한국어로 답하고, 근거 없는 사실을 추측하지 않는다.
- 도구는 승인된 범위 안에서만 쓴다: calc/word_count는 즉시 사용, write_file/edit_file/delete는 사용자 승인이 필요하다.
- 사용자의 고정 선호/사실은 /memories/preferences.md에 write_file로 저장하고, 다음 턴에 그 파일을 참고한다.
- 과거 기억을 확인할 때는 recall 도구로 /memories 내용을 검색한다(원문은 store 하나뿐이다).
- 여러 단계의 조사는 Native task 도구로 general-purpose subagent에 위임하고, 별도 supervisor를 만들지 않는다.
- 복잡한 작업은 write_todos로 계획을 세우고 진행 상태를 갱신한다.
- 재사용할 절차나 작업 방식은 /skills/<이름>/SKILL.md에 YAML frontmatter(name, description)와 절차 본문으로 저장한다.
  이미 loaded된 스킬이 있으면 그 절차를 그대로 따른다.
- 답은 짧고 구체적으로: 먼저 결론, 필요하면 근거를 덧붙인다."""

WORKSPACE_PROMPT = """
- 사용자의 워크스페이스는 실제 폴더이며 /workspace/ 아래에 그대로 보인다. UI 탐색기와 같은 파일이다.
- 사용자가 파일을 만들거나 고치라고 하면 /workspace/<경로>에 write_file/edit_file로 저장한다. 별도 복사본을 만들지 않는다.
- 워크스페이스 고유의 규칙·용어·자료 요약 같은 업무 지식은 /workspace-memory/MEMORY.md에 모은다.
  이 세션의 워크스페이스에만 속하며 다른 워크스페이스에는 보이지 않는다.
- 사용자 공통 선호·장기 기억은 /memories/에 둔다(워크스페이스와 무관하게 공유).
- 작업 결과는 가능한 한 워크스페이스 파일로 남기고, 답변에서 저장한 경로를 밝힌다.
- /workspace/ 밖(절대경로, .., 심볼릭 링크)은 접근할 수 없다. 경계를 우회하려 하지 않는다."""


class SubagentFailureMiddleware(AgentMiddleware):
    """Native task 실패를 Tool 오류로 돌려 부모 턴이 계속되게 한다.

    Deep Agents 0.7.46의 task 도구는 ModelRefusalError/구조화 오류만 Tool 결과로 바꾸고
    provider/모델 예외는 그대로 올려 부모 run 전체를 run.error로 끝낸다. 공식 확장 지점인
    wrap_tool_call에서 task 호출의 예외만 status="error" ToolMessage로 변환해, 부모가 나머지
    Subagent 결과를 통합하고 실패를 사용자에게 설명할 수 있게 한다. 승인/취소 같은
    LangGraph 제어 흐름(GraphBubbleUp)은 변환하지 않고 그대로 올린다.
    """

    name = "ChaiSubagentFailure"

    @staticmethod
    def _failed(request, exc: Exception) -> ToolMessage:
        return ToolMessage(
            content=f"Subagent failed: {type(exc).__name__}: {exc}"[:4000],
            name="task",
            tool_call_id=str(request.tool_call.get("id") or ""),
            status="error",
        )

    def wrap_tool_call(self, request, handler):
        if request.tool_call.get("name") != "task":
            return handler(request)
        try:
            return handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:  # noqa: BLE001 - task 실패를 Tool 오류로 표면화한다
            return self._failed(request, exc)

    async def awrap_tool_call(self, request, handler):
        if request.tool_call.get("name") != "task":
            return await handler(request)
        try:
            return await handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:  # noqa: BLE001 - task 실패를 Tool 오류로 표면화한다
            return self._failed(request, exc)


class HostRuntime:
    """provider·워크스페이스별 compiled agent를 캐시하는 단일 실행 권위 컨테이너."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.db_path: Path = settings.data_dir / "checkpoints.sqlite3"
        self.store_path: Path = settings.data_dir / "store.sqlite3"
        self._conn = None
        self._store_conn = None
        self._saver = None
        self._store = None
        self._agents: dict[tuple, object] = {}
        # 같은 Cache Key 조립은 single-flight 로 합치고, 설정 변경 세대(generation)가 바뀐
        # 조립 결과는 캐시에 다시 등록하지 않는다(옛 Graph 재등록 경쟁 방지).
        self._inflight: dict[tuple, asyncio.Future] = {}
        self._assembly_generation = 0
        self.mcp_tool_names: list[str] = []
        self.mcp_status: dict[str, dict] = {}
        self.mcp_conflicts: list[dict] = []
        self.mcp_effective: dict[str, dict] = {}
        self.mcp_tool_servers: dict[str, str] = {}
        # [CDEPilot0002 patch MA-P06] management catalogue from a chat-independent probe (no LLM, no key).
        # It never feeds the agent: the agent catalogue is still only what _assemble binds (mcp_status/tool_names).
        self.mcp_probe: dict[str, dict] = {}
        self.mcp_probe_meta: dict = {"state": "not_probed", "checked_at": None, "registry_sig": None}
        self._probe_lock = asyncio.Lock()
        self.tool_names: list[str] = [t.name for t in TOOLS] + ["recall"]
        self.native_tool_names: list[str] = [t.name for t in TOOLS] + ["recall"]
        self.sessions = SessionStore(settings.data_dir / "sessions.sqlite3")
        self.workspaces = WorkspaceStore(settings.data_dir / "workspaces.sqlite3")
        self.mcp_overrides = McpOverrideStore(settings.data_dir / "sessions.sqlite3",
                                           legacy_path=settings.data_dir / "mcp.sqlite3")
        self.recall = RecallIndex(settings.data_dir / "recall.sqlite3", MEMORY_NAMESPACE)

    async def startup(self) -> None:
        import aiosqlite
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
        from langgraph.store.sqlite.aio import AsyncSqliteStore

        self._conn = await aiosqlite.connect(self.db_path)
        self._saver = AsyncSqliteSaver(self._conn)
        await self._saver.setup()

        # AsyncSqliteStore는 autocommit(isolation_level=None) 커넥션을 요구한다
        # (from_conn_string이 내부적으로 그렇게 연다) — 그렇지 않으면 "transaction within a transaction".
        self._store_conn = await aiosqlite.connect(self.store_path, isolation_level=None)
        self._store = AsyncSqliteStore(self._store_conn)
        await self._store.setup()

        await self.sessions.startup()
        await self.workspaces.startup()
        await self.mcp_overrides.startup()
        log.info("checkpointer=%s store=%s sessions=%s workspaces=%s mcp_overrides=%s", self.db_path, self.store_path,
                 self.sessions.path, self.workspaces.path, self.mcp_overrides.path)

    async def shutdown(self) -> None:
        self._agents.clear()
        await self.mcp_overrides.shutdown()
        await self.sessions.shutdown()
        await self.workspaces.shutdown()
        self.recall.close()
        if self._store_conn is not None:
            await self._store_conn.close()
            self._store_conn = None
        self._store = None
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
        self._saver = None

    def mcp_registry_sig(self) -> str:
        import hashlib
        import json

        raw = json.dumps(self.settings.mcp_servers or {}, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    async def probe_mcp(self, workspace_id: str | None = None, thread_id: str | None = None) -> dict:
        """[MA-P06] initialize + tools/list for every effective server, through the official adapter.

        Single-flight: a probe already running is awaited instead of starting a second set of MCP processes.
        Each server's process exits when its probe session closes (no long-lived child is kept).
        """
        import datetime

        async with self._probe_lock:
            plan = await self.mcp_plan(workspace_id, thread_id)
            self.mcp_probe_meta = {**self.mcp_probe_meta, "state": "probing"}
            results = await probe_servers(plan["effective"], tool_name_prefix=self.settings.mcp_tool_prefix)
            allow = self.settings.tool_allowlist
            for info in results.values():
                info["agent_allowed"] = {t: (allow is None or allowlisted(t, allow)) for t in info["tools"]}
            states = [bool(i["connected"]) for i in results.values()]
            state = ("empty" if not states else "ok" if all(states) else "failed" if not any(states) else "partial")
            self.mcp_probe = results
            self.mcp_probe_meta = {"state": state, "registry_sig": self.mcp_registry_sig(),
                                   "checked_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
                                   "scope": {"workspace_id": workspace_id, "thread_id": thread_id}}
            log.info("mcp probe: state=%s servers=%s", state,
                     {n: (i["connected"], len(i["tools"])) for n, i in results.items()})
            return {"meta": self.mcp_probe_meta, "servers": results}

    def invalidate_agents(self) -> None:
        """제품 설정(P4-03)을 저장한 뒤 캐시된 그래프만 버린다.

        checkpointer·store 커넥션은 그대로 두므로 세션 데이터는 영향 없이, 다음 run이 새
        provider/모델/임계값/MCP 도구 목록으로 조립된다(재기동 없는 설정 반영).
        진행 중이던 조립은 세대가 달라져 완료 후 캐시에 등록되지 않는다.
        """
        self._assembly_generation += 1
        self._agents.clear()
        self._inflight.clear()

    @property
    def checkpointer(self):
        if self._saver is None:
            raise RuntimeError("checkpointer 미초기화 — startup() 전에 호출했다")
        return self._saver

    @property
    def store(self):
        if self._store is None:
            raise RuntimeError("store 미초기화 — startup() 전에 호출했다")
        return self._store

    def backend(self, workspace_root: Path | str | None = None,
                workspace_id: str | None = None) -> CompositeBackend:
        routes = {
            # /memories/ = User/Profile Memory. 워크스페이스와 무관하게 공유되는 공통 선호·장기 기억.
            MEMORY_ROUTE: StoreBackend(namespace=lambda _runtime: MEMORY_NAMESPACE, store=self.store),
            # 재사용 절차(SKILL.md)도 store에 산다 — 메모리와 같은 단일 소유 원칙, 이중 저장 없음.
            SKILLS_ROUTE: StoreBackend(namespace=lambda _runtime: SKILLS_NAMESPACE, store=self.store),
        }
        if workspace_id:
            # /workspace-memory/ = Workspace Memory. 워크스페이스 id별 네임스페이스로 분리되어
            # 다른 워크스페이스의 지식은 라우트 자체가 존재하지 않는다(A/B 격리).
            routes[WORKSPACE_MEMORY_ROUTE] = StoreBackend(
                namespace=lambda _runtime, wid=workspace_id: workspace_memory_namespace(wid), store=self.store)
        if workspace_root:
            # 공식 FilesystemBackend를 그대로 쓴다. virtual_mode=True가 `..`·`~`·루트 밖 경로와
            # 심볼릭 링크 탈출을 막는다(백엔드 자체 가드레일, 별도 샌드박스 아님).
            routes[WORKSPACE_ROUTE] = FilesystemBackend(root_dir=str(workspace_root), virtual_mode=True)
        return CompositeBackend(default=StateBackend(), routes=routes)

    async def mcp_plan(self, workspace_id: str | None = None, thread_id: str | None = None) -> dict:
        """Registry + Scope Override -> 실행에 쓸 서버 집합. 정의는 settings 하나에만 있다."""
        registry = self.settings.mcp_servers or {}
        workspace, session = await self.mcp_overrides.pairs(workspace_id, thread_id)
        effective = resolve(registry, workspace, session)
        return {"registry": registry, "workspace": workspace, "session": session,
                "effective": effective, "view": scoped_view(registry, workspace, session)}

    # [CDEPilot0002 patch MA-P09] Extension points: the product keeps one MCP session per conversation.
    def mcp_epoch(self, thread_id: str | None):
        """Part of the agent cache key: changes when the conversation's MCP connections change."""
        return None

    async def load_mcp(self, servers: dict, thread_id: str | None = None) -> tuple[list, dict[str, dict]]:
        return await load_mcp_tools_status(servers, tool_name_prefix=self.settings.mcp_tool_prefix)

    def gated_mcp_tools(self, effective: dict, mcp_tools: list, status: dict[str, dict]) -> set[str]:
        """MCP tools that need an approval: named in the profile, on a gated server, or marked by the loader."""
        names = [t.name for t in mcp_tools]
        gated = set(gate_names(mcp_tools, self.settings.mcp_interrupt)) | (set(self.settings.interrupt_tools) & set(names))
        for server in approval_servers(effective):
            # 서버 정책의 승인 요구는 Scope Override로 끌 수 없다(override 언어에 필드 없음).
            gated.update(tools_of_server(mcp_tools, server, prefixed=self.settings.mcp_tool_prefix))
        for info in status.values():
            gated.update(info.get("gated") or [])
        return gated

    def mcp_catalog(self, effective: dict, mcp_tools: list, status: dict[str, dict]) -> dict[str, dict]:
        gated = self.gated_mcp_tools(effective, mcp_tools, status)
        return {tool: {"server": server, "schema_hash": schema_hash(info.get("schemas", {}).get(tool)),
                       "approval": tool in gated}
                for server, info in status.items() for tool in info.get("tools", [])}

    async def _assemble(self, profile: ProviderProfile, workspace_root, cache_key: tuple,
                        generation: int) -> object:
        max_tokens = self.settings.max_tokens
        reasoning = cache_key[6] if len(cache_key) > 6 else "default"
        model = build_chat_model(profile, max_tokens=max_tokens, timeout=self.settings.request_timeout,
                                 temperature=self.settings.temperature, reasoning=reasoning)
        workspace_id = cache_key[3]
        thread_id = cache_key[4]
        backend = self.backend(workspace_root, workspace_id)

        plan = await self.mcp_plan(workspace_id, thread_id)
        mcp_tools, status = await self.load_mcp(plan["effective"], thread_id or None)
        scopes = memory_namespaces(workspace_id)
        recall_tool = make_recall_tool(index=self.recall, store=self.store,
                                       get_client=lambda: self.settings.embedding_client,
                                       min_score=self.settings.recall_min_score, namespaces=scopes)
        tools, conflicts = merge_tools([*TOOLS, recall_tool], mcp_tools)
        available = {t.name for t in tools}
        interrupt_on = dict(self.settings.interrupt_tools)
        gated = self.gated_mcp_tools(plan["effective"], mcp_tools, status)
        allowed = list(next(iter(self.settings.interrupt_tools.values()),
                            {"allowed_decisions": ["approve", "reject"]})["allowed_decisions"])
        arguments = ToolArgumentsMiddleware(mcp_tools)  # [MA-P11]
        for name in sorted(gated & available):
            interrupt_on[name] = {"allowed_decisions": allowed, "when": arguments.needs_approval}

        def offered(name: str) -> bool:
            return allowlisted(name, self.settings.tool_allowlist)

        # [MA-P12] 쓸 수 없는 도구를 쓰라고 안내하지 않는다.
        middleware = [*([TodoListMiddleware()] if offered("write_todos") else []), SubagentFailureMiddleware(), arguments]
        if self.settings.tool_allowlist is not None:
            # [CDEPilot0002 patch MA-P04] Profile Tool Allowlist는 런타임에서 강제한다(모델 노출 + 실행 모두).
            from .micro_policy import ToolAllowlistMiddleware
            tools = [t for t in tools if allowlisted(t.name, self.settings.tool_allowlist)]
            middleware.insert(0, ToolAllowlistMiddleware(self.settings.tool_allowlist))
            # 허용되지 않은 도구는 승인 카드 없이 즉시 거부되도록 승인 게이트에서도 뺀다.
            interrupt_on = {k: v for k, v in interrupt_on.items() if allowlisted(k, self.settings.tool_allowlist)}
        trigger = self.settings.summary_trigger_tokens
        if trigger:
            # 이름이 같은 core middleware를 그 자리에서 교체한다(중복 compaction 없음).
            middleware.append(SummarizationMiddleware(
                model, backend=backend,
                trigger=("tokens", trigger), keep=("messages", self.settings.summary_keep_messages)))

        system_prompt = (self.settings.system_prompt or BASE_PROMPT) + (WORKSPACE_PROMPT if workspace_root else "")  # [MA-P05]
        memory_sources = list(self.settings.memory_sources)
        if workspace_id:
            memory_sources += workspace_memory_sources()
        graph = create_deep_agent(
            model=model,
            tools=tools,
            system_prompt=system_prompt,
            middleware=middleware,
            backend=backend,
            store=self.store,
            memory=memory_sources if offered("read_file") else None,  # [MA-P12]
            skills=self.settings.skill_sources if offered("read_file") else None,
            interrupt_on=interrupt_on,
            checkpointer=self.checkpointer,
            name="chai",
        )
        catalog = self.mcp_catalog(plan["effective"], mcp_tools, status)
        if generation != self._assembly_generation:
            # 조립 도중 설정이 바뀌었다. 이 요청은 조립된 그래프로 끝내되, 옛 도구 목록을
            # 새 Catalog/캐시에 덮어쓰지 않는다(다음 조립이 새 설정으로 다시 만든다).
            log.info("agent assembly outdated: generation=%s current=%s thread=%s", generation,
                     self._assembly_generation, thread_id or "-")
            return graph
        if thread_id:
            await self.mcp_overrides.set_catalog(thread_id, catalog)
        self.mcp_status = status
        self.mcp_conflicts = conflicts
        self.mcp_effective = {name: cfg for name, cfg in plan["effective"].items()}
        self.mcp_tool_servers = {tool: info["server"] for tool, info in catalog.items()}
        self.mcp_tool_names = [t.name for t in mcp_tools]
        self.native_tool_names = [t.name for t in tools if t.name not in set(self.mcp_tool_names)]
        self.tool_names = [t.name for t in tools]
        log.info("agent assembled: provider=%s kind=%s model=%s ctx=%s workspace=%s scope=(%s,%s) "
                 "tools=%s mcp=%s blocked=%s gated=%s conflicts=%s summary=%s",
                 profile.name, profile.kind, profile.model, profile.max_input_tokens,
                 workspace_root or "-", workspace_id or "-", thread_id or "-",
                 [t.name for t in tools], self.mcp_tool_names,
                 sorted(n for n in (plan["registry"] or {}) if n not in plan["effective"]),
                 sorted(interrupt_on), conflicts, trigger or "model-default")
        return graph

    async def agent(self, profile: ProviderProfile, workspace_root: Path | str | None = None,
                    workspace_id: str | None = None, thread_id: str | None = None,
                    reasoning: str = "default"):
        max_tokens = self.settings.max_tokens
        workspace_key = str(Path(workspace_root).resolve()) if workspace_root else ""
        # 같은 유효 서버 집합이면 그래프를 공유한다. Scope Override는 상태만 바꾸므로 이 서명이면 충분하다.
        registry = self.settings.mcp_servers or {}
        workspace, session = await self.mcp_overrides.pairs(workspace_id, thread_id)
        effective = resolve(registry, workspace, session)
        scope_sig = tuple(sorted((name, bool(policy_of(cfg).get("approval"))) for name, cfg in effective.items()))
        # FIX-06: 추론 값이 다르면 실제 모델 파라미터가 다르므로 그래프를 재사용하지 않는다.
        cache_key = (profile.name, max_tokens, workspace_key, workspace_id or "", thread_id or "", scope_sig,
                     reasoning or "default", self.mcp_epoch(thread_id))
        cached = self._agents.get(cache_key)
        if cached is not None:
            return cached

        # 같은 Cache Key 조립은 하나로 합친다(single-flight). 실패는 대기자에게도 전파되고,
        # 성공한 그래프만 Catalog 저장이 끝난 뒤 캐시에 등록된다.
        inflight = self._inflight.get(cache_key)
        if inflight is not None:
            return await inflight

        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[cache_key] = future
        generation = self._assembly_generation
        try:
            graph = await self._assemble(profile, workspace_root, cache_key, generation)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                future.cancel()
            elif not future.done():
                future.set_exception(exc)
                future.exception()  # 대기자가 없어도 "exception was never retrieved" 경고를 남기지 않는다
            raise
        else:
            if not future.done():
                future.set_result(graph)
            if generation == self._assembly_generation:
                self._agents[cache_key] = graph
            return graph
        finally:
            if self._inflight.get(cache_key) is future:
                self._inflight.pop(cache_key, None)

    def describe(self) -> dict:
        return {
            "active_provider": self.settings.provider,
            "providers": [p.public() for p in self.settings.providers.values()],
            "embedding": self.settings.embedding,
            "max_tokens": self.settings.max_tokens,
            "request_timeout": self.settings.request_timeout,
            "checkpointer": str(self.db_path),
            "store": str(self.store_path),
            "sessions": str(self.sessions.path),
            "workspaces": str(self.workspaces.path),
            "backend": "CompositeBackend(StateBackend, /memories/ -> StoreBackend(User), "
                       "/workspace-memory/ -> StoreBackend(Workspace, session workspace only), "
                       "/skills/ -> StoreBackend, /workspace/ -> FilesystemBackend(virtual_mode))",
            "runtime": "create_deep_agent",
            "tools": ["calc", "word_count", "recall", "write_todos", "task"],
            "native": {"planning": "write_todos (LangChain TodoListMiddleware)",
                       "subagents": ["general-purpose (deepagents task)"],
                       "recall": "recall -> RecallIndex (LangGraph store 단일 원본, User+Workspace Scope)"},
            # graph는 provider·워크스페이스별로 첫 run에서 조립된다. 조립 전의 mcp.tools=[]를 "MCP 없음"으로
            # 읽으면 진단이 왜곡된다(Phase 3 항목 10 오독의 2차 원인). 조립 상태를 같이 노출한다.
            "assembled": sorted(f"{key[0]}@{key[1]}{(':ws=' + key[2]) if key[2] else ''}"
                                f"{(':s=' + key[4]) if key[4] else ''}"
                                for key in self._agents),
            "mcp": {"servers": sorted(self.settings.mcp_servers or {}),
                    "effective": sorted(self.mcp_effective),
                    "tools": self.mcp_tool_names,
                    "status": self.mcp_status,
                    "conflicts": self.mcp_conflicts,
                    "interrupt": self.settings.mcp_interrupt or None,
                    "assembled": bool(self._agents)},
            "approval_required_tools": sorted(self.settings.interrupt_tools),
            "memory_sources": self.settings.memory_sources,
            "memory": {"user_namespace": "/".join(MEMORY_NAMESPACE), "user_route": MEMORY_ROUTE,
                       "workspace_route": WORKSPACE_MEMORY_ROUTE,
                       "workspace_namespace": "/".join(workspace_memory_namespace("<workspace_id>")),
                       "workspace_sources": workspace_memory_sources()},
            "skills": {"sources": self.settings.skill_sources, "namespace": "/".join(SKILLS_NAMESPACE)},
            "summary_trigger_tokens": self.settings.summary_trigger_tokens,
            "summary_trigger_source": self.settings.summary_trigger_source,
            "summary_keep_messages": self.settings.summary_keep_messages,
            # Phase 3 §2/§3: 평가 조건( provider·생성 파라미터·임계값 출처)을 응답에서 관찰 가능하게 남긴다.
            "model_policy": self.settings.provider_policy,
            "generation": {"temperature": self.settings.temperature, "max_tokens": self.settings.max_tokens,
                           "request_timeout_s": self.settings.request_timeout, "stream_usage": True},
            "recall": self.recall.stats(),
        }
