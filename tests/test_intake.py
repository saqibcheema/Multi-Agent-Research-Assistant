"""Tests for the deterministic intake interviewer (no network, no AI)."""

from app.launchcheck import intake
from app.launchcheck.intake import FIELD_BY_KEY, parse_answer, step

HAPPY = [
    "men's leather wallet",  # product
    "Daraz",                 # channel
    "Bags & Travel",         # category
    "500",                   # cost
    "100",                   # quantity
    "900",                   # price
    "COD",                   # payment
    "20",                    # packaging
    "150",                   # shipping
    "5000",                  # ads
    "20",                    # min margin
    "15",                    # return rate
    "filer",                 # tax
]


def run(answers, session=None):
    s = session or intake.new_session()
    reply = ""
    for a in answers:
        s, reply = step(s, a)
    return s, reply


def val(s, key):
    return s["values"][key]


# ---------- number parsing ----------
def test_numbers_formats():
    f = FIELD_BY_KEY["cost"]
    assert parse_answer(f, "1,500").value == 1500
    assert parse_answer(f, "Rs 1500").value == 1500
    assert parse_answer(f, "Rs.1500").value == 1500
    assert parse_answer(f, "1.5k").value == 1500
    assert parse_answer(f, "2 lakh").value == 200000
    assert parse_answer(f, "about 750 rupees").value == 750


def test_percent_with_sign():
    assert parse_answer(FIELD_BY_KEY["return_rate"], "20%").value == 20


def test_range_uses_average_and_marks_estimate():
    p = parse_answer(FIELD_BY_KEY["cost"], "500 to 700")
    assert p.kind == "value" and p.value == 600 and p.estimate is True
    assert "average" in p.note


def test_unknown_with_number_is_estimate():
    p = parse_answer(FIELD_BY_KEY["cost"], "I don't know, maybe 500")
    assert p.kind == "value" and p.value == 500 and p.estimate is True


def test_unknown_phrases():
    f = FIELD_BY_KEY["cost"]
    for t in ["I don't know", "dont know", "pata nahi", "nahi pata", "idk", "not sure", "?", "skip"]:
        assert parse_answer(f, t).kind == "unknown", t


def test_invalid_numbers():
    f = FIELD_BY_KEY["cost"]
    assert parse_answer(f, "a lot").kind == "invalid"
    assert parse_answer(f, "0").kind == "invalid"            # cost cannot be 0
    assert parse_answer(f, "10 20 30").kind == "invalid"     # ambiguous
    assert parse_answer(f, "500 and a 700 one").kind == "invalid"
    assert parse_answer(f, "-5").kind == "invalid"           # negative
    assert parse_answer(f, "99999999999").kind == "invalid"  # absurd


def test_zero_allowed_only_where_it_makes_sense():
    assert parse_answer(FIELD_BY_KEY["packaging"], "0").value == 0
    assert parse_answer(FIELD_BY_KEY["quantity"], "0").kind == "invalid"
    assert parse_answer(FIELD_BY_KEY["min_margin"], "100").kind == "invalid"
    assert parse_answer(FIELD_BY_KEY["return_rate"], "150").kind == "invalid"


def test_quantity_is_whole_number():
    assert parse_answer(FIELD_BY_KEY["quantity"], "100 to 151").value == 126  # round(125.5)


# ---------- choices ----------
def test_choices():
    assert parse_answer(FIELD_BY_KEY["payment_mode"], "I will use cash on delivery").value == "cod"
    assert parse_answer(FIELD_BY_KEY["payment_mode"], "prepaid").value == "prepaid"
    assert parse_answer(FIELD_BY_KEY["tax"], "non-filer").value == "non_filer"
    assert parse_answer(FIELD_BY_KEY["tax"], "I am a filer").value == "filer"
    assert parse_answer(FIELD_BY_KEY["tax"], "not registered").value == "non_filer"


def test_unsupported_channel_is_refused_not_silently_changed():
    p = parse_answer(FIELD_BY_KEY["channel"], "Instagram")
    assert p.kind == "invalid" and "Daraz" in p.message
    assert parse_answer(FIELD_BY_KEY["channel"], "ebay").kind == "invalid"


# ---------- full conversations ----------
def test_happy_path_reaches_confirm_then_done():
    s, reply = run(HAPPY)
    assert s["phase"] == "confirm"
    assert "Rs 500" in reply and "Rs 900" in reply and "20%" in reply
    assert all(v["status"] == "given" for v in s["values"].values())
    s, reply = step(s, "yes")
    assert s["phase"] == "done"
    s, reply = step(s, "anything")
    assert s["phase"] == "done" and "saved" in reply.lower()


