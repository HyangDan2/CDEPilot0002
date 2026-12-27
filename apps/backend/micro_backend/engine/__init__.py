"""CHAI B0.2 Agent Host — FastAPI + SSE, Deep Agents 단일 실행 권위.

근거: docs/adr/0001-agent-host.md (Deep Agents 0.7.46), docs/ARCHITECTURE_PROPOSAL.md §4.3
      (SSE 7종 계약), NEXT_WORK_ORDER.md W3/W4.
규칙: LangGraph를 직접 조립하지 않는다 — create_deep_agent()만 사용한다 (R04).
      API 키는 환경변수/.env로만 주입하고 어떤 로그·응답에도 싣지 않는다 (R10.4).
"""

__version__ = "0.2.0"
