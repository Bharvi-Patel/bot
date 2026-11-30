"""Source links: the page name leaves the sentence and the page the answer used is linked under the reply."""
from bot.ringg_prompt import ringg_prompt
from bot.sources import SOURCE_RULE, sources_for_reply, strip_source_mentions, unlink_sources

RETURNS = {"title": "Terms and Conditions", "heading": "Terms and Conditions > Returns & Exchanges",
           "page": "/terms-and-conditions",
           "content": "Returns & Exchanges Accessories may be exchanged within seven days of purchase. In such cases, store "
                      "credit or a replacement item will be offered. All other purchases are considered final and "
                      "non-refundable. Any exceptions to these policies must be approved by store management."}
FINANCING = {"title": "Financing", "heading": "Financing > Questions about financing.", "page": "/financing",
             "content": "Snap Finance and Koalafi welcome all credit types, including customers with no credit history."}
REPLY = ("I'm sorry you received the wrong size. Only accessories can be exchanged within seven days of purchase for store "
         "credit or a replacement item; all other purchases are final and non-refundable unless store management approves an exception.")


def test_the_page_the_reply_used_is_linked_with_its_section_name():
    results = [{"found": True, "chunks": [FINANCING, RETURNS]}]
    assert sources_for_reply(REPLY, results) == [{"label": "Returns & Exchanges", "url": "/terms-and-conditions"}]


def test_no_link_without_a_policy_result_or_for_an_unrelated_page():
    assert sources_for_reply(REPLY, []) == []
    assert sources_for_reply(REPLY, [{"found": False, "chunks": [RETURNS]}]) == []
    assert sources_for_reply("We are open 9 to 7.", [{"found": True, "chunks": [RETURNS]}]) == []
    bad = dict(RETURNS, page="//evil.example/x")
    assert sources_for_reply(REPLY, [{"found": True, "chunks": [bad]}]) == []


def test_according_to_our_page_lead_ins_are_removed():
    assert strip_source_mentions(
        "I'm sorry. According to our Terms and Conditions – Returns & Exchanges page, only accessories can be exchanged."
    ) == "I'm sorry. Only accessories can be exchanged."
    assert strip_source_mentions("According to the **Deposits & Fees** page, a 30% fee applies.") == "A 30% fee applies."
    assert strip_source_mentions("We are open 9 to 7.") == "We are open 9 to 7."


def test_a_markdown_link_to_a_linked_source_keeps_only_its_text():
    out = unlink_sources("See [our terms](/terms-and-conditions).", [{"label": "x", "url": "/terms-and-conditions"}])
    assert out == "See our terms."


def test_the_rule_is_chat_only():
    assert "Do not name the page" in SOURCE_RULE
    assert "Policy sources" not in ringg_prompt(channel="voice", vertical="furniture")


def test_see_also_mentions_of_the_page_are_removed_but_other_brackets_stay():
    assert strip_source_mentions(
        "Floor-model items are sold as-is. (See **Terms and Conditions > Protection Plan & Floor Models**.)\n\nAnything else?"
    ) == "Floor-model items are sold as-is.\n\nAnything else?"
    assert strip_source_mentions("Accessories can be exchanged within seven days. See our Returns & Exchanges page for details.") \
        == "Accessories can be exchanged within seven days."
    assert strip_source_mentions("Our hours are 9 to 7 (Monday to Saturday).") == "Our hours are 9 to 7 (Monday to Saturday)."
