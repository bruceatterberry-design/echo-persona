"""Coding requests go to the fallback model; everyday chat (including a Volkswagen Bug) does not."""
import asyncio, json
import httpx
from core.codetask import is_coding
from core.config import LLMConfig
from core.llm import OllamaBackend

YES = ["Write me a Python script that renames all my photos", "can you fix my code, it throws a syntax error", "```\nprint(1)\n``` why does this fail",
       "How do I sort a list in JavaScript?", "Write a function to reverse a string", "give me a SQL query to count the rows in the table",
       "explain this regex", "Debug this function for me please", "I get a traceback when I run it", "write a bash script to back up a folder"]
NO = ["Tell me about the yellow Volkswagen Bug", "What's on TV, which program is good tonight?", "That's all.", "How was your day?", "Is the llm model warmed up?",
      "Write a poem about the lake", "Can you bug me about my appointment tomorrow?", "What is Python's lifespan, the snake?", "Write a letter to the loved one's mom", "I have a bug in my garden"]


def test_detects_coding_requests():
    assert [t for t in YES if not is_coding(t)] == []


def test_leaves_everyday_talk_alone():
    assert [t for t in NO if is_coding(t)] == []


def test_other_model_for_one_reply_without_thinking_or_tools():
    sent = []

    def route(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, content=(json.dumps({"message": {"content": "ok"}}) + "\n" + json.dumps({"done": True})).encode())
    b = OllamaBackend(LLMConfig(model="test-model:latest", think=False, options={"presence_penalty": 1.5}))
    b.stable_tools = lambda: [{"type": "function"}]
    b.client = httpx.AsyncClient(base_url="http://x", transport=httpx.MockTransport(route))

    async def go():
        return [p async for p in b.chat_stream([{"role": "user", "content": "hi"}], model="llama3.1:8b")]
    assert asyncio.run(go()) == ["ok"]
    body = sent[0]
    assert body["model"] == "llama3.1:8b" and "think" not in body and "tools" not in body and "presence_penalty" not in body["options"]


def test_code_keeps_its_parentheses_but_cues_still_vanish():
    from core.schema import ActionFilter
    for pieces in (["[thoughtful] ```py", "thon\ndef big(num", "bers):\n    return max(numbers)\n`", "``\nUses `max(", "numbers)` (smiles) done."],):
        f = ActionFilter(); out = ""
        for p in pieces:
            out += f.feed(p)[0]
        out += f.feed("", final=True)[0]
        assert "def big(numbers):" in out and "return max(numbers)" in out and "`max(numbers)`" in out
        assert "smiles" not in out and "thoughtful" not in out and "done." in out


def test_voice_skips_code_blocks_even_when_split_across_pieces():
    import core.schema as sc
    sc._FENCE.update(on=False, t=0.0)
    whole = sc.speakable(sc.skip_code("```python\ndef big(lst):\n    return max(lst)\n```\nThis finds the largest number."))
    assert whole == "This finds the largest number."
    sc._FENCE.update(on=False, t=0.0)
    spoken = [sc.skip_code(p) for p in ["Here you go. ```pyth", "on\ndef big(lst):\n", "    return max(lst)\n", "```", " It finds the largest."]]
    assert "".join(spoken).split() == ["Here", "you", "go.", "It", "finds", "the", "largest."]


# ---- think_hard: a hard question may think first (time-boxed), on another model if asked; the thinking is never spoken ----
def _think_backend(handler):
    import httpx as _h, json as _j
    from core.config import LLMConfig as _C
    from core.llm import OllamaBackend as _B
    sent = []

    def route(req):
        body = _j.loads(req.content); sent.append(body)
        lines = handler(body)
        return _h.Response(200, content="\n".join(_j.dumps(x) for x in lines).encode())
    b = _B(_C(model="test-model:latest", think=False, options={"top_p": 0.85}))
    b.client = _h.AsyncClient(base_url="http://x", transport=_h.MockTransport(route))
    return b, sent


async def _drain(b, **kw):
    return [p async for p in b.chat_stream([{"role": "user", "content": "q"}], **kw)]


def test_thinking_is_hidden_and_runs_on_the_thinking_model():
    b, sent = _think_backend(lambda body: [{"message": {"thinking": "hmm "}}, {"message": {"thinking": "so 5"}}, {"message": {"content": "Five."}}, {"done": True}])
    out = asyncio.run(_drain(b, think_s=30, think_model="qwen3.5:9b-q4_K_M", think_messages=[{"role": "user", "content": "short"}]))
    assert out == ["Five."] and b.think_turns == 1 and b.think_timeouts == 0
    assert sent[0]["model"] == "qwen3.5:9b-q4_K_M" and sent[0]["think"] is True and sent[0]["messages"][0]["content"] == "short" and "tools" not in sent[0]


def test_out_of_time_thinking_is_answered_the_ordinary_way(monkeypatch):
    import core.llm as L
    clock = iter(x * 20.0 for x in range(100))              # every look at the clock is 20 s later
    monkeypatch.setattr(L.time, "perf_counter", lambda: next(clock))

    def handler(body):
        return [{"message": {"thinking": "still thinking"}}, {"done": True}] if body.get("think") else [{"message": {"content": "Plain answer."}}, {"done": True}]
    b, sent = _think_backend(handler)
    out = asyncio.run(_drain(b, think_s=10))
    assert out == ["Plain answer."] and b.think_timeouts == 1 and [s.get("think") for s in sent] == [True, False]


def test_model_without_thinking_mode_reasons_step_by_step_and_only_the_answer_is_spoken():
    from core.llm import has_thinking_mode, final_answer
    assert has_thinking_mode("qwen3.5:9b-q4_K_M") and has_thinking_mode("qwen3:8b") and not has_thinking_mode("llama3.1:8b")
    assert final_answer("Reasoning: 3 + 4 = 7. Answer: It is seven.") == "It is seven."
    b, sent = _think_backend(lambda body: [{"message": {"content": "Reasoning: 2 times 3 is 6. "}}, {"message": {"content": "Answer: Six."}}, {"done": True}])
    out = asyncio.run(_drain(b, think_s=30, think_model="llama3.1:8b", think_messages=[{"role": "system", "content": "S"}, {"role": "user", "content": "q"}]))
    assert out == ["Six."] and "think" not in sent[0] and sent[0]["model"] == "llama3.1:8b" and "Answer:" in sent[0]["messages"][0]["content"]


def test_a_thinking_model_that_is_silent_or_unreachable_never_hangs_the_reply():
    import httpx as _h, json as _j
    from core.config import LLMConfig as _C
    from core.llm import OllamaBackend as _B
    seen = []

    def route(req):
        body = _j.loads(req.content); seen.append(body.get("model"))
        if body.get("model") == "slow-thinker:1b":
            raise _h.ReadTimeout("no answer")
        return _h.Response(200, content=(_j.dumps({"message": {"content": "Plain."}}) + "\n" + _j.dumps({"done": True})).encode())
    b = _B(_C(model="test-model:latest", think=False))
    b.client = _h.AsyncClient(base_url="http://x", transport=_h.MockTransport(route))
    out = asyncio.run(_drain(b, think_s=5, think_model="slow-thinker:1b"))
    assert out == ["Plain."] and b.think_timeouts == 1 and seen == ["slow-thinker:1b", "test-model:latest"]
