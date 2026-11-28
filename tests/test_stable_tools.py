"""Speed (2026-11-19): with "stable_tools" every reply carries the same tool list, so a reply with tools and one without
share the beginning of the prompt (qwen3.5 renders the tools block first). A fake Ollama: no model needed."""
import asyncio
import json

import httpx

from core.config import LLMConfig
from core.llm import OllamaBackend

TOOLS = [{"type": "function", "function": {"name": "web_search", "description": "d", "parameters": {"type": "object"}}}]
MSGS = [{"role": "system", "content": "S"}, {"role": "user", "content": "hi"}]


def fake(handler):
    """A backend whose HTTP goes to `handler(request_json) -> list of NDJSON dicts or one JSON dict`."""
    b = OllamaBackend(LLMConfig(model="qwen3.5:9b-q4_K_M", think=False))
    sent = []

    def route(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append((request.url.path, body))
        out = handler(body)
        if isinstance(out, list):
            return httpx.Response(200, content="\n".join(json.dumps(x) for x in out).encode())
        return httpx.Response(200, json=out)
    b.client = httpx.AsyncClient(base_url="http://x", transport=httpx.MockTransport(route))
    return b, sent


def run(coro):
    return asyncio.run(coro)


async def collect(b, msgs=MSGS):
    return [p async for p in b.chat_stream(msgs)]


def says(text):
    return [{"message": {"content": text}}, {"done": True}]


def test_off_by_default_no_tools_sent():
    b, sent = fake(lambda body: says("Hello"))
    assert run(collect(b)) == ["Hello"] and "tools" not in sent[0][1]


def test_plain_turn_carries_the_stable_tool_list():
    b, sent = fake(lambda body: says("Hello"))
    b.stable_tools = lambda: TOOLS
    assert run(collect(b)) == ["Hello"] and sent[0][1]["tools"] == TOOLS and len(sent) == 1


def test_tools_switched_off_sends_none():
    b, sent = fake(lambda body: says("Hello"))
    b.stable_tools = lambda: None
    run(collect(b))
    assert "tools" not in sent[0][1]


def test_tool_request_on_a_plain_turn_is_answered_again_without_tools():
    def handler(body):
        if body.get("tools"):
            return [{"message": {"tool_calls": [{"function": {"name": "web_search", "arguments": {"query": "x"}}}]}}, {"done": True}]
        return says("Good night")
    b, sent = fake(handler)
    b.stable_tools = lambda: TOOLS
    assert run(collect(b)) == ["Good night"] and b.plain_tool_calls == 1
    assert [bool(s[1].get("tools")) for s in sent] == [True, True, False]   # asks again with the same tools first, the old way only if it still asks


def test_retry_keeps_the_same_tools_so_the_prompt_start_is_unchanged():
    def handler(body):
        if body.get("tools") and "no tool is needed" not in body["messages"][-1]["content"]:
            return [{"message": {"tool_calls": [{"function": {"name": "web_search", "arguments": {"query": "x"}}}]}}, {"done": True}]
        return says("Good night")
    b, sent = fake(handler)
    b.stable_tools = lambda: TOOLS
    assert run(collect(b)) == ["Good night"] and b.plain_tool_calls == 1
    assert len(sent) == 2 and sent[0][1]["tools"] == sent[1][1]["tools"] and sent[0][1]["messages"][0] == sent[1][1]["messages"][0]


def test_words_before_a_tool_request_are_kept_not_asked_again():
    b, sent = fake(lambda body: [{"message": {"content": "Sure. "}},
                                 {"message": {"tool_calls": [{"function": {"name": "web_search", "arguments": {}}}]}},
                                 {"done": True}])
    b.stable_tools = lambda: TOOLS
    assert run(collect(b)) == ["Sure. "] and b.plain_tool_calls == 0 and len(sent) == 1


def test_warm_reads_exactly_what_ollama_renders_with_the_tools_block():
    rendered = "<|im_start|>system\n# Tools ...\n\nS<|im_end|>\n<|im_start|>user\nOLD<|im_end|>\n<|im_start|>assistant\nA<|im_end|>\n<|im_start|>user\nHello.<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"

    def handler(body):
        return {"_debug_info": {"rendered_template": rendered}} if body.get("_debug_render_only") else {"done": True}
    b, sent = fake(handler)
    b.stable_tools = lambda: TOOLS
    run(b.warm([{"role": "system", "content": "S"}, {"role": "user", "content": "Hello."}]))
    gen = [s for s in sent if s[0] == "/api/generate"][0][1]
    assert gen["raw"] and gen["prompt"].endswith("A<|im_end|>\n") and "# Tools" in gen["prompt"] and "Hello." not in gen["prompt"]


def test_warm_without_stable_tools_is_unchanged():
    b, sent = fake(lambda body: {"done": True})
    run(b.warm([{"role": "system", "content": "S"}, {"role": "user", "content": "Hello."}]))
    assert sent[0][0] == "/api/generate" and sent[0][1]["prompt"] == "<|im_start|>system\nS<|im_end|>\n" and len(sent) == 1


def test_warm_falls_back_when_ollama_cannot_render():
    b, sent = fake(lambda body: {"done": True})     # ignores the render-only flag: no _debug_info
    b.stable_tools = lambda: TOOLS
    run(b.warm([{"role": "system", "content": "S"}, {"role": "user", "content": "Hello."}]))
    last = sent[-1]
    assert last[0] == "/api/chat" and last[1]["tools"] == TOOLS and last[1]["options"]["num_predict"] == 1
