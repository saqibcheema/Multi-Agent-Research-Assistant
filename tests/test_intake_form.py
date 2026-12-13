import json
import re

import pytest

from app.launchcheck import intake

ANSWERS = {
    "product": "men's leather wallet", "category": "Bags & Travel", "cost": "500 to 700", "quantity": "100",
    "price": "900", "min_margin": "10", "payment_mode": "cod", "shipping": "150", "courier": "180",
    "cod_fee": "4", "return_charge": "120", "delivery_fee": "150", "gateway": "3", "site_cost": "8000",
    "packaging": "20", "ads": "5000", "return_rate": "20", "tax_pct": "",
}


def filled(channel, skip=(), override=None):
    """The real template for a channel, filled in the way a seller would."""
    answers = {**ANSWERS, **(override or {})}
    lines = []
    for n, line in enumerate(intake.form_template(channel).splitlines()):
        key = intake.FORM_KEYS[channel][n]
        lines.append(line + ("" if key in skip else answers[key]))
    return "\n".join(lines)


def start(channel="daraz"):
    return intake.new_form_session(channel)


def val(s, key):
    return s["values"][key]


@pytest.mark.parametrize("channel", list(intake.FORM_KEYS))
def test_every_template_line_maps_to_its_own_field(channel):
    keys = intake.FORM_KEYS[channel]
    lines = intake.form_template(channel).splitlines()
    assert len(lines) == len(keys)
    found, ignored = intake.parse_form("\n".join(l + " x" for l in lines), keys)
    assert list(found) == list(keys) and ignored == []
    # labels alone (no numbers) must also resolve to the right field
    unnumbered = "\n".join(re.sub(r"^\d+\.\s*", "", l) + " x" for l in lines)
    found, _ = intake.parse_form(unnumbered, keys)
    assert list(found) == list(keys)


@pytest.mark.parametrize("channel", list(intake.FORM_KEYS))
def test_complete_form_goes_straight_to_confirmation(channel):
    s, reply = intake.step(start(channel), filled(channel))
    assert s["phase"] == "confirm", reply
    assert val(s, "cost") == {"value": 600, "status": "estimate"}
    assert val(s, "channel")["value"] == channel
    assert "Here is what I have" in reply


def test_daraz_form_does_not_ask_social_questions():
    keys = intake.FORM_KEYS["daraz"]
    assert "courier" not in keys and "payment_mode" not in keys and "tax" not in keys
    assert "shipping" in keys and "category" in keys


def test_greeting_says_everything_is_needed_up_front():
    g = intake.form_greeting("social")
    assert "Instagram" in g and "all 14 things" in g and "never fill in a number" in g


def test_missing_items_are_asked_one_at_a_time_and_only_those():
    s, reply = intake.step(start(), filled("daraz", skip=("shipping", "packaging", "return_rate")))
    assert s["phase"] == "missing" and s["queue"] == ["shipping", "packaging", "return_rate"]
    assert "I still need" in reply
    s, reply = intake.step(s, "150")
    assert val(s, "shipping")["value"] == 150 and "packaging" in reply.lower()
    s, _ = intake.step(s, "20")
    s, reply = intake.step(s, "don't know")
    assert s["phase"] == "confirm" and val(s, "return_rate")["status"] == "unknown"


def test_optional_tax_left_empty_is_not_asked_and_not_guessed():
    s, _ = intake.step(start(), filled("daraz"))
    assert s["phase"] == "confirm" and val(s, "tax_pct") == {"value": None, "status": "unknown"}


def test_skip_the_rest_leaves_soft_items_unknown_but_still_asks_hard_ones():
    s, _ = intake.step(start("website"), filled("website", skip=("price", "courier", "cod_fee", "gateway", "site_cost")))
    assert s["queue"] == ["price", "courier", "cod_fee", "gateway", "site_cost"]
    s, _ = intake.step(s, "900")
    s, reply = intake.step(s, "skip the rest")
    assert s["phase"] == "confirm"
    assert all(val(s, k)["status"] == "unknown" for k in ("courier", "cod_fee", "gateway", "site_cost"))


