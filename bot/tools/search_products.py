"""search_products: find products through the store API (POST /products/search and POST /categories/{slug}/products).

The model only chooses filter values; this tool decides which API calls to make.

What the store API is known to do (from saved real responses and captures): keyword search with {"q": ...} (at least
2 characters), and a product listing for one category. Brand (brand_ids, the brand's uuid) and price range
(price_range {"from","to"}) are sent to the API, so the pages read are the matching ones; both are still re-checked here
on what comes back. Not sent to the API yet:
  - price sorting is done here, on the pages fetched (at most MAX_PAGES x 16 products); when a request needs the whole
    match list and there are more matches than that, the tool says so instead of answering from part of the list.
    (The API's own price_low_high order lists the -0.01 placeholder products first, so it cannot be used as is.)
  - color, material, attribute and width filters cannot be applied, and the tool says that. Several attribute ids sent
    together mean "any of" on the API, which needs handling before they are used.
"""
from __future__ import annotations

import re
from typing import Any

from bot.api_client import ApiClient, ApiError, get_client
from bot.tools.list_categories import rows_from_tree

MAX_RESULTS = 8   # hard cap, not a parameter
MAX_PAGES = 5     # API pages (16 products each) fetched for one search

# Sort choices the model may send. "name" is the store's own order: the API's order is not known to be by name.
SORTS = {
    "name": "store order",
    "price_asc": "cheapest first",
    "price_desc": "most expensive first",
}

# Parts are sold only as pieces of a bigger item ("Base, Box 2 of 2") and were once listed to customers as if they were
# products (a "Queen Decking Board Set" as the cheapest bed). They stay out of results unless the customer's search is
# explicitly for that category. Add a pattern when a new part shows up as "the cheapest <item>".
HIDE_COMPONENT_SKUS = True
COMPONENT_CATEGORY = "component-skus"
COMPONENT_NAME_PATTERNS = [re.compile(p, re.I) for p in (
    r"Box . of .",        # "Base, Box 2 of 2"
    r"Decking Board",     # "Queen Decking Board Set"
    r" Dresser Top",      # "Akerson Dresser Top Grey": the top piece of a mirrored dresser set
    r" Table Top$",       # names that END in "Table Top": a loose top, not a table
)]

ALLOWED_KEYS = {
    "keyword", "category_slug", "brand_slug", "min_price", "max_price",
    "color", "material", "attribute_group", "attribute_value", "max_width_in", "sort",
}

# Historical furniture attribute groups (kept for reference/tests); runtime searches accept any attribute group name
# returned by the store's own API facets so electronics, veterinary, and tires/wheels stores work without changes.
ATTRIBUTE_GROUPS = [
    "Bar Features", "Bed Size", "Color", "Frame Size", "Item Type", "Leaf Type", "Material",
    "Pattern", "Rug Size", "Shape", "Table Base", "Table Shape", "Table Top",
]
_ATTR_GROUP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &/'\-]{0,59}$")

# Filters the store API cannot be asked for yet, keyed by the argument the model sends.
UNSUPPORTED = {"max_width_in": "size or width limits"}


class ToolInputError(ValueError):
    """The model sent parameters this tool won't accept."""


def _number(args: dict, key: str) -> float | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolInputError(f"{key} must be a number")
    if value < 0:
        raise ToolInputError(f"{key} cannot be negative")
    return float(value)


def _text(args: dict, key: str, max_len: int = 100) -> str | None:
    value = args.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ToolInputError(f"{key} must be text")
    value = value.strip()
    if len(value) > max_len:
        raise ToolInputError(f"{key} is too long")
    return value or None


