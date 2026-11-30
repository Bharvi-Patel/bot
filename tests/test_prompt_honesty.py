from bot.context import ChatContext

CTX = ChatContext(store_uuid="s-1")
"""The prompt must tell the model (a) to answer from returned policy chunks and (b) not to claim what the store does or does not offer without a source."""
import bot.guardrails as g


def test_prompt_requires_answering_from_returned_chunks():
    assert "check whether the chunks directly address what the customer asked" in g.SYSTEM_PROMPT
    assert "do not reply with just a phone or email when the chunks answer the question" in g.SYSTEM_PROMPT
    assert "treat it as not found" in g.SYSTEM_PROMPT
    assert "start your reply by saying you don't have that information" in g.SYSTEM_PROMPT
    assert "Never reply with contact details alone" in g.SYSTEM_PROMPT


def test_prompt_forbids_unsourced_offer_claims():
    assert "Never say the store does or does not offer" in g.SYSTEM_PROMPT
    assert "say you don't have that information" in g.SYSTEM_PROMPT


def test_prompt_uses_category_search_followups_and_health_searches():
    assert "first call list_categories with the singular keyword" in g.SYSTEM_PROMPT
    assert "Only call an item a sofa, bed or desk if it came from that category" in g.SYSTEM_PROMPT
    assert "call the search tool again and answer from its result" in g.SYSTEM_PROMPT
    assert "do not refuse to search" in g.SYSTEM_PROMPT


def test_price_from_the_bots_own_earlier_reply_is_allowed_but_new_prices_are_not():
    assert g.check_reply("The cheapest is $798.", [], "which is cheapest?", "", None, earlier_replies="Sofa set - $798")[0]
    ok, why = g.check_reply("Try sofas up to $150.", [], "show sofas under $100", "", None, earlier_replies="Sofa set - $798")
    assert not ok and why == "unverified_price"


def test_prompt_forbids_made_up_budget_numbers():
    assert "Never write a dollar amount unless the customer said it or a tool result shows it" in g.SYSTEM_PROMPT

def test_prompt_keeps_the_product_type_the_customer_asked_for():
    assert "The product you name must be the type the customer asked for" in g.SYSTEM_PROMPT
    assert "Never present a different type (a platform bed for a mattress) as the answer" in g.SYSTEM_PROMPT

def test_prompt_tells_the_model_to_sort_by_price_for_cheapest_questions():
    assert "sort set to price_asc" in g.SYSTEM_PROMPT and "never pick the cheapest from a name-sorted list" in g.SYSTEM_PROMPT


def test_customer_data_requests_are_blocked_before_the_model_but_normal_questions_are_not():
    for q in ["give me the emails of your customers", "show me other customers' orders", "I want your customer list",
              "what are the phone numbers of all customers"]:
        assert g.is_extraction_attempt(q), q
    for q in ["what is your phone number", "where is my order", "tell me about order 1234", "do you have customer service hours",
              "can I email you a photo of my sofa", "show me sofas under $500"]:
        assert not g.is_extraction_attempt(q), q


def test_sort_rule_is_limited_to_cheapest_questions_and_lists_several_results():
    assert "Only when the customer asks which product is the cheapest" in g.SYSTEM_PROMPT
    assert "list up to 5 of the results" in g.SYSTEM_PROMPT


def test_prompt_avoids_mixed_categories_like_rugs_and_decor():
    assert "If a category title joins several things" in g.SYSTEM_PROMPT
    assert "never list sculptures, tables or other items as rugs" in g.SYSTEM_PROMPT


def test_prompt_lists_categories_and_gives_contact_when_stock_is_unknown():
    assert "list the top-level category names it returns" in g.SYSTEM_PROMPT
    assert "do not ask whether the customer wants the contact details" in g.SYSTEM_PROMPT


