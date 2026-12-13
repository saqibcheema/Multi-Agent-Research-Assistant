import pytest

from app.launchcheck import fees


@pytest.mark.parametrize("price,expected", [
    (0, 10), (500, 10), (500.5, 15), (501, 15), (999, 15), (1000, 20),
    (1001, 20), (2000, 20), (2001, 60), (10000, 60),
])
def test_handling_fee_brackets(price, expected):
    assert fees.handling_fee_per_item(price) == expected


def test_handling_fee_times_items():
    assert fees.handling_fee(1500, 3) == 60
    assert fees.handling_fee(1500, 0) == 0


def test_negative_inputs_rejected():
    with pytest.raises(ValueError):
        fees.handling_fee_per_item(-1)
    with pytest.raises(ValueError):
        fees.handling_fee(100, -2)


def test_payment_fee_is_2_25_percent():
    assert fees.payment_fee(1000) == 22.5
    assert fees.payment_fee(0) == 0


def test_pickup_fee():
    assert fees.pickup_fee() == 30
    assert fees.pickup_fee(bulky=True) == 120


def test_tax_rates_never_defaulted():
    t = fees.tax_rates()
    assert t["vat_on_daraz_fees_pct"] is None and t["withholding_tax_pct"] is None
    assert t["status"] == "unverified"


def test_commission_candidates_by_keyword():
    assert [c["category"] for c in fees.commission_candidates("men's leather wallet")][:1] == ["Fashion"]
    assert any(c["category"] == "Bags and Travel" for c in fees.commission_candidates("leather wallet"))
    assert fees.commission_candidates("garden hose") == []


def test_every_verified_number_has_a_known_source():
    d = fees.load_fees()
    for key in ("payment_fee_pct", "handling_fee", "penalties", "pickup_fee"):
        assert d[key]["source"] in d["sources"]
        assert d[key]["status"] == "verified_official"
        assert d["sources"][d[key]["source"]]["url"].startswith("https://")
    assert d["commission"]["rates_status"] == "recorded_unverified_today"
