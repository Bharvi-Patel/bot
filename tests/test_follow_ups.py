"""Suggested next questions: parsed off the end of the model's reply, filtered, and returned as follow_ups."""
from bot import router
from bot.follow_ups import FOLLOW_UP_RULE, split_follow_ups
from bot.ringg_prompt import ringg_prompt
from bot.llm_base import LLMTurn


def test_the_inline_line_is_taken_off_the_reply_and_split():
    text = "The Hartley bed is $499.\n\nNext questions: What sizes does it come in? | Do you have a matching nightstand? | Does delivery include assembly?"
    reply, qs = split_follow_ups(text)
    assert reply == "The Hartley bed is $499."
    assert qs == ["What sizes does it come in?", "Do you have a matching nightstand?", "Does delivery include assembly?"]


def test_a_bulleted_list_under_a_bold_header_also_works():
    text = "We are open 9 to 7.\n\n**Next questions:**\n- Where is the showroom?\n- Do you offer financing?"
    assert split_follow_ups(text) == ("We are open 9 to 7.", ["Where is the showroom?", "Do you offer financing?"])


def test_unanswerable_or_unsafe_suggestions_are_dropped_and_at_most_three_kept():
    text = ("Here are some sofas.\nNext questions: Any discount codes? | Is it in stock? | Can I cancel my order? | "
            "Is there one under $300? | Call 731-423-6565? | Which one is the softest? | Do you have it in grey? | "
            "Does it come in a loveseat? | What about a recliner?")
    reply, qs = split_follow_ups(text)
    assert reply == "Here are some sofas."
    assert qs == ["Which one is the softest?", "Do you have it in grey?", "Does it come in a loveseat?"]


def test_the_customer_s_own_question_is_not_suggested_back_and_no_marker_means_no_chips():
    assert split_follow_ups("Hi.\nNext questions: Do you offer financing?", "do you offer financing")[1] == []
    assert split_follow_ups("Just an answer, no suggestions.") == ("Just an answer, no suggestions.", [])


def test_the_rule_is_chat_only():
    assert "Next questions:" in FOLLOW_UP_RULE
    assert "Next questions" not in ringg_prompt(channel="voice", vertical="furniture")


class _Model:
    def __init__(self, text):
        self.text = text

    def generate(self, messages, system=None, tools=None):
        return LLMTurn(text=self.text, tool_calls=[], raw=None)


def test_the_router_returns_chips_and_keeps_them_out_of_the_reply():
    out = router.answer("hello", _Model("Hello! How can I help?\nNext questions: What are your store hours? | Do you offer financing?"))
    assert out["reply"] == "Hello! How can I help?" and "Next questions" not in out["reply"]
    assert out["follow_ups"] == ["What are your store hours?", "Do you offer financing?"]


def test_a_blocked_reply_has_no_chips():
    out = router.answer("price?", _Model("It is $12,345.\nNext questions: Do you offer financing?"))
    assert out["blocked"] and "follow_ups" not in out


def test_questions_that_ask_the_customer_are_dropped():
    asks_customer = ["What shape (round, rectangular, square) do you prefer?", "Do you need a matching bench or chairs?",
                     "Would you like a table with a leaf for extra seating?", "What size dining table do you need?",
                     "Do you prefer a specific material or finish?", "What's your budget?", "Are you looking for a sectional?",
                     "How many people do you want to seat?", "What color would you like?"]
    from_customer = ["Do you have round dining tables?", "Is there a matching bench?", "Do you offer financing?",
                     "What are your store hours?", "Do you deliver to Memphis?", "Would this fit a small room?",
                     "Do any tables have an extension leaf?", "What is your return policy?"]
    for q in asks_customer:
        assert split_follow_ups(f"Answer.\nNext questions: {q}")[1] == [], q
    for q in from_customer:
        assert split_follow_ups(f"Answer.\nNext questions: {q}")[1] == [q], q


def test_the_rule_says_whose_voice_the_chips_are_in():
    assert "never ask the customer" in FOLLOW_UP_RULE