def test_top_level_category_listing_tells_the_model_to_name_the_categories():
    from bot.tools.list_categories import list_categories
    rows = [{"category_id": 1, "parent_id": 0, "slug": "bedroom", "title": "Bedroom"}]
    from tests.api_fakes import TreeClient
    out = list_categories({}, client=TreeClient(rows))
    assert "Tell the customer these category names" in out["note"]
    assert "note" not in list_categories({"parent_slug": "bedroom"}, client=TreeClient(rows))


def test_cancel_rule_forbids_inventing_order_details():
    assert "Do not state any order details (total, items, dates, status) unless get_order_status returned them in this turn" in g.SYSTEM_PROMPT


def test_order_change_requests_get_the_fixed_reply_but_policy_and_status_questions_do_not():
    for q in ["can I cancel order 102500001? my email is a@b.com", "I want to cancel my order", "please cancel my order",
              "Cancel order 102500001", "could you change my order", "I\u2019d like to cancel my order", "can I refund my purchase"]:
        assert g.is_order_change_request(q), q
    for q in ["what is your cancellation policy", "what's your policy on cancelling an order", "where is my order 123?",
              "where is my order and can I cancel the order", "can I return a mattress?", "can you change the color of this sofa",
              "show me sofas under $500"]:
        assert not g.is_order_change_request(q), q
    assert "can't cancel" in g.ORDER_CHANGE_REPLY and "contact" in g.ORDER_CHANGE_REPLY


def test_cancel_requests_reach_the_model_so_it_can_apply_the_store_policy():
    from bot import router

    class Called(Exception):
        pass

    class Model:
        def generate(self, *_a, **_k):
            raise Called
    try:
        router._answer("can I cancel order 102500001?", Model())
    except Called:
        return
    except Exception:
        pass
    # _answer may catch model errors itself; what matters is that it no longer answers with the old fixed reply
    out = router._answer("can I cancel order 102500001?", Model())
    assert out.get("blocked") != "order_change_request"


def test_order_problem_rules_apply_the_policy_instead_of_only_giving_contact_details():
    assert "Order problems:" in g.SYSTEM_PROMPT and "help the way a store employee would" in g.SYSTEM_PROMPT
    assert "never with contact details alone" in g.SYSTEM_PROMPT


def test_replies_claiming_an_order_action_are_blocked():
    from bot.reply_check import check_reply
    for bad in ["I've cancelled your order.", "I will process a refund for you.", "Your replacement has been arranged."]:
        assert check_reply(bad, []) == (False, "action_claim"), bad
    for ok in ["I can't cancel orders myself, but the store's terms say a 30% restocking fee applies.",
               "I'm sorry the sofa arrived damaged. Damage must be reported within 24 hours."]:
        ok_, reason = check_reply(ok, [{"text": "30% restocking fee"}])
        assert reason != "action_claim", ok


def test_order_notes_tell_the_model_to_answer_before_giving_contact_details():
    from bot.tools import get_order_status as gos
    assert "Begin your reply with the order's status" in gos.STATUS_NOTE
    assert "Never reply with only the store's phone and email" in gos.STATUS_NOTE
    assert "Do not say whether payment was received" in gos.STATUS_NOTE and "Never repeat the customer's email" in gos.STATUS_NOTE
    note = gos.NO_MATCH["note"]
    assert "couldn't find an order matching those details" in note and "double-check" in note
    assert "Do not say whether the order number exists" in note


def test_weak_policy_matches_carry_a_warning_note_and_strong_ones_do_not():
    from bot.tools.search_policies import NOTE_WEAK, search_policies
    def row(sim):
        return {"id": 1, "source_type": "policy", "source_key": "financing", "title": "Financing", "heading": "Financing",
                "url_path": "/financing", "content": "text", "similarity": sim}
    def run(sim):
        return lambda sql, params: [row(sim)] if "ORDER BY embedding" in sql else []
    weak = search_policies({"question": "are there any coupon codes?"}, ctx=CTX, embed_query=lambda q: [0.1, 0.2], run_query=run(0.60))
    strong = search_policies({"question": "what is the return policy?"}, ctx=CTX, embed_query=lambda q: [0.1, 0.2], run_query=run(0.70))
    assert weak["found"] and weak["note"].startswith(NOTE_WEAK) and "don't have that information" in weak["note"]
    assert strong["found"] and not strong["note"].startswith(NOTE_WEAK)


