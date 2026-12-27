"""제품 도구 2종 — LangChain `@tool`. Deep Agents 내장 harness는 그대로 둔다.

- `calc`: AST 화이트리스트 사칙연산. eval/임의 코드 실행 없음 (SECURITY_REVIEW).
- `word_count`: 텍스트 통계. 사이드이펙트 없음.
- 승인(interrupt_on)은 파일 쓰기 계열(`write_file`, `edit_file`)에 붙인다 —
  내장 filesystem 도구를 그대로 게이트로 쓰므로 승인 우회 경로를 재구현하지 않는다.
"""

from __future__ import annotations

import ast
import asyncio
import operator
from typing import Callable

from langchain_core.tools import tool

from .config import MEMORY_NAMESPACE

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARYOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_MAX_POW = 64


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > _MAX_POW or abs(left) > _MAX_POW):
            raise ValueError(f"거듭제곱 지수는 {_MAX_POW} 이하만 허용")
        return _BINOPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARYOPS:
        return _UNARYOPS[type(node.op)](_eval(node.operand))
    raise ValueError("숫자와 +,-,*,/,//,% ** 만 허용됩니다")


@tool
def calc(expression: str) -> str:
    """숫자 산술식 하나를 계산한다. 예: calc("12*8+3"), calc("(7+5)/4").

    허용 연산: + - * / // % ** (거듭제곱 지수 절댓값 64 이하). 변수·함수·임의 코드는 거부된다.
    """
    try:
        value = _eval(ast.parse(expression[:200], mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, RecursionError) as exc:
        return f"계산 실패: {type(exc).__name__}: {exc}"
    return f"{expression} = {value}"


@tool
def word_count(text: str) -> str:
    """문장의 단어·글자·문장 수를 센다. 붙은 텍스트를 요약하기 전 크기 확인용."""
    words = [w for w in text.split() if w.strip()]
    sentences = [s for s in text.replace("\n", " ").split(".") if s.strip()]
    return (f"words={len(words)} chars={len(text)} sentences={len(sentences)}")


TOOLS = [calc, word_count]


def make_recall_tool(*, index, store, get_client: Callable[[], object | None], min_score: float = 0.2,
                     namespaces=None):
    """장기 메모리 검색 도구 — 원문은 LangGraph store, 검색은 기존 파생 인덱스(recall.py)만 쓴다.

    namespaces는 이 세션이 접근할 수 있는 Scope 집합이다(User + 선택적 Workspace).
    검색/인덱스/원문 재검증이 모두 같은 집합을 쓰므로 다른 Scope의 Memory는 반환되지 않는다.
    """
    scopes = tuple(namespaces or (MEMORY_NAMESPACE,))
    ns_by_path = {"/".join(ns): ns for ns in scopes}

    @tool
    async def recall(query: str, k: int = 3) -> str:
        """저장된 장기 메모리(/memories, 워크스페이스 세션이면 /workspace-memory)에서 유사한 내용을 찾는다.

        사용자 선호·과거 사실을 확인할 때 쓴다. 원문은 LangGraph store가 소유하고, 이 도구는
        기존 임베딩 인덱스(파생)에서 상위 k개만 돌려준다. 인덱스가 비어 있으면 먼저 재구축한다.
        """
        client = get_client()
        if client is None:
            return "recall 불가: EMBEDDING_BASE_URL/EMBEDDING_MODEL이 설정되지 않았습니다."
        from .embeddings import EmbeddingError

        try:
            await index.sync(store, client, scopes)
            hits = await asyncio.to_thread(index.search, client, query, max(1, min(int(k or 3), 10)),
                                          min_score, scopes)
        except EmbeddingError as exc:
            return f"recall 실패: {str(exc)[:200]}"

        valid = []
        for hit in hits:
            ns = ns_by_path.get(hit["namespace"])
            if ns is None:
                continue  # 허용 Scope 밖의 인덱스 행은 절대 반환하지 않는다.
            item = await store.aget(ns, hit["key"])
            if item is None:
                continue  # 원본이 삭제된 Index 행은 반환하지 않는다.
            content = str((item.value or {}).get("content", "")) if isinstance(item.value, dict) else ""
            if hit["text"] and hit["text"] not in content:
                continue
            valid.append(hit)
        if not valid:
            return "recall 결과 없음: 저장된 메모리에 일치하는 내용이 없습니다."
        lines = [f"- {h['path']} (scope {h['scope']}, score {h['score']}): {h['text']}" for h in valid]
        return "recall 결과(상위 %d):\n%s" % (len(valid), "\n".join(lines))

    return recall


# 승인 게이트: 내장 filesystem 쓰기/삭제 도구. decisions는 UI 버튼(승인/거절)과 1:1.
APPROVAL_TOOLS = ("write_file", "edit_file", "delete")
