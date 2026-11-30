"""Store contact details become a "Contact us" link unless the customer asked for them."""
from bot import contact_links as cl
from bot.contact_links import POINTER, move_contacts_to_link

BLOCK = ("Floor-model items are sold as-is and are not eligible for return.\n\n"
         "If you need further assistance, you can contact the store:\n\nPhone: (731) 423-6565  \nEmail: southjacksonfurniture@gmail.com")
LINK = {"label": "Contact us", "url": "/contact-us"}


def test_a_trailing_contact_block_becomes_one_line_and_a_link():
    assert move_contacts_to_link(BLOCK, "Can I return a floor-model item?", "/contact-us") == (
        "Floor-model items are sold as-is and are not eligible for return.\n\n" + POINTER, LINK)


def test_inline_numbers_point_to_the_link_instead():
    reply = ("Report it within 24 hours. To start the claim, contact us at **(731) 423‑6565** or "
             "**southjacksonfurniture@gmail.com**.")
    assert move_contacts_to_link(reply, "I got the wrong item", "/contact-us") == (
        "Report it within 24 hours. To start the claim, contact us using the Contact us link below.", LINK)


def test_kept_when_the_customer_asked_or_there_is_no_contact_page_or_nothing_to_move():
    assert move_contacts_to_link(BLOCK, "what's your phone number?", "/contact-us") == (BLOCK, None)
    assert move_contacts_to_link(BLOCK, "can I return it?", None) == (BLOCK, None)
    assert move_contacts_to_link("We are open 9 to 7.", "hours?", "/contact-us") == ("We are open 9 to 7.", None)


def test_the_contact_page_comes_from_the_store_s_live_pages(monkeypatch):
    class Client:
        def store_pages(self):
            return [{"slug": "about-us", "status": 1}, {"slug": "contact-us", "status": 1}]
    monkeypatch.setattr("bot.api_client.get_client", lambda ctx: Client())
    cl._CONTACT_PAGE.clear()
    assert cl.contact_page("store-a") == "/contact-us"

    class Hidden:
        def store_pages(self):
            return [{"slug": "contact-us", "status": 0}]
    monkeypatch.setattr("bot.api_client.get_client", lambda ctx: Hidden())
    assert cl.contact_page("store-b") is None
    cl._CONTACT_PAGE.clear()


def test_placeholders_are_moved_to_the_link_and_otherwise_blocked():
    from bot.reply_check import check_reply
    reply = "Floor-model items are sold as-is.\n\nYou can contact the store:\n\nPhone: [store phone]  \nEmail: [store email]"
    assert move_contacts_to_link(reply, "what's your number?", "/contact-us", force=True) == (
        "Floor-model items are sold as-is.\n\n" + POINTER, LINK)
    assert check_reply("Call us at [store phone].", []) == (False, "placeholder")


def test_questions_are_not_order_action_claims():
    from bot.reply_check import _ACTION_CLAIM
    assert not _ACTION_CLAIM.search("Can I exchange a floor model?")
    assert not _ACTION_CLAIM.search("How do I return it?")
    assert _ACTION_CLAIM.search("I've exchanged it for you.")


def test_no_extra_pointer_when_the_reply_already_says_to_contact_the_store():
    reply = ("Any exception must be approved by store management.\n\nPlease contact the store so they can review your order.\n\n"
             "Phone: (731) 423-6565\nEmail: southjacksonfurniture@gmail.com")
    assert move_contacts_to_link(reply, "wrong size, can I get a replacement?", "/contact-us") == (
        "Any exception must be approved by store management.\n\nPlease contact the store so they can review your order.", LINK)