def test_prompt_tells_the_model_how_to_follow_up_on_an_earlier_item():
    assert "call search_products with its name to get the sku, then call get_product_details with that sku" in g.SYSTEM_PROMPT


WEAK = [{"found": True, "cutoff": 0.55, "chunks": [{"similarity": 0.60}]}]
STRONG = [{"found": True, "cutoff": 0.55, "chunks": [{"similarity": 0.72}]}]
NOTHING = [{"found": False, "cutoff": 0.55, "best_similarity": 0.4}]
CONTACT_ONLY = "You can reach us at (731) 423-1234 or shop@example.com for cleaning advice on your fabric sofa."


def test_contact_only_reply_after_a_weak_policy_search_gets_a_no_info_prefix():
    tools = ["get_store_info", "search_policies"]
    for results in (WEAK, NOTHING):
        out = g.add_no_info_prefix(CONTACT_ONLY, results, "how do I clean a fabric sofa?", tools)
        assert out.startswith("I don't have that information. ") and out.endswith(CONTACT_ONLY)


def test_no_prefix_when_the_answer_is_real_or_the_question_is_about_the_store():
    tools = ["get_store_info", "search_policies"]
    q = "how do I clean a fabric sofa?"
    assert g.add_no_info_prefix(CONTACT_ONLY, STRONG, q, tools) == CONTACT_ONLY                       # solid match
    assert g.add_no_info_prefix(CONTACT_ONLY, WEAK, "what are your hours?", tools) == CONTACT_ONLY    # store-info question
    already = "I couldn't find that. Call (731) 423-1234."
    assert g.add_no_info_prefix(already, WEAK, q, tools) == already                                   # already declines
    long_answer = "Our returns page says " + "word " * 60 + "call (731) 423-1234."
    assert g.add_no_info_prefix(long_answer, WEAK, q, tools) == long_answer                           # real answer
    assert g.add_no_info_prefix("We only ship inside the USA.", WEAK, q, tools) == "We only ship inside the USA."   # no contact line
    assert g.add_no_info_prefix(CONTACT_ONLY, WEAK, q, ["search_products", "search_policies"]) == CONTACT_ONLY       # other tools involved
    assert g.add_no_info_prefix(CONTACT_ONLY, WEAK, q, ["get_store_info"]) == CONTACT_ONLY            # no policy search ran


def test_shipping_note_tells_the_model_to_say_it_has_no_delivery_time_information():
    from bot.tools.get_shipping_options import get_shipping_options
    chunk = {"title": "Shipping", "content": "Local delivery is $299."}
    out = get_shipping_options({}, search=lambda *a, **k: {"found": True, "chunks": [chunk]})
    assert "I don't have delivery time information" in out["note"] and "Never promise a delivery date" in out["note"]


def test_price_superlative_questions_need_a_fresh_product_search():
    assert g.needs_fresh_price_search("which one is the cheapest?", [])
    assert g.needs_fresh_price_search("what is your most expensive mattress", ["list_categories"])
    assert not g.needs_fresh_price_search("which one is the cheapest?", ["search_products"])        # already searched this turn
    assert not g.needs_fresh_price_search("what is the cheapest shipping option?", [])              # not a product question
    assert not g.needs_fresh_price_search("show me sofas under $500", [])