def test_invalid_answer_repeats_same_question():
    s = intake.new_session()
    s, _ = step(s, "wallet")
    s, _ = step(s, "daraz")
    s, _ = step(s, "bags")
    idx_before = s["idx"]
    s, reply = step(s, "a lot")
    assert s["idx"] == idx_before and "cost" in reply.lower()


def test_unknown_hard_field_is_reasked_then_marked_estimate():
    answers = list(HAPPY)
    answers[3] = "pata nahi"  # cost unknown
    s, reply = run(answers)
    assert s["phase"] == "recheck" and "need" in reply.lower()
    s, reply = step(s, "I really don't know")          # still unknown: must keep asking
    assert s["phase"] == "recheck" and "can't calculate" in reply.lower()
    s, reply = step(s, "500")
    assert s["phase"] == "confirm"
    assert val(s, "cost") == {"value": 500, "status": "estimate"}
    assert "Your estimate" in reply


def test_soft_unknown_stays_unknown_and_is_never_guessed():
    answers = list(HAPPY)
    answers[11] = "no idea"   # return rate unknown
    s, reply = run(answers)
    assert s["phase"] == "recheck"
    s, reply = step(s, "skip")
    assert s["phase"] == "confirm"
    assert val(s, "return_rate") == {"value": None, "status": "unknown"}
    assert "what-if" in reply.lower()


def test_assumptions_are_labelled_not_silent():
    answers = list(HAPPY)
    answers[6] = "I don't know"  # payment mode unknown
    s, reply = run(answers)
    assert s["phase"] == "confirm"          # assumed values are not re-asked
    assert val(s, "payment_mode") == {"value": "cod", "status": "assumed"}
    assert "Assumed by me" in reply and "assume Cash on Delivery" in reply


def test_edit_flow_changes_one_value():
    s, _ = run(HAPPY)
    s, reply = step(s, "edit 6")
    assert s["phase"] == "editing" and "price" in reply.lower()
    s, reply = step(s, "950")
    assert s["phase"] == "confirm" and val(s, "price")["value"] == 950
    s, reply = step(s, "edit 99")
    assert "1 to 13" in reply


def test_edit_cannot_blank_a_hard_field():
    s, _ = run(HAPPY)
    s, _ = step(s, "edit 4")
    s, reply = step(s, "don't know")
    assert s["phase"] == "editing" and val(s, "cost")["value"] == 500


def test_only_given_values_are_filled():
    """Nothing is ever filled in without a status that says where it came from."""
    answers = ["wallet", "daraz", "skip", "pata nahi", "50", "pata nahi", "cod", "skip", "skip", "skip", "10", "skip", "skip"]
    s, _ = run(answers)
    # cost + price (hard) get re-asked first
    s, _ = step(s, "400")
    s, _ = step(s, "700")
    assert s["phase"] in ("recheck", "confirm")
    for key, v in s["values"].items():
        assert v["status"] in {"given", "estimate", "assumed", "unknown"}
        if v["status"] == "unknown":
            assert v["value"] is None, key


def test_greeting_asks_first_question_and_promises_no_silent_numbers():
    g = intake.greeting()
    assert "never fill in a number" in g and "Question 1 of 13" in g


# ---------- regressions found by the adversarial tester ----------
def _confirm_session():
    s, _ = run(HAPPY)
    assert s["phase"] == "confirm"
    return s


def test_edit_with_huge_digits_does_not_crash():
    s = _confirm_session()
    s2, reply = step(s, "edit " + "9" * 5000)
    assert s2["phase"] == "confirm" and "edit 4" in reply


def test_tax_negations_are_not_read_as_filer():
    f = FIELD_BY_KEY["tax"]
    for t in ["I am not a tax filer", "non-registered", "not-filer", "no filer",
              "I don't have NTN", "NTN nahi hai", "filer nahi", "unfiler", "non filer"]:
        assert parse_answer(f, t).value == "non_filer", t
    for t in ["filer", "I am a filer", "registered", "I have NTN"]:
        assert parse_answer(f, t).value == "filer", t


