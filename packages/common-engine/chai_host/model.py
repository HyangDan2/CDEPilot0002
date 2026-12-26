"""provider -> LangChain BaseChatModel 조립.

Deep Agents가 model을 받으므로 별도 호출 계층을 두지 않는다 (R01/R02: 공식 인터페이스 사용).
kind=openai  -> OpenAI wire format 직결 (NVIDIA integrate 포함)
kind=ollama  -> Ollama native /api (langchain-ollama)
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from .config import ProviderProfile


def build_chat_model(profile: ProviderProfile, *, max_tokens: int, timeout: float, temperature: float = 0.2,
                     reasoning: str | None = None):
    # profile.max_input_tokens를 알려줘야 Deep Agents의 요약 미들웨어가 입력 예산을 계산해
    # 압축을 선제 발동한다 (unknown -> 예산 없음 -> provider ContextOverflow만 겪는다).
    model_profile = {"max_input_tokens": profile.max_input_tokens} if profile.max_input_tokens else None
    if profile.kind == "ollama":
        from langchain_ollama import ChatOllama

        options: dict = {"temperature": temperature, "num_predict": max_tokens}
        if profile.max_input_tokens:
            options["num_ctx"] = profile.max_input_tokens  # 서버 창과 프로필 신고를 일치시킨다
        return ChatOllama(
            base_url=profile.base_url,
            model=profile.model,
            profile=model_profile,
            client_kwargs={"timeout": timeout},
            **options,
        )

    from langchain_openai import ChatOpenAI

    # FIX-06: 세션에서 확정된 추론 값만 실제 요청 파라미터로 전달한다. 'default'는 현재와
    # 동일하게 아무 파라미터도 보내지 않는다(프롬프트 문구로 흉내내지 않는다).
    extra: dict = {}
    if reasoning and reasoning != "default":
        capability = profile.reasoning or {}
        delivery = capability.get("delivery")
        if delivery == "effort":
            if reasoning not in ("off", "low", "medium", "high"):
                raise ValueError(f"{profile.name}: 지원되지 않는 추론 값입니다: {reasoning}")
            extra["reasoning_effort"] = reasoning
        elif delivery == "thinking":
            if reasoning != "high":
                raise ValueError(f"{profile.name}: thinking 방식은 default/high만 지원합니다")
            extra["extra_body"] = {"chat_template_kwargs": {"thinking": True}}
        else:
            raise ValueError(f"{profile.name}: 추론 제어가 지원되지 않습니다")

    class CompatibleChatOpenAI(ChatOpenAI):
        """Strict OpenAI-compatible servers (DTA, AI Gateway) refuse shapes only OpenAI itself needs:
        max_completion_tokens, developer role, non-string/list content on assistant/tool/system messages,
        empty list user content, or empty assistant content without tool_calls."""

        @staticmethod
        def _flatten_parts(parts: list) -> str:
            texts: list[str] = []
            for p in parts:
                if isinstance(p, str):
                    texts.append(p)
                elif isinstance(p, dict) and isinstance(p.get("text"), str):
                    texts.append(p["text"])
            return "\n\n".join(texts)

        def _get_request_payload(self, input_, *, stop=None, **kwargs):
            payload = super()._get_request_payload(input_, stop=stop, **kwargs)
            if "max_completion_tokens" in payload:
                payload["max_tokens"] = payload.pop("max_completion_tokens")
            for message in payload.get("messages", []):
                if message.get("role") == "developer":
                    message["role"] = "system"
                role = message.get("role")
                parts = message.get("content")
                if role == "user":
                    if isinstance(parts, list):
                        if not parts or all(isinstance(p, dict) and p.get("type") == "text" for p in parts):
                            message["content"] = self._flatten_parts(parts)
                        else:
                            kept = [
                                p for p in parts
                                if isinstance(p, dict) and (
                                    (p.get("type") == "text" and isinstance(p.get("text"), str))
                                    or (p.get("type") == "image_url" and isinstance(p.get("image_url"), dict))
                                )
                            ]
                            message["content"] = kept if kept else ""
                    elif not isinstance(parts, str):
                        message["content"] = "" if parts is None else str(parts)
                elif role in ("system", "tool"):
                    if isinstance(parts, list):
                        message["content"] = self._flatten_parts(parts)
                    elif not isinstance(parts, str):
                        message["content"] = "" if parts is None else str(parts)
                elif role == "assistant":
                    if isinstance(parts, list):
                        message["content"] = self._flatten_parts(parts)
                    elif parts is not None and not isinstance(parts, str):
                        message["content"] = str(parts)
                    tcs = message.get("tool_calls")
                    if isinstance(tcs, list) and len(tcs) == 0:
                        message.pop("tool_calls", None)
                        tcs = None
                    if not tcs and not isinstance(message.get("content"), str):
                        message["content"] = ""
            return payload

    uds_path = os.environ.get(f"{profile.name.upper()}_SOCKET") or os.environ.get("AI_GATEWAY_SOCKET")
    if uds_path:
        import httpx
        extra["http_client"] = httpx.Client(transport=httpx.HTTPTransport(uds=uds_path), timeout=timeout)
        extra["http_async_client"] = httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=uds_path), timeout=timeout)

    if "stream_chunk_timeout" in getattr(ChatOpenAI, "model_fields", {}):
        extra.setdefault("stream_chunk_timeout", timeout)

    client = ChatOpenAI if urlsplit(profile.base_url).hostname == "api.openai.com" else CompatibleChatOpenAI
    return client(
        base_url=profile.base_url,
        # OpenAI 호환 서버는 키 헤더가 필요하다. 로컬 무인증 엔드포인트에서는 아무 값이나 보내도 통과한다.
        api_key=profile.api_key or "unused",
        model=profile.model,
        profile=model_profile,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        stream_usage=True,
        **extra,
    )