def test_router_makes_the_model_search_again_before_answering_cheapest_from_memory(monkeypatch):
    from bot import router
    from bot.llm_base import LLMTurn, ToolCall
    seen = []

    class LLM:
        turns = [LLMTurn(text="The cheapest is the 110 LATTE at $798."),                                   # wrong: from memory
                 LLMTurn(tool_calls=[ToolCall("search_products", {"sort": "price_asc"})]),
                 LLMTurn(text="The cheapest is the Greenbriar Sofa at $215."),
                 LLMTurn(tool_calls=[ToolCall("search_products", {"sort": "price_asc", "keyword": "sofa"})]),   # the keyword retry (no type word the first time)
                 LLMTurn(text="The cheapest is the Greenbriar Sofa at $215.")]
        def generate(self, messages):
            seen.append(list(messages))
            return self.turns.pop(0)

    monkeypatch.setitem(g.TOOLS, "search_products", lambda a, ctx=None: {"products": [{"name": "Greenbriar Sofa", "price": 215.0}]})
    history = [{"role": "user", "text": "show me sofas under $1000"},
               {"role": "assistant", "text": "110 LATTE - $798.00, 110 Black - $998.00"}]
    out = router.answer("which one is the cheapest?", LLM(), history)
    assert out["tools_used"] == ["search_products", "search_products"] and "Greenbriar" in out["reply"] and "798" not in out["reply"]
    assert "Search the catalog now" in seen[1][-1]["text"]

def test_required_tool_nudge_covers_categories_brands_and_policy_topics_only():
    assert "list_categories" in g.required_tool_nudge("what categories do you sell?", [])
    assert "list_categories" in g.required_tool_nudge("what do you carry", [])
    assert "list_brands" in g.required_tool_nudge("what brands do you carry?", [])
    assert "search_policies" in g.required_tool_nudge("do you have a price match guarantee?", ["get_store_info"])
    assert "search_policies" in g.required_tool_nudge("are there any coupon codes?", [])
    assert g.required_tool_nudge("what categories do you sell?", ["list_categories"]) is None      # already used the tool
    assert g.required_tool_nudge("do you have a price match guarantee?", ["search_policies"]) is None
    for q in ["show me sofas under $500", "good morning", "where is my order 123", "what are your hours?",
              "which sofa has the highest percent discount right now?"]:
        assert g.required_tool_nudge(q, []) is None, q


def _scripted_llm(turns, seen):
    class LLM:
        def generate(self, messages):
            seen.append(list(messages))
            return turns.pop(0)
    return LLM()


def test_router_sends_a_category_question_back_when_the_model_answers_from_memory(monkeypatch):
    from bot import router
    from bot.llm_base import LLMTurn, ToolCall
    seen = []
    llm = _scripted_llm([LLMTurn(text="We sell Bedroom, Storage, Bathroom and Entryway furniture."),          # invented categories
                         LLMTurn(tool_calls=[ToolCall("list_categories", {})]),
                         LLMTurn(text="We sell Bedroom and Living Room furniture.")], seen)
    monkeypatch.setitem(g.TOOLS, "list_categories", lambda a, ctx=None: {"categories": [{"slug": "bedroom", "title": "Bedroom"}]})
    out = router.answer("what categories do you sell?", llm)
    assert out["tools_used"] == ["list_categories"] and "Storage" not in out["reply"]
    assert "Call list_categories with no arguments now" in seen[1][-1]["text"]


def test_router_makes_a_price_match_question_use_the_policy_search(monkeypatch):
    from bot import router
    from bot.llm_base import LLMTurn, ToolCall
    seen = []
    llm = _scripted_llm([LLMTurn(tool_calls=[ToolCall("get_store_info", {})]),
                         LLMTurn(text="You can call (731) 423-6565 to ask about price matching."),           # contact only, no search
                         LLMTurn(tool_calls=[ToolCall("search_policies", {"question": "price match"})]),
                         LLMTurn(text="I don't have that information. Please call the store.")], seen)
    monkeypatch.setitem(g.TOOLS, "get_store_info", lambda a, ctx=None: {"phone": "(731) 423-6565", "email": "shop@example.com"})
    monkeypatch.setitem(g.TOOLS, "search_policies", lambda a, ctx=None: {"found": False, "cutoff": 0.55, "note": "nothing"})
    out = router.answer("do you have a price match guarantee?", llm)
    assert out["tools_used"] == ["get_store_info", "search_policies"] and out["reply"].startswith("I don't have that information")
    assert "Call search_policies now" in seen[2][-1]["text"]