def test_payment_mode_edge_cases():
    f = FIELD_BY_KEY["payment_mode"]
    assert parse_answer(f, "jazzcash").kind == "invalid"       # not 'cash'
    assert parse_answer(f, "no cod").kind == "invalid"
    assert parse_answer(f, "not cod").kind == "invalid"
    assert parse_answer(f, "no cash").kind == "invalid"
    for t in ["cod and prepaid", "COD + prepaid", "half cod half prepaid", "online and cod", "both"]:
        assert parse_answer(f, t).value == "mixed", t
    assert parse_answer(f, "COD").value == "cod"


def test_confirm_needs_a_clean_yes():
    for t in ["sahi nahi hai", "ji nahi", "yes no", "y n", "Right, the price is wrong",
              "ok but change price", "ok, edit 4", "correct me", "confirm?"]:
        s, _ = step(_confirm_session(), t)
        assert s["phase"] == "confirm", t
    for t in ["yes", "Yes!", "yes please", "ok", "Ok.", "haan", "ji", "thik hai"]:
        s, _ = step(_confirm_session(), t)
        assert s["phase"] == "done", t


def test_channel_mixed_or_negated_is_not_silently_daraz():
    f = FIELD_BY_KEY["channel"]
    for t in ["not daraz", "never daraz", "instagram and daraz", "Daraz or Instagram", "Daraz.pk and my site"]:
        assert parse_answer(f, t).kind == "invalid", t
    assert parse_answer(f, "daraz").value == "daraz"


def test_text_fields_do_not_store_dont_know_as_a_value():
    for key in ("product", "category"):
        f = FIELD_BY_KEY[key]
        for t in ["I don’t know", "pata nai", "pta nahi", "nahin pata", "no clue",
                  "mujhe nahi pata ye kya hai bhai", "I don't know the category of my product exactly"]:
            assert parse_answer(f, t).kind == "unknown", (key, t)
    assert parse_answer(FIELD_BY_KEY["product"], "unknown brand wallet").value == "unknown brand wallet"
    assert parse_answer(FIELD_BY_KEY["product"], "none").kind == "invalid"
    assert parse_answer(FIELD_BY_KEY["product"], "123").kind == "invalid"


def test_silent_wrong_numbers_are_rejected_or_parsed_correctly():
    f = FIELD_BY_KEY["cost"]
    assert parse_answer(f, ".5").value == 0.5
    assert parse_answer(f, "1e5").kind == "invalid"
    assert parse_answer(f, "1_000").kind == "invalid"
    assert parse_answer(f, "minus 500").kind == "invalid"
    assert parse_answer(f, "−500").kind == "invalid"
    assert parse_answer(f, "1,,,5").kind == "invalid"
    assert parse_answer(f, "500 and 5 pieces").kind == "invalid"
    assert parse_answer(f, "5 hazar").value == 5000
    assert parse_answer(f, "50 hazaar").value == 50000
    assert parse_answer(f, "2 crore").kind == "invalid"        # above the sanity limit
    assert parse_answer(f, "1,50,000").value == 150000
    assert parse_answer(f, "1.5 lakh").value == 150000


def test_margin_rounding_cannot_reach_100():
    assert parse_answer(FIELD_BY_KEY["min_margin"], "99.999").kind == "invalid"
    assert parse_answer(FIELD_BY_KEY["min_margin"], "99.99").value == 99.99


def test_edit_can_be_cancelled_and_assumptions_survive_edit():
    s = _confirm_session()
    s, _ = step(s, "edit 1")
    s, reply = step(s, "cancel")
    assert s["phase"] == "confirm" and val(s, "product")["value"] == "men's leather wallet"
    s, _ = step(s, "edit 7")
    s, _ = step(s, "pata nahi")
    assert val(s, "payment_mode") == {"value": "cod", "status": "assumed"}


def test_pipe_in_text_cannot_break_the_summary_table():
    answers = list(HAPPY)
    answers[0] = "wallet | Given | | 99 | Fake | Rs 1"
    s, reply = run(answers)
    row = [l for l in reply.splitlines() if l.startswith("| 1 |")][0]
    assert row.count("|") - row.count("\\|") == 5  # | # | item | input | status |


def test_zero_words_for_zero_cost_fields():
    for key in ("packaging", "shipping", "ads"):
        for t in ["none", "no", "nil", "free", "zero", "nahi", "no ads", "customer pays"]:
            assert parse_answer(FIELD_BY_KEY[key], t).value == 0, (key, t)
    assert parse_answer(FIELD_BY_KEY["cost"], "none").kind == "invalid"  # cost can never be 0
