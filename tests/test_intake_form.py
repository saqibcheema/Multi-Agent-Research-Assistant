import pytest

from app.launchcheck import intake

FULL = """1. Product: men's leather wallet
2. Where you sell (Daraz): daraz
3. Daraz category: Bags & Travel
4. Cost per piece (Rs): 500 to 700
5. First batch size (pieces): 100
6. Selling price (Rs): 900
7. Payment (COD / prepaid / mixed): cod
8. Packaging cost per order (Rs): 20
9. Shipping cost per order (Rs): 150
10. Total ad budget (Rs): 5000
11. Your minimum margin (%): 10
12. Expected return rate (%): 20
13. Tax status (filer / non-filer): filer"""


def start():
    return intake.new_form_session(), intake.form_greeting()


def val(s, key):
    return s["values"][key]


def test_greeting_tells_seller_everything_is_needed_up_front():
    _, g = start()
    assert "all 13 things" in g and "one message" in g and "never fill in a number" in g


def test_template_has_all_thirteen_numbered_items_matching_the_fields():
    lines = intake.FORM_TEMPLATE.splitlines()
    assert len(lines) == len(intake.FIELDS) == 13
    for n, line in enumerate(lines, 1):
        assert line.startswith(f"{n}. ")
    found, _ = intake.parse_form("\n".join(l + " x" for l in lines))
    assert list(found) == [f.key for f in intake.FIELDS]  # every template line maps to its own field


def test_complete_form_goes_straight_to_confirmation_without_questions():
    s, _ = start()
    s, reply = intake.step(s, FULL)
    assert s["phase"] == "confirm"
    assert val(s, "cost") == {"value": 600, "status": "estimate"}  # range averaged and labelled
    assert val(s, "price")["value"] == 900 and val(s, "tax")["value"] == "filer"
    assert "Here is what I have" in reply and "Question" not in reply


def test_missing_items_are_asked_one_at_a_time_and_only_those():
    s, _ = start()
    partial = "\n".join(l for l in FULL.splitlines() if not l.startswith(("8.", "9.", "12.")))
    s, reply = intake.step(s, partial)
    assert s["phase"] == "missing" and s["queue"] == ["packaging", "shipping", "return_rate"]
    assert "I still need" in reply and "Packaging cost per order" in reply
    assert "you pay for shipping" not in reply  # shipping is only listed as still needed, its question comes later
    s, reply = intake.step(s, "20")
    assert val(s, "packaging")["value"] == 20 and "you pay for shipping" in reply
    s, reply = intake.step(s, "150")
    s, reply = intake.step(s, "don't know")  # return rate unknown: soft field, not asked again
    assert s["phase"] == "confirm" and val(s, "return_rate")["status"] == "unknown"


def test_hard_field_left_out_is_asked_again_if_user_says_unknown():
    s, _ = start()
    s, _ = intake.step(s, FULL.replace("6. Selling price (Rs): 900", ""))
    assert s["queue"] == ["price"]
    s, reply = intake.step(s, "pata nahi")
    assert s["phase"] == "recheck" and "need" in reply.lower()
    s, reply = intake.step(s, "950")
    assert s["phase"] == "confirm" and val(s, "price")["value"] == 950


def test_unreadable_item_is_asked_again_with_reason():
    s, _ = start()
    s, reply = intake.step(s, FULL.replace("5. First batch size (pieces): 100", "5. First batch size (pieces): lots"))
    assert s["queue"] == ["quantity"] and "number" in reply.lower()
    s, reply = intake.step(s, "100")
    assert s["phase"] == "confirm" and val(s, "quantity")["value"] == 100


def test_unsupported_channel_is_asked_again_not_silently_changed():
    s, _ = start()
    s, reply = intake.step(s, FULL.replace("daraz", "Instagram", 1))
    assert s["queue"] == ["channel"] and "Daraz" in reply


def test_absent_assumption_fields_are_assumed_and_labelled_not_asked():
    s, _ = start()
    text = "\n".join(l for l in FULL.splitlines() if not l.startswith(("2.", "7.")))
    s, reply = intake.step(s, text)
    assert s["phase"] == "confirm"
    assert val(s, "channel")["status"] == "assumed" and val(s, "payment_mode")["status"] == "assumed"
    assert "Assumed by me" in reply


def test_labels_without_numbers_and_semicolons_work():
    found, ignored = intake.parse_form("product: wallet; cost: 300; shipping cost: 150; selling price: 900; ad budget: 0; minimum margin: 10")
    assert found == {"product": "wallet", "cost": "300", "shipping": "150", "price": "900", "ads": "0", "min_margin": "10"}
    assert ignored == []


def test_specific_labels_win_over_generic_words():
    found, _ = intake.parse_form("Packaging cost per order: 20\nShipping cost per order: 150\nCost per piece: 300")
    assert found == {"packaging": "20", "shipping": "150", "cost": "300"}


def test_message_with_no_recognisable_items_shows_the_list_again():
    s, _ = start()
    s2, reply = intake.step(s, "I want to sell wallets")
    assert s2["phase"] == "form" and "```" in reply
    s3, reply = intake.step(s, "   ")
    assert s3["phase"] == "form"


def test_unmatched_lines_are_reported_not_silently_dropped():
    s, _ = start()
    s, reply = intake.step(s, FULL + "\nfavourite colour: blue")
    assert "could not use these lines" in reply and "favourite colour" in reply


def test_edit_flow_still_works_after_form():
    s, _ = start()
    s, _ = intake.step(s, FULL)
    s, reply = intake.step(s, "edit 6")
    assert s["phase"] == "editing"
    s, reply = intake.step(s, "950")
    s, reply = intake.step(s, "yes")
    assert s["phase"] == "done" and val(s, "price")["value"] == 950


def test_session_stays_json_friendly():
    import json
    s, _ = start()
    s, _ = intake.step(s, FULL.replace("5. First batch size (pieces): 100", "5. x"))
    json.dumps(s)
