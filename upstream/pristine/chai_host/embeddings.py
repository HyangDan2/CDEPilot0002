"""임베딩 클라이언트 — LAN Ollama embedding (OpenAI 호환 /v1/embeddings 폴백).

- 단일 owner는 LangGraph store(메모리 파일)이고, 임베딩은 그 store를 *색인* 하는 용도로만 쓴다.
  메모리 원문을 두 곳에 쓰는 이중 저장은 하지 않는다 (ARCHITECTURE_PROPOSAL §4.2).
- 키는 env로만. 값은 로그·응답에 남기지 않는다.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


class EmbeddingError(RuntimeError):
    pass


@dataclass(frozen=True)
class EmbeddingClient:
    base_url: str
    model: str
    dim: int | None = None
    api_key: str = ""
    timeout: float = 30.0
    retries: int = 1  # 공유 LAN 박스의 모델 언로드/재적재로 첫 호출이 지연된다 (cold start)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Ollama native /api/embed 우선, 실패 시 OpenAI 호환 /v1/embeddings."""
        try:
            native = self._post(f"{self.base_url}/api/embed", {"model": self.model, "input": texts})
        except EmbeddingError:
            native = None  # native 미지원/장애 -> OpenAI 호환 경로로 한 번 더
        if isinstance(native, dict) and isinstance(native.get("embeddings"), list):
            vectors = native["embeddings"]
        else:
            openai = self._post(
                f"{self.base_url}/v1/embeddings",
                {"model": self.model, "input": texts if len(texts) > 1 else texts[0]},
            )
            data = (openai or {}).get("data") or []
            vectors = [item.get("embedding") or [] for item in data]
        if len(vectors) != len(texts):
            raise EmbeddingError(f"임베딩 개수 불일치: {len(vectors)} != {len(texts)}")
        if self.dim and vectors and len(vectors[0]) != self.dim:
            raise EmbeddingError(f"임베딩 차수 불일치: {len(vectors[0])} != 선언 {self.dim}")
        return vectors

    def probe(self) -> dict:
        vector = self.embed(["probe"])[0]
        return {"model": self.model, "dim": len(vector), "base_url": self.base_url}

    def _post(self, url: str, payload: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode())
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last = exc
                if attempt < self.retries:
                    time.sleep(2.0)  # 모델 재적재 대기 (URL/키 문자열은 추적에 남기지 않는다)
        raise EmbeddingError(f"embedding endpoint 호출 실패: {type(last).__name__}") from last


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0
