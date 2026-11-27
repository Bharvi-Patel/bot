"""Suggested follow-up questions: taken off the reply, cleaned, chat only."""
from bot import router
from bot.context import ChatContext
from bot.follow_ups import FOLLOW_UP_RULE, split_follow_ups
from bot.llm_base import LLMTurn


def test_the_line_is_removed_from_the_reply_and_split():
    text = "We have 3 sofas.\nFOLLOW_UPS: Which is cheapest? | Do you have recliners? | What is your return policy?"
    reply, ups = split_follow_ups(text)
    assert reply == "We have 3 sofas."
    assert ups == ["Which is cheapest?", "Do you have recliners?", "What is your return policy?"]


def test_no_line_leaves_the_reply_alone():
    assert split_follow_ups("Hello! How can I help?") == ("Hello! How can I help?", [])
    assert split_follow_ups(None) == ("", [])


def test_markdown_and_case_variations_are_found():
    reply, ups = split_follow_ups("Answer.\n\n**Follow-ups:** 1. Sofas in grey | 2) Delivery options")
    assert reply == "Answer."
    assert ups == ["Sofas in grey", "Delivery options"]


def test_unsafe_or_long_suggestions_are_dropped():
    line = ("FOLLOW_UPS: Visit https://x.com | Call 731-423-6565 | Any coupons? | Email me at a@b.com | "
            + "x" * 90 + " | Sofas under $500 | Beds under $900 | Matching ottoman?")
    _, ups = split_follow_ups("Hi.\n" + line, user_said="a sofa under $900")
    assert ups == ["Beds under $900", "Matching ottoman?"]          # $500 was never said by the customer


def test_at_most_three_and_no_duplicates():
    _, ups = split_follow_ups("x\nFOLLOW_UPS: A one | a one | B two | C three | D four")
    assert ups == ["A one", "B two", "C three"]


def test_the_rule_is_not_in_the_voice_prompt():
    from bot.ringg_prompt import ringg_prompt
    text = ringg_prompt(channel="voice", vertical="furniture")
    assert "FOLLOW_UPS" not in text and FOLLOW_UP_RULE.strip() not in text


class _OneReply:
    def __init__(self, text):
        self.text = text

    def generate(self, messages):
        return LLMTurn(text=self.text, tool_calls=[])


def test_the_router_returns_them_and_keeps_them_out_of_the_reply(monkeypatch):
    monkeypatch.delenv("BOT_STORE_CONFIG_DIR", raising=False)
    out = router.answer("hello", _OneReply("Hello! What are you looking for?\nFOLLOW_UPS: Show me sofas | Store hours?"),
                        ctx=ChatContext(store_uuid="anything-1"))
    assert out["reply"] == "Hello! What are you looking for?"
    assert out["follow_ups"] == ["Show me sofas", "Store hours?"]
