"""FallbackChat and SJ_LLM_FALLBACK without the network: fake adapters that answer or raise on cue."""
import pytest

from bot import llm as llm_module
from bot.llm_base import LLMTurn, ToolCall
from bot.llm_fallback import FallbackChat, should_fall_back


class StatusError(Exception):
    def __init__(self, status, msg="boom", headers=None):
        super().__init__(f"Error code: {status} - {msg}")
        self.status_code = status
        self.response = type("R", (), {"status_code": status, "headers": headers or {}})()


class Fake:
    def __init__(self, *outcomes, model="m"):
        self.outcomes, self.calls, self.model, self.tokens = list(outcomes), [], model, 0

    def generate(self, messages, system=None, tools=None):
        self.calls.append({"messages": messages, "system": system, "tools": tools})
        r = self.outcomes.pop(0)
        if isinstance(r, Exception):
            raise r
        self.tokens += 10
        return r


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_rate_limit_moves_to_the_next_provider_and_passes_system_and_tools():
    a, b = Fake(StatusError(429), model="a-model"), Fake(LLMTurn(text="hi"), model="b-model")
    chat = FallbackChat([("a", a), ("b", b)])
    assert chat.generate([{"role": "user", "text": "q"}], system="S", tools=[{"name": "t"}]).text == "hi"
    assert b.calls[0]["system"] == "S" and b.calls[0]["tools"] == [{"name": "t"}]
    assert chat.model == "b-model" and chat.tokens == 10


def test_rate_limited_provider_is_skipped_until_cooldown_ends():
    clock = Clock()
    a = Fake(StatusError(429), LLMTurn(text="a back"))
    b = Fake(LLMTurn(text="b1"), LLMTurn(text="b2"))
    chat = FallbackChat([("a", a), ("b", b)], cooldown=60, clock=clock)
    assert chat.generate([]).text == "b1"
    clock.t += 30
    assert chat.generate([]).text == "b2" and len(a.calls) == 1      # a not even tried while cooling down
    clock.t += 31
    assert chat.generate([]).text == "a back"


def test_retry_after_header_sets_the_cooldown():
    clock = Clock()
    a = Fake(StatusError(429, headers={"retry-after": "5"}), LLMTurn(text="a"))
    chat = FallbackChat([("a", a), ("b", Fake(LLMTurn(text="b")))], cooldown=60, clock=clock)
    chat.generate([])
    clock.t += 6
    assert chat.generate([]).text == "a"


def test_server_error_falls_back_but_bad_request_is_raised():
    chat = FallbackChat([("a", Fake(StatusError(503))), ("b", Fake(LLMTurn(text="ok")))])
    assert chat.generate([]).text == "ok"
    b = Fake(LLMTurn(text="never"))
    chat = FallbackChat([("a", Fake(StatusError(400))), ("b", b)])
    with pytest.raises(StatusError):
        chat.generate([])
    assert b.calls == []


def test_all_providers_failing_raises_the_last_error():
    chat = FallbackChat([("a", Fake(StatusError(429))), ("b", Fake(StatusError(429, "second")))])
    with pytest.raises(StatusError, match="second"):
        chat.generate([])


def test_raw_is_only_echoed_to_the_adapter_that_made_it():
    a = Fake(LLMTurn(tool_calls=[ToolCall("list_brands")], raw=["id1"]), StatusError(429))
    b = Fake(LLMTurn(text="done"))
    chat = FallbackChat([("a", a), ("b", b)])
    turn = chat.generate([{"role": "user", "text": "q"}])
    history = [{"role": "user", "text": "q"},
               {"role": "assistant", "text": "", "tool_calls": turn.tool_calls, "raw": turn.raw},
               {"role": "tool", "name": "list_brands", "result": {}}]
    assert chat.generate(history).text == "done"
    assert a.calls[1]["messages"][1]["raw"] == ["id1"]               # a gets its own raw back
    assert b.calls[0]["messages"][1]["raw"] is None                  # b rebuilds from tool_calls
    assert history[1]["raw"] is turn.raw                             # caller's history untouched


def test_gemini_style_and_connection_errors_count():
    class ClientError(Exception):
        code = 429
    class APIConnectionError(Exception):
        pass
    class APITimeoutError(APIConnectionError):
        pass
    assert should_fall_back(ClientError("RESOURCE_EXHAUSTED"))
    assert should_fall_back(APIConnectionError("down"))
    assert not should_fall_back(APITimeoutError("slow"))
    assert not should_fall_back(ValueError("bad"))


def test_get_llm_builds_the_chain_from_env(monkeypatch):
    built = []

    def build(provider, model=None):
        built.append((provider, model))
        if provider == "mistral":
            raise RuntimeError("MISTRAL_API_KEY is not set")
        return Fake(model=model or "main")

    monkeypatch.setenv("SJ_LLM_PROVIDER", "groq")
    monkeypatch.setenv("SJ_LLM_FALLBACK", "gemini, mistral, groq:llama-3.3-70b-versatile")
    chat = llm_module.get_llm(build=build)
    assert isinstance(chat, FallbackChat)
    assert built == [("groq", None), ("gemini", "gemini-2.5-flash"), ("mistral", "mistral-small-latest"),
                     ("groq", "llama-3.3-70b-versatile")]
    assert [label for label, _ in chat.chain] == ["groq", "gemini:gemini-2.5-flash", "groq:llama-3.3-70b-versatile"]


def test_get_llm_without_fallback_returns_the_plain_adapter(monkeypatch):
    monkeypatch.setenv("SJ_LLM_PROVIDER", "groq")
    monkeypatch.delenv("SJ_LLM_FALLBACK", raising=False)
    main = Fake()
    assert llm_module.get_llm(build=lambda p, m=None: main) is main


def test_unknown_fallback_provider_is_an_error():
    with pytest.raises(RuntimeError, match="nope"):
        llm_module.parse_fallback("gemini,nope")