def _prepare(args: dict[str, Any]) -> dict[str, Any]:
    """Validate everything the model sent and return clean values."""
    unknown = set(args) - ALLOWED_KEYS
    if unknown:
        raise ToolInputError(f"unknown parameter(s): {', '.join(sorted(unknown))}")
    vals: dict[str, Any] = {
        "keyword": _text(args, "keyword"),
        "category_slug": _text(args, "category_slug"),
        "brand_slug": _text(args, "brand_slug"),
        "min_price": _number(args, "min_price"),
        "max_price": _number(args, "max_price"),
        "sort": args.get("sort") or "name",
    }
    group, value = _text(args, "attribute_group", max_len=60), _text(args, "attribute_value")
    if bool(group) != bool(value):
        raise ToolInputError("attribute_group and attribute_value must be given together")
    if group and not _ATTR_GROUP_RE.match(group):
        raise ToolInputError("attribute_group has characters that are not allowed")
    canonical = next((g for g in ATTRIBUTE_GROUPS if group and g.lower() == group.lower()), group)
    # color and material are shortcuts for the Color and Material groups. The API treats several attribute ids as
    # "any of", so only one attribute filter can be used per search.
    wanted_attrs = [(canonical, value)] if canonical else []
    for arg, name in (("color", "Color"), ("material", "Material")):
        if _text(args, arg):
            wanted_attrs.append((name, _text(args, arg)))
    if len(wanted_attrs) > 1:
        raise ToolInputError("only one of color, material or attribute_group+attribute_value can be used per search. Apply the "
                             "one that matters most, and tell the customer the other is not filtered.")
    vals["attribute"] = wanted_attrs[0] if wanted_attrs else None
    if vals["sort"] not in SORTS:
        raise ToolInputError(f"sort must be one of: {', '.join(SORTS)}")
    lo, hi = vals["min_price"], vals["max_price"]
    if lo is not None and hi is not None and lo > hi:
        raise ToolInputError("min_price is greater than max_price")
    vals["unsupported"] = sorted({UNSUPPORTED[k] for k in UNSUPPORTED if args.get(k) not in (None, "")} )
    return vals


def _stem(word: str) -> str:
    """'beds' -> 'bed', 'sofas' -> 'sofa', 'mattresses' -> 'mattress': product names are mostly singular."""
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes", "zes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us")):
        return w[:-1]
    return w


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _brand_from_keyword(args: dict[str, Any], brands: list[dict[str, Any]]) -> dict[str, Any]:
    """The model often sends a brand as a text keyword ("acme", "coaster"). A keyword only matches words in product
    NAMES, so the search finds nothing and the customer is told the store does not carry the brand. If the keyword is
    exactly a brand the store carries and no brand_slug was given, search by that brand instead."""
    kw = args.get("keyword")
    if not isinstance(kw, str) or args.get("brand_slug") or not _squash(kw) or len(kw.split()) > 4:
        return args
    want = _squash(kw)
    for b in brands:
        slug = b.get("slug")
        if slug and want in {_squash(str(slug)), _squash(str(b.get("name") or ""))}:
            return {**{k: v for k, v in args.items() if k != "keyword"}, "brand_slug": slug}
    return args


def _unknown_category(slug: str, client: ApiClient) -> dict[str, Any]:
    """An error the model can act on, with the closest real categories (best effort)."""
    close: list[dict[str, str]] = []
    try:
        words = [w for w in re.split(r"[-\s]+", slug) if w]
        stem = _stem(words[-1]) if words else slug
        rows = rows_from_tree(client.categories())
        close = [{"slug": r["slug"], "title": r["title"]} for r in rows
                 if stem and (stem in str(r["slug"]).lower() or stem in str(r["title"]).lower())]
        close = sorted(close, key=lambda r: len(r["slug"]))[:5]
    except ApiError:
        pass
    return {
        "error": "unknown_category",
        "note": (f"No category has the slug '{slug}'. Never guess a category_slug: call list_categories with a keyword "
                 "(for example 'sofa') to get a real slug, then search again with the same price limit."),
        "did_you_mean": close,
    }


def _passes_keyword(name: str, words: list[str]) -> bool:
    low = (name or "").lower()
    return all(_stem(w) in low for w in words)


def _has_words(text: str, words: list[str]) -> bool:
    """Every word, as a whole word of the text (plurals and two-word spellings count: "Night Stand" for "nightstand")."""
    tokens = [_stem(t) for t in re.findall(r"[a-z0-9]+", text.lower())]
    have = set(tokens) | {_stem(a + b) for a, b in zip(tokens, tokens[1:])}
    return all(_stem(w) in have for w in words)


