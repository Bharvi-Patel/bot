"""Production time limits: the per-turn deadline, the model-call timeouts, and the OpenAI preset."""
import pytest

from bot import router
from bot.llm_base import LLMTurn, ToolCall, llm_max_retries, llm_timeout


class _SlowToolModel:
    """Always asks for a tool, and the clock jumps 10 s per model call."""
    def __init__(self, clock):
        self.clock, self.calls = clock, 0

    def generate(self, messages, system=None, tools=None):
        self.calls += 1
        self.clock[0] += 10
        if messages and messages[-1].get("text", "").startswith("No more tool calls"):
            return LLMTurn(text="We are open 9 to 7.")
        return LLMTurn(text="", tool_calls=[ToolCall("get_store_info", {"n": self.calls})])


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(router.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(router, "run_tool", lambda name, args, ctx=None: {"name": "Store", "phone": "555"})
    return now


def test_no_new_tool_round_after_most_of_the_budget_and_the_model_answers_from_what_it_has(clock, monkeypatch):
    monkeypatch.setenv("BOT_TURN_DEADLINE", "25")
    model = _SlowToolModel(clock)
    out = router.answer("what are your hours?", model)
    assert out["reply"].startswith("We are open 9 to 7.")
    assert model.calls <= 3                        # 2 tool rounds (20 s > 15 s) then the final answer, not 5 + 2


def test_past_the_whole_budget_no_further_model_call_is_made(clock, monkeypatch):
    monkeypatch.setenv("BOT_TURN_DEADLINE", "5")
    model = _SlowToolModel(clock)
    out = router.answer("what are your hours?", model)
    assert out["blocked"] == "turn_deadline" and model.calls == 1


def test_a_zero_deadline_turns_it_off_for_eval_runs(clock, monkeypatch):
    monkeypatch.setenv("BOT_TURN_DEADLINE", "0")
    model = _SlowToolModel(clock)
    router.answer("what are your hours?", model)
    assert model.calls == router.MAX_TOOL_CALLS_PER_TURN + 3     # the old behaviour: every round (5 + 2), then the final answer


def test_model_call_timeout_and_retries_come_from_the_environment(monkeypatch):
    monkeypatch.delenv("SJ_LLM_TIMEOUT", raising=False)
    monkeypatch.delenv("SJ_LLM_MAX_RETRIES", raising=False)
    assert llm_timeout() == 20.0 and llm_max_retries() == 1
    monkeypatch.setenv("SJ_LLM_TIMEOUT", "12")
    monkeypatch.setenv("SJ_LLM_MAX_RETRIES", "0")
    assert llm_timeout() == 12.0 and llm_max_retries() == 0


class _Completions:
    def __init__(self):
        self.seen = []

    def create(self, **kw):
        self.seen.append(kw)
        if "temperature" in kw:
            raise ValueError("Unsupported value: 'temperature' does not support 0.2 with this model.")

        class Msg:
            content, tool_calls = "hi", None

        class Choice:
            message = Msg()

        class Resp:
            choices, usage = [Choice()], None
        return Resp()


def test_openai_reasoning_models_get_no_temperature_after_the_first_rejection(monkeypatch):
    from bot.llm_openai_compat import OpenAICompatChat
    completions = _Completions()

    class Client:
        class chat:
            pass
    Client.chat.completions = completions
    llm = OpenAICompatChat(preset="openai", model="gpt-5-mini", client=Client())
    llm._throttle = lambda: None
    assert llm.generate([{"role": "user", "text": "hi"}]).text == "hi"
    assert llm.generate([{"role": "user", "text": "hi"}]).text == "hi"
    assert ["temperature" in kw for kw in completions.seen] == [True, False, False]


def test_the_openai_preset_reads_openai_api_key_and_needs_no_base_url(monkeypatch):
    from bot import llm_openai_compat as compat
    seen = {}

    class FakeOpenAI:
        def __init__(self, **kw):
            seen.update(kw)
    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("SJ_LLM_API_KEY", raising=False)
    monkeypatch.delenv("SJ_LLM_BASE_URL", raising=False)
    compat.OpenAICompatChat(preset="openai", model="gpt-5-mini")
    assert seen["api_key"] == "sk-test" and seen["base_url"] is None and seen["timeout"] == llm_timeout()