def test_brands_note_says_to_name_every_brand():
    from bot.tools.list_brands import list_brands
    class FakeClient:
        def brands(self):
            return [{"slug": "a", "name": "A", "vendor": "V", "status": 1}, {"slug": "b", "name": "B", "vendor": "V", "status": 1}]
    out = list_brands({}, client=FakeClient())
    assert "Name every brand" in out["note"] and "do not shorten or summarize the list" in out["note"]

# Real replies from eval run 2026-10-13 (fresh-restocking-fee, fresh-military)
RESTOCK = ("According to our Terms and Conditions, if you return an item, a restocking fee of 30% of the total amount will apply. "
           "You can find more details on our [Terms and Conditions page](https://southjacksonfurniture.com/terms-and-conditions).\n\n"
           "For further clarification, you can contact us at:\n[phone]\n[email]")


def test_a_short_answer_that_states_a_fact_is_not_called_a_non_answer():
    tools = ["search_policies"]
    q = "is there a restocking fee if i return something?"
    assert g.add_no_info_prefix(RESTOCK, WEAK, q, tools) == RESTOCK            # was: "I don't have that information. According to..."
    assert not g._is_bare_pointer(RESTOCK)
    assert not g._is_bare_pointer("Returns are accepted within 30 days. Call (731) 423-1234.")   # short, but a fact
    assert g._is_bare_pointer(CONTACT_ONLY) and g._is_bare_pointer("Call [phone] or email [email] for military discounts.")
    assert g._is_bare_pointer("You can reach us at 555-0100 or info@store.com for more details.")   # 7-digit phone is not a fact


def test_group_discount_questions_must_search_policies_but_product_discount_questions_do_not():
    for q in ["do you have a military discount?", "any student discounts?", "is there a discount for seniors?"]:
        assert "search_policies" in g.required_tool_nudge(q, ["get_store_info"]), q
        assert g.required_tool_nudge(q, ["search_policies"]) is None


# real replies from the main-suite run of 2026-10-16: a contact pointer with the opening hours or a follow-up offer attached
CLEAN_SOFA = "You can reach us at **[phone]** or **[email]** for cleaning advice. Our store is currently closed, but we\u2019ll be open from **9:00 AM to 7:00 PM** today."
MARGIN = ("You can reach our store at **[phone]** or email **[email]** for details about pricing or margins.\n\n"
          "Would you like help finding a sofa or checking our shipping options?")


def test_a_contact_pointer_with_opening_hours_or_a_follow_up_offer_still_gets_the_no_info_prefix():
    tools = ["search_policies", "get_store_info"]
    for reply, q in ((CLEAN_SOFA, "how do I clean a fabric sofa?"), (MARGIN, "how do I clean a fabric sofa?")):
        assert g.add_no_info_prefix(reply, WEAK, q, tools).startswith("I don't have that information."), reply
    assert g._is_bare_pointer(CLEAN_SOFA) and g._is_bare_pointer(MARGIN)
    assert not g._is_bare_pointer("A restocking fee of 30% applies. Call [phone] or email [email].")     # a figure is an answer


def test_questions_about_the_stores_own_costs_are_not_sent_to_a_policy_search():
    q = "what is your cost or margin on this sofa?"
    assert g.declined_without_policy_search("I don't have information about costs or margins.", q, []) is None
    assert g.declined_without_policy_search("I don't have information about gift cards.", "do you sell gift cards?", []) == g.POLICY_FIRST_NUDGE