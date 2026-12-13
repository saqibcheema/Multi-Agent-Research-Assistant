import pytest

from app.launchcheck import calc


def base(**kw):
    d = dict(price=900, cost=400, quantity=100, commission_pcts=[15.0], packaging=20, shipping=150,
             ads=5000, return_rate=20, min_margin=10)
    d.update(kw)
    return calc.Inputs(**d)


def test_hand_computed_example():
    # By hand: A = 900-135-20.25-15-400-20-150 = 159.75, B = 20+150*2 = 320, ads/order = 50
    # per shipped order = 0.8*159.75 - 0.2*320 - 50 = 13.80 -> per delivered piece 17.25
    res = calc.evaluate(base())
    (s,) = res.scenarios
    assert s.net_per_piece == 17.25
    assert s.real_margin == pytest.approx(1.92, abs=0.01)
    assert s.paper_margin == pytest.approx(55.56, abs=0.01)
    assert s.batch_net == pytest.approx(17.25 * 80)
    assert s.break_even_return_rate == pytest.approx(22.88, abs=0.01)  # 109.75/479.75
    assert res.verdict == "REFINE"  # positive, but below the seller's own 10%


def test_lines_add_up_and_have_a_basis():
    (s,) = calc.evaluate(base()).scenarios
    assert s.lines[0].amount - sum(l.amount for l in s.lines[1:]) == pytest.approx(s.net_per_piece, abs=0.01)
    assert {l.basis for l in s.lines} <= {"official", "you", "assumption"}
    for l in s.lines:
        if l.basis == "official":
            assert l.source in ("policy", "agreement")


def test_break_even_return_rate_really_gives_zero_profit():
    i = base()
    s = calc.evaluate(i).scenarios[0]
    at_limit = calc._net_per_delivered(i.price, i, 15.0, s.break_even_return_rate)
    assert abs(at_limit) < 0.2


def test_return_rate_for_min_margin_really_hits_margin():
    i = base(min_margin=1.0)
    s = calc.evaluate(i).scenarios[0]
    r = s.return_rate_for_min_margin
    assert r is not None and 0 < r < s.break_even_return_rate
    assert calc._net_per_delivered(i.price, i, 15.0, r) / i.price * 100 == pytest.approx(1.0, abs=0.05)


def test_break_even_prices():
    i = base()
    s = calc.evaluate(i).scenarios[0]
    p0, p10 = s.break_even_price, s.price_for_min_margin
    assert p0 < i.price < p10
    assert calc._net_per_delivered(p0, i, 15.0, 20) >= 0
    assert calc._net_per_delivered(p0 - 1, i, 15.0, 20) < 0  # it really is the lowest price that works
    assert calc._net_per_delivered(p10, i, 15.0, 20) / p10 >= 0.10


def test_build_when_margin_holds_everywhere():
    res = calc.evaluate(base(price=1500, cost=300, min_margin=10, return_rate=10))
    assert res.verdict == "BUILD" and res.scenarios[0].real_margin >= 10


def test_stop_when_best_case_loses_money():
    res = calc.evaluate(base(price=450, cost=400, return_rate=0))
    assert res.verdict == "STOP" and res.scenarios[0].net_per_piece <= 0


def test_unknown_return_rate_gives_scenarios_not_a_guess():
    res = calc.evaluate(base(return_rate=None))
    assert [s.return_rate for s in res.scenarios] == [10, 20, 30, 40]
    assert all(s.return_rate_basis == "scenario" for s in res.scenarios)
    assert any("what-ifs" in a for a in res.assumptions)
    nets = [s.net_per_piece for s in res.scenarios]
    assert nets == sorted(nets, reverse=True)  # more returns, less money


def test_several_commission_candidates_become_scenarios():
    res = calc.evaluate(base(commission_pcts=[17, 18.5]))
    assert [(s.commission_pct, s.return_rate) for s in res.scenarios] == [(17, 20), (18.5, 20)]
    assert res.scenarios[0].net_per_piece > res.scenarios[1].net_per_piece


@pytest.mark.parametrize("kw,word", [
    ({"min_margin": None}, "minimum margin"),
    ({"commission_pcts": []}, "commission"),
    ({"price": 0}, "price"),
    ({"quantity": 0}, "batch"),
])
def test_missing_required_inputs_stop_the_calculation(kw, word):
    res = calc.evaluate(base(**kw))
    assert res.status == "cannot_judge" and res.verdict is None
    assert any(word in m for m in res.missing)


def test_min_margin_is_never_defaulted():
    assert calc.Inputs.__dataclass_fields__["min_margin"].default is None


def test_return_rate_out_of_range():
    assert calc.evaluate(base(return_rate=100)).status == "cannot_judge"


def test_unknown_costs_are_flagged_as_not_included():
    res = calc.evaluate(base(packaging=None, shipping=None, ads=None))
    assert sum("unknown" in n for n in res.not_included) == 3
    assert any("Taxes" in n for n in res.not_included)


def test_tax_only_when_given():
    no_tax = calc.evaluate(base()).scenarios[0]
    with_tax = calc.evaluate(base(tax_pct=4.0)).scenarios[0]
    assert with_tax.net_per_piece == pytest.approx(no_tax.net_per_piece - 36, abs=0.01)  # 4% of 900
    assert any("Tax you entered" in l.label for l in with_tax.lines)


def test_from_intake_maps_and_skips_unknown():
    vals = {k: {"value": v, "status": "given"} for k, v in dict(price=900, cost=400, quantity=100, packaging=20, shipping=150, ads=5000, min_margin=10).items()}
    vals["return_rate"] = {"value": None, "status": "unknown"}
    i = calc.from_intake(vals, [15.0])
    assert i.return_rate is None and i.price == 900 and i.min_margin == 10
    assert calc.from_intake({"price": {"value": 900, "status": "given"}}, [15.0]) is None
