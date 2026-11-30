"""Shoppers' words vs the catalog's words: tried only when the customer's own word finds nothing."""
from bot.synonyms import alternatives
from bot.tools.list_categories import list_categories


class Client:
    def categories(self):
        return [{"category_id": 1, "slug": "rugs-and-decor", "name": "Rugs and Decor", "children": [
                    {"category_id": 2, "slug": "pillows-accent-pillows", "name": "Accent Pillows"}]},
                {"category_id": 3, "slug": "living-room-sofas", "name": "Sofas", "children": []}]


def test_alternatives_handle_plurals_and_unknown_words():
    assert alternatives("Cushions")[0] == "pillow" and alternatives("couches") == alternatives("couch")
    assert alternatives("sofa") == ()


def test_a_shopper_word_finds_the_catalog_category_and_says_so():
    r = list_categories({"keyword": "cushions"}, client=Client())
    assert r["matched_instead"] == "pillow" and r["matches"][0]["slug"] == "pillows-accent-pillows"
    assert "Do not say we don't carry cushions" in r["note"]


def test_the_customer_s_own_word_wins_when_it_matches():
    r = list_categories({"keyword": "sofa"}, client=Client())
    assert "matched_instead" not in r and r["matches"][0]["slug"] == "living-room-sofas"


def test_no_synonym_and_no_match_still_says_so():
    r = list_categories({"keyword": "trampoline"}, client=Client())
    assert r["matches"] == [] and "No category title" in r["note"]
