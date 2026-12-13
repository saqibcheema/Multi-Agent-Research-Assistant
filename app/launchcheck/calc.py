"""What the seller really keeps. Pure Python, no AI, no network.

Model (per piece that is actually DELIVERED, for a first batch of `quantity` orders):
    net = price - commission - payment fee - handling fee - goods cost - packaging - shipping
          - ads share - cost of returned/refused orders - tax (only if the seller gave a rate)

Where each number comes from is recorded on every line ("basis"):
    official   a Daraz fee read from an official page (see data/fees.json)
    you        something the seller told us
    assumption a labelled assumption the seller can change
Nothing is silently defaulted: a missing input stops the calculation or becomes a what-if scenario.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import fees

RETURN_LEG_FACTOR = 1.0  # assumption: the courier leg back costs the same as the way out
RETURN_SCENARIOS = (10.0, 20.0, 30.0, 40.0)  # shown only when the seller does not know their return rate
MAX_RETURN = 99.0


@dataclass
class Inputs:
    price: float
    cost: float
    quantity: int
    commission_pcts: list[float]          # 1 value = confirmed; several = scenarios; empty = cannot judge
    packaging: float | None = None
    shipping: float | None = None
    ads: float | None = None
    return_rate: float | None = None      # percent; None = unknown -> scenarios
    min_margin: float | None = None       # percent of price; the seller's own limit, never defaulted
    tax_pct: float | None = None          # percent of price, only if the seller gave it
    return_leg_factor: float = RETURN_LEG_FACTOR


@dataclass
class Line:
    label: str
    amount: float            # per delivered piece; costs are positive numbers
    basis: str               # official | you | assumption
    source: str | None = None  # key into fees.json "sources" for official lines
    note: str = ""


@dataclass
class Scenario:
    commission_pct: float
    return_rate: float
    return_rate_basis: str   # you | scenario
    lines: list[Line]
    net_per_piece: float
    real_margin: float       # percent of price
    paper_margin: float
    batch_net: float         # net per delivered piece x delivered pieces
    break_even_return_rate: float | None   # percent; None = never within 99%
    return_rate_for_min_margin: float | None
    break_even_price: float | None
    price_for_min_margin: float | None


@dataclass
class Result:
    status: str                          # ok | cannot_judge
    verdict: str | None = None           # BUILD | REFINE | STOP
    verdict_reason: str = ""
    scenarios: list[Scenario] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    not_included: list[str] = field(default_factory=list)


def _zero(v: float | None) -> float:
    return v if v is not None else 0.0


def _core(price: float, i: Inputs, c_pct: float) -> tuple[float, float, float]:
    """(A, B, ads_per_order): A = per delivered piece before ads/returns, B = loss per returned order."""
    pk, sh = _zero(i.packaging), _zero(i.shipping)
    a = (price - price * c_pct / 100 - fees.payment_fee(price) - fees.handling_fee_per_item(price)
         - i.cost - pk - sh - price * _zero(i.tax_pct) / 100)
    b = pk + sh * (1 + i.return_leg_factor)
    return a, b, _zero(i.ads) / i.quantity


def _net_per_delivered(price: float, i: Inputs, c_pct: float, r_pct: float) -> float:
    r = r_pct / 100
    a, b, ads = _core(price, i, c_pct)
    per_order = (1 - r) * a - r * b - ads
    return per_order / (1 - r)


def _price_search(i: Inputs, c_pct: float, r_pct: float, margin_pct: float) -> float | None:
    """Lowest whole-rupee price whose real margin reaches margin_pct. None if not found up to 20x the price."""
    top = int(max(i.price, i.cost, 100) * 20)
    for p in range(max(1, int(i.cost * 0.5)), top + 1):
        if _net_per_delivered(p, i, c_pct, r_pct) >= margin_pct / 100 * p:
            return float(p)
    return None


def _return_limit(i: Inputs, c_pct: float, margin_pct: float) -> float | None:
    """Highest return rate (%) at which the real margin is still >= margin_pct. None = never reached (even at 0%) or no limit under 99%."""
    a, b, ads = _core(i.price, i, c_pct)
    m = margin_pct / 100 * i.price
    top = a - ads - m
    if top < 0:
        return None
    den = a + b - m
    if den <= 0:
        return None
    r = top / den * 100
    return round(r, 2) if r < MAX_RETURN else None


def _scenario(i: Inputs, c_pct: float, r_pct: float, basis: str) -> Scenario:
    p = i.price
    r = r_pct / 100
    pk, sh = _zero(i.packaging), _zero(i.shipping)
    delivered = i.quantity * (1 - r)
    a, b, ads = _core(p, i, c_pct)
    lines = [
        Line("Selling price", p, "you"),
        Line(f"Daraz commission ({c_pct:g}%)", p * c_pct / 100, "official", "agreement",
             "Charged on the listed price including taxes. The category rate was recorded from Daraz's rate PDF and not re-checked today."),
        Line("Payment fee (2.25%)", fees.payment_fee(p), "official", "policy"),
        Line("Item handling fee", fees.handling_fee_per_item(p), "official", "policy"),
        Line("Your cost per piece", i.cost, "you"),
        Line("Packaging", pk, "you"),
        Line("Shipping you pay", sh, "you"),
        Line("Ads, shared over delivered pieces", ads / (1 - r) if i.quantity else 0.0, "you"),
        Line(f"Cost of returned or refused orders ({r_pct:g}% of orders)", r / (1 - r) * b, "assumption",
             note="Each returned order costs packaging plus shipping out and back. The returned goods are assumed to be resellable."),
    ]
    if i.tax_pct is not None:
        lines.append(Line(f"Tax you entered ({i.tax_pct:g}% of price)", p * i.tax_pct / 100, "you"))
    net = p - sum(l.amount for l in lines[1:])
    assert abs(net - _net_per_delivered(p, i, c_pct, r_pct)) < 1e-6, "line items disagree with the model"
    return Scenario(
        commission_pct=c_pct, return_rate=r_pct, return_rate_basis=basis, lines=lines,
        net_per_piece=round(net, 2), real_margin=round(net / p * 100, 2),
        paper_margin=round((p - i.cost) / p * 100, 2), batch_net=round(net * delivered, 2),
        break_even_return_rate=_return_limit(i, c_pct, 0.0),
        return_rate_for_min_margin=_return_limit(i, c_pct, i.min_margin) if i.min_margin is not None else None,
        break_even_price=_price_search(i, c_pct, r_pct, 0.0),
        price_for_min_margin=_price_search(i, c_pct, r_pct, i.min_margin) if i.min_margin is not None else None,
    )


def evaluate(i: Inputs) -> Result:
    missing = []
    if i.price is None or i.price <= 0:
        missing.append("selling price")
    if i.cost is None or i.cost < 0:
        missing.append("cost per piece")
    if not i.quantity or i.quantity <= 0:
        missing.append("batch size")
    if i.min_margin is None:
        missing.append("your minimum margin")
    if not i.commission_pcts:
        missing.append("Daraz commission rate for your category")
    if missing:
        return Result("cannot_judge", missing=missing,
                      verdict_reason="I will not guess these. Please give: " + ", ".join(missing) + ".")
    if i.return_rate is not None and not 0 <= i.return_rate <= MAX_RETURN:
        return Result("cannot_judge", missing=["return rate between 0 and 99%"],
                      verdict_reason="The return rate must be between 0% and 99%.")

    assumptions = [f"A returned order costs packaging plus shipping out and back (back leg = {i.return_leg_factor:g}x the outward cost); returned goods can be resold."]
    not_included = []
    if i.tax_pct is None:
        not_included.append("Taxes (sales tax, income tax, withholding): no rate was given, so they are not in these numbers. This is not tax advice.")
    for name, val in (("packaging", i.packaging), ("shipping", i.shipping), ("ads", i.ads)):
        if val is None:
            not_included.append(f"{name.capitalize()} cost was unknown and is counted as Rs 0 here, so the real result is likely lower.")
    if len(i.commission_pcts) > 1:
        assumptions.append("Your exact commission rate was not confirmed, so each possible rate is shown as a scenario.")

    if i.return_rate is None:
        rates = [(r, "scenario") for r in RETURN_SCENARIOS]
        assumptions.append("You did not know your return rate, so 10% to 40% are shown as what-ifs, not predictions.")
    else:
        rates = [(i.return_rate, "you")]
    scenarios = [_scenario(i, c, r, basis) for c in sorted(set(i.commission_pcts)) for r, basis in rates]

    best = max(s.net_per_piece for s in scenarios)
    worst = min(s.real_margin for s in scenarios)
    if best <= 0:
        verdict, why = "STOP", "Even in the best case I tested, you keep nothing per piece after Daraz fees, costs and returns."
    elif worst >= i.min_margin:
        verdict, why = "BUILD", f"In every case I tested your real margin stays at or above your own minimum of {i.min_margin:g}%."
    else:
        verdict, why = "REFINE", (f"You can make money in some cases, but in the weakest case tested your real margin is "
                                  f"{worst:g}%, below your own minimum of {i.min_margin:g}%.")
    return Result("ok", verdict, why, scenarios, [], assumptions, not_included)


def from_intake(values: dict[str, dict], commission_pcts: list[float]) -> Inputs | None:
    """Build Inputs from intake.collected_inputs(). Returns None if a required value is missing."""
    def v(key):
        item = values.get(key) or {}
        return item.get("value") if item.get("status") != "unknown" else None

    price, cost, qty = v("price"), v("cost"), v("quantity")
    if price is None or cost is None or qty is None:
        return None
    return Inputs(price=float(price), cost=float(cost), quantity=int(qty), commission_pcts=list(commission_pcts),
                  packaging=v("packaging"), shipping=v("shipping"), ads=v("ads"),
                  return_rate=v("return_rate"), min_margin=v("min_margin"))