def test_skip_the_rest_cannot_skip_a_hard_field():
    s, _ = intake.step(start(), filled("daraz", skip=("price", "shipping", "packaging")))
    s, reply = intake.step(s, "skip the rest")
    assert s["queue"] == ["price"] and "Selling price" in reply


def test_hard_field_unknown_is_asked_again():
    s, _ = intake.step(start(), filled("daraz", skip=("price",)))
    s, reply = intake.step(s, "pata nahi")
    assert s["phase"] == "recheck" and "need" in reply.lower()
    s, _ = intake.step(s, "950")
    assert s["phase"] == "confirm" and val(s, "price")["value"] == 950


def test_unreadable_item_is_asked_again_with_reason():
    s, reply = intake.step(start(), filled("daraz", override={"quantity": "lots"}))
    assert s["queue"] == ["quantity"] and "number" in reply.lower()


def test_absent_payment_mode_is_assumed_and_labelled():
    s, reply = intake.step(start("social"), filled("social", skip=("payment_mode",)))
    assert s["phase"] == "confirm" and val(s, "payment_mode")["status"] == "assumed"
    assert "Assumed by me" in reply


def test_courier_label_on_a_daraz_form_maps_to_daraz_delivery_cost():
    found, _ = intake.parse_form("courier: 150", intake.FORM_KEYS["daraz"])
    assert found == {"shipping": "150"}


def test_specific_labels_win_over_generic_words():
    keys = intake.FORM_KEYS["website"]
    found, _ = intake.parse_form("Website cost for this batch: 8000\nCharge per returned parcel: 100\n"
                                 "Courier COD fee: 4\nPayment gateway fee: 3\nDelivery fee the customer pays you: 150", keys)
    assert found == {"site_cost": "8000", "return_charge": "100", "cod_fee": "4", "gateway": "3", "delivery_fee": "150"}


@pytest.mark.parametrize("text,channel", [
    ("I sell on Daraz", "daraz"), ("instagram page", "social"), ("WhatsApp orders", "social"),
    ("my Shopify website", "website"), ("compare", "compare"), ("daraz and instagram", "compare"),
    ("I want to sell wallets", None),
])
def test_detect_channel(text, channel):
    assert intake.detect_channel(text) == channel


def test_channel_question_flow():
    s = intake.new_channel_session()
    assert [q["label"] for q in intake.quick_replies(s)][0] == "Daraz"
    s, reply = intake.step(s, "hmm")
    assert s["phase"] == "channel" and "Daraz" in reply
    s, reply = intake.step(s, "Instagram")
    assert s["phase"] == "form" and s["channel"] == "social" and "Instagram" in reply


def test_quick_replies_match_the_current_question():
    s, _ = intake.step(start("social"), filled("social", skip=("cod_fee", "packaging")))
    labels = [q["label"] for q in intake.quick_replies(s)]
    assert "Don't know" in labels and "Skip the rest" in labels
    s, _ = intake.step(s, "4")
    s, _ = intake.step(s, "20")
    assert intake.quick_replies(s) == [{"label": "Yes, run the check", "value": "yes"}]


def test_edit_numbers_follow_the_channel_form():
    s, _ = intake.step(start("social"), filled("social"))
    n = intake.FORM_KEYS["social"].index("courier") + 1
    s, reply = intake.step(s, f"edit {n}")
    assert s["edit"] == "courier"
    s, _ = intake.step(s, "200")
    s, _ = intake.step(s, "yes")
    assert s["phase"] == "done" and val(s, "courier")["value"] == 200


def test_summary_lists_only_this_channels_items():
    s, reply = intake.step(start(), filled("daraz"))
    assert "Courier COD fee" not in reply and "Daraz category" in reply


def test_unmatched_lines_are_reported():
    s, reply = intake.step(start(), filled("daraz") + "\nfavourite colour: blue")
    assert "could not use these lines" in reply


def test_session_stays_json_friendly():
    s, _ = intake.step(start("compare"), filled("compare", override={"quantity": "x"}))
    json.dumps(s)