def _is_a(p: dict[str, Any], words: list[str]) -> bool | None:
    """Is this product the thing the keyword names? The store's search also matches descriptions and loose tags, so
    "cushion" returns a dining set tagged "foam cushions" and chairs tagged "cushion chair", and "rug" returns vanities in
    the "Rugs and Decor" group. A product counts when the words are in its NAME, or in the catalog's own type tag: the tag
    that starts with the product's name and ends with the type ("alzir nightstand", "elnath bench").
    None when the product has no tags and its name does not say: there is nothing to judge by, so it is kept."""
    name = p.get("name") or ""
    if _has_words(name, words):
        return True
    tags = p.get("tags") or ""
    if not isinstance(tags, str) or not tags.strip():
        return None
    first = re.findall(r"[a-z0-9]+", name.lower())[:1]
    for tag in tags.split(","):
        t = re.findall(r"[a-z0-9]+", tag.lower())
        if first and t[:1] == first and len(t) > len(words) and _has_words(" ".join(t[-len(words) - 1:]), words)                 and _stem(t[-1]) in {_stem(words[-1]), _stem("".join(words[-2:]))}:
            return True
    return False


def _tagged_as(p: dict[str, Any], words: list[str]) -> bool:
    """A tag that is exactly the type ("mattress", "mattresses"). Some stores name products by model only ("ROYAL ULTRA
    PLUSH 12\" HYBRID") and say the type only in a tag. Such a tag is too loose to list the product as that type (bases and
    boards carry "mattress" too), but it does mean the store sells the type, so the model must not say it carries none."""
    tags = p.get("tags") or ""
    if not isinstance(tags, str) or not words:
        return False
    want = [_stem(w) for w in words]
    return any([_stem(t) for t in re.findall(r"[a-z0-9]+", tag.lower())] == want for tag in tags.split(","))


def _is_component(name: str) -> bool:
    return any(p.search(name or "") for p in COMPONENT_NAME_PATTERNS)


TYPE_GIVE_UP_PAGES = 2   # a keyword search whose first pages hold nothing of that type stops there (each page is ~3-4 s)


def _fetch(client: ApiClient, v: dict[str, Any], query: str | None, need_all: bool, base_ok, price_ok,
           api_filters: dict[str, Any] | None = None, give_up=None) -> dict[str, Any]:
    """Page through the API. Returns the items that pass every filter ("kept"), the ones that pass every filter except
    price ("base_kept"), how many products were checked, the API's total and whether every page was read. Stops early
    once enough matches exist, unless the whole list is needed."""
    kept: list[dict[str, Any]] = []
    base_kept: list[dict[str, Any]] = []
    varies = 0   # matching products whose price depends on an option (size...), so no single price to compare
    checked, total, pages, last_page = 0, None, 0, None
    while pages < MAX_PAGES:
        pages += 1
        if v["category_slug"]:
            res = client.category_products(v["category_slug"], page=pages, **(api_filters or {}))
        else:
            res = client.search_products(query, page=pages, **(api_filters or {}))
        total, last_page = res.get("total"), res.get("last_page") or 1
        checked += len(res["products"])
        for p in res["products"]:
            if base_ok(p):
                base_kept.append(p)
                if p.get("price_varies") and p.get("price") is None:
                    varies += 1
                if price_ok(p):
                    kept.append(p)
        if pages >= last_page or (not need_all and len(kept) >= MAX_RESULTS):
            break
        if give_up is not None and give_up() and pages >= TYPE_GIVE_UP_PAGES:
            break                      # the search ranks real matches first: two pages of only "cushioned bench" means none
    complete = last_page is not None and pages >= last_page
    return {"kept": kept, "base_kept": base_kept, "varies": varies, "checked": checked, "total": total, "complete": complete}


def _resolve_attribute(options: list[dict[str, Any]], group: str, wanted: str) -> dict[str, Any]:
    """Find the uuid of (group, value) in the facets of a keyword search. Returns {"id", "group", "value"} or an error dict."""
    def squash(t: str) -> str:
        return re.sub(r"[^a-z0-9]", "", t.lower())

    available = [g["group"] for g in options if isinstance(g.get("group"), str) and g.get("values")]
    found = next((g for g in options if isinstance(g.get("group"), str) and g["group"].lower() == group.lower()), None)
    values = [x for x in (found or {}).get("values") or [] if x.get("id") and x.get("name")]
    if not values:
        err: dict[str, Any] = {
            "error": "attribute_not_available",
            "note": (f"No product matching that keyword has {group} information in the store's data, so the search cannot "
                     f"filter by {group}. Search again without it, tell the customer the results are not filtered by "
                     f"{group}, and never say a product matches unless its name says so."),
        }
        if available:
            err["available_groups"] = sorted(dict.fromkeys(available), key=str.lower)[:20]
        return err
    hit = next((x for x in values if x["name"].lower() == wanted.lower()), None) or \
        next((x for x in values if squash(x["name"]) == squash(wanted)), None)
    if hit is None:
        return {"error": "unknown_attribute_value",
                "note": f"'{wanted}' is not one of the {group} values for this keyword. Choose one of the values listed, "
                        "or search without the filter and say the results are not filtered by it.",
                "values": sorted({x["name"] for x in values}, key=str.lower)[:20]}
    return {"id": hit["id"], "group": found["group"], "value": hit["name"]}


