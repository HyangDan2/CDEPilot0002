"""MCP 도구 주입 (선택 경로) — langchain-mcp-adapters의 공식 인터페이스만 쓴다.

- `CHAI_MCP_SERVERS`에 stdio 서버 정의를 JSON으로 넣으면 그 도구들을 agent에 추가한다.
  예: CHAI_MCP_SERVERS={"fs":{"command":"npx","args":["-y","@modelcontextprotocol/server-filesystem","/tmp/chai-mcp"]}}
- 선택 필드: `policy.default`(enabled|disabled), `policy.blocked`(true면 하위 Scope에서도 사용 금지),
  `policy.approval`(true면 이 서버 도구는 항상 승인 게이트). 정의·키는 여기 한 곳에만 둔다.
- 임포트는 지연(lazy): 패키지가 없거나 서버가 죽어도 호스트는 기본 도구로 정상 기동한다 (관측 가능한 실패만 로그).
- 런타임은 여전히 create_deep_agent 하나다 — MCP 도구는 `tools` 목록의 확장일 뿐 별도 에이전트를 만들지 않는다 (R04).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

log = logging.getLogger("chai.host.mcp")

CLIENT_KEYS = ("command", "args", "env", "cwd", "encoding", "encoding_error_handler", "session_kwargs",
               "httpx_client_factory", "url", "headers", "auth", "terminate_on_close", "transport")
LOAD_TIMEOUT_S = 25.0


def parse_servers(raw: str) -> dict[str, Any]:
    """env 문자열 -> MultiServerMCPClient 인자 dict. 형식 오류는 예외로 명확히 알린다."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:  # 키 값이 아니라 형식만 문제된다
        raise ValueError(f"CHAI_MCP_SERVERS JSON 형식 오류: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("CHAI_MCP_SERVERS는 {이름: {command,args,env}} 형태의 객체여야 한다")
    for name, cfg in data.items():
        if not isinstance(cfg, dict):
            raise ValueError(f"CHAI_MCP_SERVERS.{name}: 객체여야 한다")
        cfg.setdefault("transport", "stdio")
        if cfg["transport"] == "stdio":
            if not cfg.get("command"):
                raise ValueError(f"CHAI_MCP_SERVERS.{name}: stdio는 command 필수")
        elif cfg["transport"] in ("streamable_http", "sse"):
            if not str(cfg.get("url") or "").startswith(("http://", "https://")):
                raise ValueError(f"CHAI_MCP_SERVERS.{name}: 원격 transport는 http(s) url 필수")
        else:
            raise ValueError(f"CHAI_MCP_SERVERS.{name}: 지원하지 않는 transport {cfg['transport']}")
        policy = cfg.get("policy")
        if policy is not None and not isinstance(policy, dict):
            raise ValueError(f"CHAI_MCP_SERVERS.{name}.policy: 객체여야 한다")
    return data


def client_config(cfg: dict) -> dict:
    """정책 필드를 제거한 실제 MCP 클라이언트 설정(정의·키는 복제하지 않고 그대로 참조)."""
    return {k: v for k, v in cfg.items() if k in CLIENT_KEYS}


async def load_mcp_tools(servers: dict[str, Any], *, tool_name_prefix: bool = True) -> list:
    """기존 호출부 호환: 도구 목록만 돌려준다."""
    tools, _status = await load_mcp_tools_status(servers, tool_name_prefix=tool_name_prefix)
    return tools


async def _load_one(name: str, cfg: dict, tool_name_prefix: bool) -> tuple[list, dict]:
    try:
        from langchain_mcp_adapters.client import MultiServerMCPClient
    except ImportError:
        return [], {"connected": False, "error": "langchain-mcp-adapters 미설치", "tools": [], "schemas": {}}

    client = MultiServerMCPClient({name: client_config(cfg)}, tool_name_prefix=tool_name_prefix)
    try:
        tools = await asyncio.wait_for(client.get_tools(), timeout=LOAD_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - 외부 프로세스 장애를 기동 실패로 승격하지 않는다
        log.warning("MCP 서버 도구 로드 실패: %s: %s: %s", name, type(exc).__name__, str(exc)[:200])
        return [], {"connected": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    "tools": [], "schemas": {}}
    log.info("mcp tools loaded: server=%s tools=%s", name, [t.name for t in tools])
    schemas = {}
    for tool in tools:
        schema = getattr(tool, "args", None)
        if not isinstance(schema, dict):
            try:
                schema = tool.get_input_jsonschema()
            except Exception:  # noqa: BLE001 - Schema를 못 읽으면 지문 불명 -> fail-closed 대상
                schema = {"unavailable": tool.name}
        schemas[tool.name] = schema
    return list(tools), {"connected": True, "error": None, "tools": [t.name for t in tools],
                         "schemas": schemas}


async def load_mcp_tools_status(servers: dict[str, Any], *, tool_name_prefix: bool = True
                                ) -> tuple[list, dict[str, dict]]:
    """서버별로 연결해 도구를 모은다. 실패 서버는 status에 남기고 나머지는 계속 쓴다."""
    if not servers:
        return [], {}
    results = await asyncio.gather(*(_load_one(name, cfg, tool_name_prefix)
                                     for name, cfg in sorted(servers.items())))
    tools: list = []
    status: dict[str, dict] = {}
    for (name, _cfg), (loaded, info) in zip(sorted(servers.items()), results, strict=True):
        tools.extend(loaded)
        status[name] = info
    return tools, status


def merge_tools(base: list, mcp_tools: list) -> tuple[list, list[dict]]:
    """내장 도구 이름을 보존한다. 이름이 겹치는 MCP 도구는 실행하지 않고 충돌로 기록한다."""
    used = {t.name for t in base}
    merged = list(base)
    conflicts: list[dict] = []
    for tool in mcp_tools:
        if tool.name in used:
            conflicts.append({"name": tool.name, "action": "skipped", "kept": "builtin"})
            log.warning("MCP 도구 이름 충돌: %s (내장 도구 유지, MCP 도구 제외)", tool.name)
            continue
        used.add(tool.name)
        merged.append(tool)
    return merged, conflicts


def gate_names(tools: list, spec: str) -> list[str]:
    """CHAI_MCP_INTERRUPT: "*"면 MCP 도구 전부, 쉼표 목록이면 지정한 이름만 승인 게이트에 넣는다."""
    spec = (spec or "").strip()
    if not spec:
        return []
    if spec == "*":
        return [t.name for t in tools]
    wanted = {s.strip() for s in spec.split(",") if s.strip()}
    return [t.name for t in tools if t.name in wanted]


def tools_of_server(tools: list, server: str, *, prefixed: bool) -> list[str]:
    """승인 정책이 걸린 서버의 도구 이름. 접두어를 끈 경우 구분할 수 없으므로 MCP 전체로 보수적으로 잡는다."""
    if not prefixed:
        return [t.name for t in tools]
    prefix = f"{server}_"
    return [t.name for t in tools if t.name.startswith(prefix)]


# [CDEPilot0002 patch MA-P06] Chat-independent MCP probe (WO-MA-R10-UAT-HF01 FIX-03).
# Same official adapter (MultiServerMCPClient.session = the session get_tools uses), no new protocol client.
# Runs initialize + paginated tools/list without any LLM or provider key, and keeps what the agent loader drops:
# server info, protocol version, the tools.listChanged capability and each tool's input AND output schema.
# The result is the *management* catalogue; the agent catalogue stays what _assemble actually bound.
async def probe_one(name: str, cfg: dict, tool_name_prefix: bool = True) -> dict:
    import time

    started = time.monotonic()
    base = {"connected": False, "error": None, "server_info": None, "protocol_version": None,
            "list_changed": None, "tools": [], "schemas": {}, "output_schemas": {}, "descriptions": {}}
    try:
        from langchain_mcp_adapters.client import MultiServerMCPClient
    except ImportError:
        return {**base, "error": "langchain-mcp-adapters 미설치", "duration_ms": 0}

    missing = _missing_stdio_paths(cfg)
    if missing:  # say which file is missing instead of a bare "connection closed" from a dead child
        return {**base, "error": f"FileNotFoundError: {missing}", "duration_ms": 0}

    async def _run() -> dict:
        client = MultiServerMCPClient({name: client_config(cfg)}, tool_name_prefix=tool_name_prefix)
        async with client.session(name, auto_initialize=False) as session:
            init = await session.initialize()
            listed, cursor = [], None
            while True:
                page = await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
                listed.extend(page.tools)
                cursor = getattr(page, "nextCursor", None)
                if not cursor:
                    break
        caps = getattr(init, "capabilities", None)
        tools_cap = getattr(caps, "tools", None)
        out = {**base, "connected": True,
               "server_info": {"name": init.serverInfo.name, "version": init.serverInfo.version},
               "protocol_version": str(init.protocolVersion),
               "list_changed": bool(getattr(tools_cap, "listChanged", False)) if tools_cap else False}
        for tool in listed:
            lc_name = f"{name}_{tool.name}" if tool_name_prefix else tool.name
            out["tools"].append(lc_name)
            out["schemas"][lc_name] = tool.inputSchema
            out["output_schemas"][lc_name] = getattr(tool, "outputSchema", None)
            out["descriptions"][lc_name] = (tool.description or "")[:300]
        return out

    try:
        result = await asyncio.wait_for(_run(), timeout=LOAD_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - 외부 프로세스 장애는 상태로 보고한다(숨기지 않는다)
        detail = exc
        while isinstance(detail, BaseExceptionGroup) and detail.exceptions:  # anyio task groups nest the cause
            detail = detail.exceptions[0]
        log.warning("MCP probe failed: %s: %s: %s", name, type(detail).__name__, str(detail)[:200])
        result = {**base, "error": f"{type(detail).__name__}: {str(detail)[:300]}"}
    result["duration_ms"] = round((time.monotonic() - started) * 1000)
    return result


def _missing_stdio_paths(cfg: dict) -> str | None:
    import os
    import shutil

    if cfg.get("transport", "stdio") != "stdio":
        return None
    command = str(cfg.get("command") or "")
    if command and not (os.path.isfile(command) or shutil.which(command)):
        return f"command not found: {command}"
    for arg in cfg.get("args") or []:
        text = str(arg)
        if os.path.isabs(text) and text.lower().endswith((".js", ".mjs", ".cjs", ".py")) and not os.path.isfile(text):
            return f"entry not found: {text}"
    return None


async def probe_servers(servers: dict[str, Any], *, tool_name_prefix: bool = True) -> dict[str, dict]:
    if not servers:
        return {}
    names = sorted(servers)
    results = await asyncio.gather(*(probe_one(n, servers[n], tool_name_prefix) for n in names))
    return dict(zip(names, results, strict=True))
