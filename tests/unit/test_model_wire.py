"""What goes on the wire must be what strict OpenAI-compatible servers (DTA, AI Gateway) accept."""
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from micro_backend.engine.config import ProviderProfile
from micro_backend.engine.model import build_chat_model

IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}


def payload(base):
    profile = ProviderProfile(name="nvidia", kind="openai", base_url=base, model="m", api_key="test-not-a-secret",
                              max_input_tokens=None, reasoning={})
    text = lambda *t: [{"type": "text", "text": x} for x in t]
    return build_chat_model(profile, max_tokens=77, timeout=5)._get_request_payload(
        [SystemMessage(text("a", "b")), HumanMessage(text("hi")), HumanMessage([*text("see"), IMAGE])])


def test_compatible_server():
    sent = payload("http://127.0.0.1:8770/v1")
    assert sent["max_tokens"] == 77 and "max_completion_tokens" not in sent
    assert [m["content"] for m in sent["messages"][:2]] == ["a\n\nb", "hi"]
    assert sent["messages"][2]["content"][1]["type"] == "image_url"  # images stay parts


def test_openai_itself_is_unchanged():
    sent = payload("https://api.openai.com/v1")
    assert sent["max_completion_tokens"] == 77 and "max_tokens" not in sent


def test_reasoning_effort_wire_forwarding():
    cap = {"supported": True, "options": ["default", "off", "low", "medium", "high"],
           "default": "default", "delivery": "effort", "model": "m", "reason": None}
    profile = ProviderProfile(name="gateway", kind="openai", base_url="http://127.0.0.1:8770/v1",
                              model="m", api_key="test-not-a-secret", max_input_tokens=None, reasoning=cap)
    msgs = [HumanMessage("hi")]

    sent_default = build_chat_model(profile, max_tokens=77, timeout=5, reasoning="default")._get_request_payload(msgs)
    assert "reasoning_effort" not in sent_default

    sent_off = build_chat_model(profile, max_tokens=77, timeout=5, reasoning="off")._get_request_payload(msgs)
    assert sent_off["reasoning_effort"] == "off"

    sent_low = build_chat_model(profile, max_tokens=77, timeout=5, reasoning="low")._get_request_payload(msgs)
    assert sent_low["reasoning_effort"] == "low"


def test_strict_message_normalization_for_gateway():
    """Assistant empty/reasoning-block content, tool list content, and empty user parts must normalize to str."""
    profile = ProviderProfile(name="gateway", kind="openai", base_url="http://127.0.0.1:8770/v1",
                              model="m", api_key="test-not-a-secret", max_input_tokens=None, reasoning={})
    model = build_chat_model(profile, max_tokens=77, timeout=5)
    msgs = [
        SystemMessage([{"type": "text", "text": "sys"}]),
        HumanMessage([]),
        AIMessage(content=[{"type": "reasoning", "reasoning": "secret"}, {"type": "text", "text": "done"}]),
        AIMessage(content="", tool_calls=[{"id": "call_1", "name": "office_document_read", "args": {}}]),
        ToolMessage(content=[{"type": "text", "text": "ok"}], tool_call_id="call_1"),
        AIMessage(content=[]),
    ]
    sent = model._get_request_payload(msgs)
    out = sent["messages"]
    assert out[0]["content"] == "sys"
    assert out[1]["content"] == ""
    assert out[2]["content"] == "done"
    assert out[3]["tool_calls"][0]["id"] == "call_1"
    assert out[4]["content"] == "ok" and out[4]["tool_call_id"] == "call_1"
    assert out[5]["content"] == "" and "tool_calls" not in out[5]