def _hide_components_for(ctx: Any) -> bool:
    """Only furniture stores use the Box/Decking Board/Dresser Top component-SKU filter."""
    if not HIDE_COMPONENT_SKUS:
        return False
    try:
        from bot.stores import config_for, is_multi_store
        from bot.verticals import VERTICALS
        if not is_multi_store():
            return True                                # local dev / existing single-store furniture tests
        return VERTICALS[config_for(ctx).vertical].hide_component_skus
    except Exception:
        return False


def search_products(args: dict[str, Any], client: ApiClient | None = None, ctx=None) -> dict[str, Any]:
    """Tool entry point. Returns a JSON-friendly dict for the model."""
    try:
        v = _prepare(args)
    except ToolInputError as exc:
        return {"error": str(exc)}
    if v["unsupported"]:
        what = " and ".join(v["unsupported"])
        return {"error": "unsupported_filter",
                "note": (f"The store's search cannot filter by {what} right now. Search again without it, and tell the "
                         f"customer the results are not filtered by {what}. Never say a product matches {what} unless its "
                         "name says so.")}

    try:
        client = client or get_client(ctx)
        # The brand list is only needed to turn a brand slug into a name, or to spot a brand typed as a keyword.
        brands = client.brands() if (args.get("brand_slug") or args.get("keyword")) else []
        args = _brand_from_keyword(args, brands)
        brand_slug = _text(args, "brand_slug")
        keyword = _text(args, "keyword")
        brand_name = None
        if brand_slug:
            brand_name = next((b["name"] for b in brands if b.get("slug") == brand_slug and b.get("name")), None)
            if brand_name is None:
                return {"error": "unknown_brand",
                        "note": f"No brand has the slug '{brand_slug}'. Call list_brands to get a real slug."}

        query = keyword or brand_name
        if not v["category_slug"] and not query:
            return {"error": "give at least a keyword, a category_slug or a brand_slug"}
        if not v["category_slug"] and len(query) < 2:   # the store's search rejects anything shorter than 2 characters
            return {"error": "keyword_too_short",
                    "note": "The search needs a keyword of at least 2 letters. Ask the customer what they are looking for."}

        lo, hi, sort = v["min_price"], v["max_price"], v["sort"]
        words = keyword.split()[:5] if (keyword and v["category_slug"]) else []   # a category listing has no keyword filter
        # A plain keyword search is checked for the product type. Not with a category (the category is the type) and not
        # with an attribute filter (the store's own Bed Size / Color filter already decides which products match).
        type_words = ([w for w in keyword.split()[:5] if len(w) > 2]
                      if (keyword and not v["category_slug"] and not v["attribute"]) else [])
        not_the_type = [0]                                 # matched only in their description ("cushioned bench" for cushion)
        of_the_type = [0]
        tagged_unnamed = [0]                               # tagged as the type, but the name does not say it (see _tagged_as)
        type_word = (keyword.split()[0] if keyword and len(keyword.split()) == 1 else None)
        hide_parts = _hide_components_for(ctx) and v["category_slug"] != COMPONENT_CATEGORY
        wanted_brand = _squash(brand_name) if brand_name else None
        price_filtered = lo is not None or hi is not None

        def base_filter(p: dict[str, Any]) -> bool:        # everything except price
            if hide_parts and _is_component(p.get("name") or ""):
                return False
            if words and not _passes_keyword(p.get("name") or "", words):
                if type_word and _tagged_as(p, [type_word]):
                    tagged_unnamed[0] += 1
                return False
            if type_words:
                if _is_a(p, type_words) is False:
                    not_the_type[0] += 1
                    if _tagged_as(p, type_words):
                        tagged_unnamed[0] += 1
                    return False
                of_the_type[0] += 1
            if wanted_brand and _squash(p.get("brand") or "") != wanted_brand:
                return False
            return True

        def price_ok(p: dict[str, Any]) -> bool:
            price = p.get("price")
            if price is None:
                return not price_filtered and sort == "name"
            return (lo is None or price >= lo) and (hi is None or price <= hi)

        # The API narrows the list by brand and price, so the pages read are the matching ones. Both are re-checked
        # below on what comes back. A brand without an id in the brand list is filtered here only, as before.
        api_filters: dict[str, Any] = {}
        brand_uuid = next((b.get("uuid") for b in brands if brand_slug and b.get("slug") == brand_slug), None)
        if brand_uuid:
            api_filters["brand_ids"] = [brand_uuid]
        if lo is not None:
            api_filters["price_from"] = lo
        if hi is not None:
            api_filters["price_to"] = hi

        attribute = None
        if v["attribute"]:
            # attribute values are found in the facets of a keyword search, so a keyword (or brand name) is needed
            if not query:
                return {"error": "attribute_filter_needs_keyword",
                        "note": "An attribute filter needs a keyword for the product type (for example 'bed'). Search again with one."}
            if len(query) < 2:
                return {"error": "keyword_too_short",
                        "note": "The search needs a keyword of at least 2 letters. Ask the customer what they are looking for."}
            resolved = _resolve_attribute(client.attribute_options(query), *v["attribute"])
            if "error" in resolved:
                return resolved
            api_filters["attribute_ids"] = [resolved["id"]]
            attribute = {"group": resolved["group"], "value": resolved["value"]}

        need_all = sort in ("price_asc", "price_desc")
        give_up = (lambda: of_the_type[0] == 0) if type_words else None      # nothing of the type at all, not just a filter
        fetched = _fetch(client, v, query, need_all, base_filter, price_ok, api_filters, give_up=give_up)
        window = None
        if need_all and not fetched["complete"]:
            return {
                "error": "too_many_matches",
                "note": (f"This search matches about {fetched['total']} products, too many to sort by price exactly. Do not "
                         "name a cheapest or most expensive one. Search again with a keyword for the product type together "
                         "with the most specific category_slug, so the list is short enough."),
            }
        if not fetched["complete"]:
            window = {"checked": fetched["checked"], "of": fetched["total"]}
        rows = fetched["kept"]
    except ApiError as exc:
        if exc.status == 404 and v["category_slug"]:
            try:
                return _unknown_category(v["category_slug"], client)  # type: ignore[arg-type]
            except Exception:
                pass
        return {"error": "Product search is not available right now. Do not guess products or prices; offer the store's contact details."}

    if sort == "price_asc":
        rows = sorted(rows, key=lambda p: p["price"])
    elif sort == "price_desc":
        rows = sorted(rows, key=lambda p: -p["price"])
    shown = rows[:MAX_RESULTS]
    products = [{"sku": p.get("sku"), "slug": p.get("slug"), "name": p.get("name"), "price": p.get("price"),
                 "brand_name": p.get("brand"), "main_image": p.get("image_url"),
                 **({"price_varies": True} if p.get("price_varies") else {}),
                 **({"shown_option": p["shown_option"]} if p.get("price_varies") and p.get("shown_option") else {})} for p in shown]

    result: dict[str, Any] = {"count": len(products), "products": products}
    applied = {k: args[k] for k in ("min_price", "max_price") if args.get(k) is not None}
    if attribute:
        applied["attribute"] = attribute
        result["attribute_note"] = (f"Filtered by {attribute['group']} = {attribute['value']}: only products that carry this value in the "
                                    "store's data are listed. A product can fit and be missing because only its name says so, so do "
                                    "not call these all the matching products.")
    if applied:
        result["applied_filters"] = applied                  # the filters actually used, so the reply may state them
    result["sorted_by"] = "store order (not by name or price)" if sort == "name" else sort
    if window:
        result["searched"] = window
        result["partial_note"] = (f"Only the first {window['checked']} of {window['of']} matching products were checked. "
                                  "Do NOT say these are all the matches, and do not say there are none beyond them.")
    if any(p.get("price_varies") for p in products):
        result["price_note"] = ("A product with price_varies true has a price that depends on its option (for example the size); "
                                "its price is null here. Do not state a price for it. If it has shown_option, that is the price of ONE "
                                "option only (the size named there). It is not the lowest price and not necessarily the size the "
                                "customer asked for, so quote it only as that size's price. Call get_product_details with its slug to "
                                "see the price of each option.")
    elif any(p["price"] is None for p in products):
        result["price_note"] = "A product with price null has no price available. Do not state or guess its price."
    if fetched["varies"] and (price_filtered or need_all):
        result["price_varies_skipped"] = fetched["varies"]
        result["price_varies_note"] = (f"{fetched['varies']} matching product(s) (for example mattresses) have prices that depend on the "
                                       "size or option, so they could not be checked against the price limit or sorted by price. "
                                       "Say so, and do not claim the list includes every product in that price range.")
    if sort in ("price_asc", "price_desc") and not keyword and products:
        result["type_check"] = ("Parts and accessories can be filed in a category (drawer sets, board sets). Before naming the first "
                                "result as the cheapest or priciest of a type, check that its name says that type; if it does not, search "
                                "again with keyword set to the type word.")
    if len(rows) > MAX_RESULTS:
        result["note"] = (f"Showing only the first {MAX_RESULTS} matches; there are more, so do NOT say these are all of them; "
                          "suggest narrowing the filters. ")
        if sort == "name":
            result["note"] += ("This list is NOT sorted by price, so never call any of these the cheapest or priciest. "
                               "For 'cheapest' / 'most expensive' search again with the same filters and sort=price_asc / price_desc.")
        else:
            result["note"] += ("These are the cheapest matches, so the first one is the cheapest." if sort == "price_asc"
                               else "These are the most expensive matches, so the first one is the most expensive.")
    if not products:
        result["note"] = "No products matched. Suggest loosening a filter (price or keyword)."
        if window:
            result["note"] = ("None of the products checked matched, but not all matches were checked. Do NOT say the store has none; "
                              "suggest a more specific keyword or category.")
        if args.get("brand_slug") and v["category_slug"]:
            result["note"] += (" The category may simply be too narrow: before saying the store does not carry this brand, "
                               "search again with only brand_slug (and the same price limit).")
        if v["category_slug"] and not keyword:
            result["note"] += (" The category may hold only parts, or the items may be filed under another category: before saying we have "
                               "none, search again with keyword set to the product word (for example stool or armoire), the same price "
                               "limit, and no category_slug.")
        if keyword and not v["category_slug"]:
            result["note"] += (" Before saying we have none, look up the type with list_categories and search its category_slug "
                               "(with the same price limit); a keyword only matches words in product names.")
        if keyword and not v["category_slug"] and len(keyword.split()) > 1:
            result["note"] += (" Product names rarely hold needs or features (back pain, comfortable, for a small room): search again "
                               "with keyword set to only the product type, one word such as mattress or sofa, or call recommend_products "
                               "with the customer's words for the need. Do not say we have none before doing that.")
        if type_words and not_the_type[0] and not tagged_unnamed[0]:
            result["not_this_type"] = not_the_type[0]
            result["note"] = (f"No product is a {keyword}: the {not_the_type[0]} products the search found only mention the word in "
                              f"their description (for example a cushioned bench). Tell the customer plainly that we don't seem to "
                              f"carry {keyword}. Do not list those products as {keyword}. You may offer to look for something related.")
        if hi is not None and fetched["complete"]:
            near = sorted((p for p in fetched["base_kept"] if p.get("price") is not None and p["price"] > hi),
                          key=lambda p: p["price"])[:3]
            if near:
                result["cheapest_over_limit"] = [{"sku": p.get("sku"), "slug": p.get("slug"), "name": p.get("name"),
                                                  "price": p.get("price"), "brand_name": p.get("brand"),
                                                  "main_image": p.get("image_url")} for p in near]
                result["note"] = ("Nothing matched at or under that price. Say so, then in the SAME reply list the products in "
                                  "cheapest_over_limit (name and real price) as the closest options; do not just ask whether the "
                                  "customer wants to see them. Never invent a new price limit.")
    if tagged_unnamed[0]:
        result["named_by_model_note"] = (
            f"{tagged_unnamed[0]} more product(s) are tagged {keyword} but their names do not say it (this store names some products "
            f"by model only). Do NOT tell the customer we don't carry {keyword}. Call recommend_products with the customer's own "
            f"words (it searches the whole catalog by meaning and lists each product's category) and answer from its results; "
            f"name an item as a {keyword} only if its name or category says so.")
    return result
