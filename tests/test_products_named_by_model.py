"""Stores that name products by model only ("ROYAL ULTRA PLUSH 12\" HYBRID") and say the type only in a tag.

The type check must still keep a loosely tagged base out of a mattress list, but it must not tell the model "we don't
carry mattresses" when the store plainly does: it sends the model to recommend_products instead."""
from bot.tools.search_products import _tagged_as, search_products
from tests.api_fakes import CatalogClient, item


def tagged(sku, name, tags, price=499.0):
    return {**item(sku, name, price), "tags": tags}


MATTRESSES = [
    tagged("R1", 'ROYAL ULTRA PLUSH 12" HYBRID', "Happy Home,mattress,sleep,bed mattress,queen size"),
    tagged("P1", 'PRESIDENT - 14" Hybrid', "Happy Home,mattress,sleep,bed mattress,king size"),
    tagged("B1", "Platform Base", "Happy Home,mattress,sleep,bed mattress"),
]


class TagSearchClient(CatalogClient):
    """The real store's search also matches tags, so a "mattress" search returns products whose names lack the word."""

    def search_products(self, query, page=1, **filters):
        self.calls.append(("search", query, page))
        self.filters.append(filters)
        hits = [p for p in self.products if query.split()[0].lower() in (p["name"] + " " + p["tags"]).lower()]
        return self._page(hits, page)


def test_an_exact_type_tag_counts_but_a_longer_tag_does_not():
    assert _tagged_as(MATTRESSES[0], ["mattress"]) is True
    assert _tagged_as(MATTRESSES[0], ["mattresses"]) is True
    assert _tagged_as({"tags": "euro pillow top, foam cushions"}, ["cushion"]) is False
    assert _tagged_as({"tags": ""}, ["mattress"]) is False


def test_tagged_products_never_produce_a_we_do_not_carry_it_note():
    r = search_products({"keyword": "mattress"}, client=TagSearchClient(MATTRESSES))
    assert r["count"] == 0                                      # still not listed as mattresses from a tag alone
    assert "not_this_type" not in r
    assert "don't seem to carry" not in r.get("note", "")
    assert "recommend_products" in r["named_by_model_note"] and "Do NOT tell the customer we don't carry" in r["named_by_model_note"]


def test_a_keyword_inside_a_category_reports_the_tagged_products_it_left_out():
    client = TagSearchClient(by_category={"mattresses": MATTRESSES + [tagged("F1", "Nabila Queen Futon Mattress", "futon")]})
    r = search_products({"category_slug": "mattresses", "keyword": "mattress"}, client=client)
    assert [p["name"] for p in r["products"]] == ["Nabila Queen Futon Mattress"]
    assert r["named_by_model_note"].startswith("3 more product(s) are tagged mattress")


def test_a_real_not_the_type_result_still_says_so():
    bench = tagged("E1", "Elnath", "dining bench, foam cushions")
    r = search_products({"keyword": "cushion"}, client=TagSearchClient([bench]))
    assert r["not_this_type"] == 1 and "don't seem to carry" in r["note"] and "named_by_model_note" not in r


def test_a_need_in_the_keyword_points_to_the_type_word_or_recommend_products():
    r = search_products({"keyword": "mattress back pain"}, client=CatalogClient([]))
    assert r["count"] == 0
    assert "only the product type" in r["note"] and "recommend_products" in r["note"]
