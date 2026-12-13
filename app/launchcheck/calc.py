"""What the seller really keeps. Pure Python, no AI, no network.

Per piece that is actually DELIVERED, for a first batch of `quantity` orders:

  Daraz           net = price - commission - payment fee - handling fee - goods - packaging - delivery
                        - ads share - cost of returned orders - tax (only if the seller gave a rate)
  Social/website  net = price + delivery fee charged - COD or gateway fee - goods - packaging - courier
                        - (ads + website cost) share - cost of returned orders - tax

Every line records where it comes from ("basis"):
  official    a Daraz fee from an official page (data/fees.json)
  you         something the seller told us
  assumption  a labelled assumption the seller can change
Nothing is silently defaulted: a missing input stops the calculation, becomes a what-if scenario,
or is listed as "not included".
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import fees

RETURN_LEG_FACTOR = 1.0  # assumption: the trip back costs the same as the trip out
RETURN_SCENARIOS = (10.0, 20.0, 30.0, 40.0)  # shown only when the seller does not know their return rate
HEADLINE_WHAT_IF_RETURN = 20.0  # which what-if is shown first when the return rate is unknown (always labelled)
MAX_RETURN = 99.0
CHANNEL_LABEL = {"daraz": "Daraz", "social": "Instagram / Facebook / WhatsApp", "website": "Own website"}


@dataclass
class Inputs:
    price: float
    cost: float
    quantity: int
    commission_pcts: list[float] = field(default_factory=list)  # Daraz only: 1 = confirmed, several = scenarios
    channel: str = "daraz"                # daraz | social | website
    packaging: float | None = None
    shipping: float | None = None         # Daraz: delivery cost the seller pays per order
    ads: float | None = None
    return_rate: float | None = None      # percent; None = unknown -> scenarios
    min_margin: float | None = None       # percent of price; the seller's own limit, never defaulted
    tax_pct: float | None = None          # percent of price, only if the seller gave it
    payment_mode: str | None = None       # social/website: cod | prepaid | mixed
    courier: float | None = None          # social/website: courier charge per parcel
    cod_fee_pct: float | None = None      # social/website: courier's cut for collecting cash
    return_charge: float | None = None    # social/website: cost per returned parcel
    delivery_fee: float | None = None     # social/website: delivery fee the customer pays the seller
    gateway_pct: float | None = None      # website: payment gateway fee on prepaid orders
    site_cost: float | None = None        # website: theme/apps/hosting for this batch
    return_leg_factor: float = RETURN_LEG_FACTOR


@dataclass
class Line:
    label: str
    amount: float              # per delivered piece, always a positive number
    basis: str                 # official | you | assumption
    source: str | None = None  # key into fees.json "sources" for official lines
    note: str = ""
    sign: str = "-"            # "+" money in, "-" money out


@dataclass
class Scenario:
    commission_pct: float | None
    return_rate: float
    return_rate_basis: str     # you | scenario
    lines: list[Line]
    net_per_piece: float
    real_margin: float         # percent of price
    paper_margin: float
    roi: float | None          # net per piece as % of your cost per piece
    batch_net: float
    break_even_return_rate: float | None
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
    channel: str = "daraz"
    price_table: list[dict] = field(default_factory=list)

    @property
    def headline(self) -> Scenario | None:
        """The scenario shown first: the seller's own return rate (or the 20% what-if), at the highest
        possible commission (the cautious case)."""
        if not self.scenarios:
            return None
        rates = {s.return_rate for s in self.scenarios}
        want = next((s.return_rate for s in self.scenarios if s.return_rate_basis == "you"), None)
        if want is None:
            want = HEADLINE_WHAT_IF_RETURN if HEADLINE_WHAT_IF_RETURN in rates else sorted(rates)[0]
        same = [s for s in self.scenarios if s.return_rate == want]
        return max(same, key=lambda s: s.commission_pct or 0)


def _zero(v: float | None) -> float:
    return v if v is not None else 0.0


def direct_fee_pct(i: Inputs) -> tuple[float, str, str]:
    """(percent, label, basis) of the payment-side fee for social/website orders."""
    mode = i.payment_mode or "cod"
    cod, gw = _zero(i.cod_fee_pct), _zero(i.gateway_pct if i.channel == "website" else 0)
    if mode == "prepaid":
        if i.channel == "website":
            return gw, f"Payment gateway fee ({gw:g}%)", "you"
        return 0.0, "Payment fee (prepaid, none given)", "you"
    if mode == "mixed":
        pct = max(cod, gw)
        return pct, f"COD or gateway fee, the higher one ({pct:g}%)", "assumption"
    return cod, f"Courier COD fee ({cod:g}%)", "you" if i.payment_mode else "assumption"


def _core(price: float, i: Inputs, c_pct: float | None) -> tuple[float, float, float]:
    """(A, B, fixed_per_order). A = money kept per delivered piece before fixed costs and returns,
    B = money lost per returned order, fixed_per_order = ads (+ website cost) shared over all orders."""
    pk = _zero(i.packaging)
    tax = price * _zero(i.tax_pct) / 100
    if i.channel == "daraz":
        sh = _zero(i.shipping)
        a = (price - price * _zero(c_pct) / 100 - fees.payment_fee(price) - fees.handling_fee_per_item(price)
             - i.cost - pk - sh - tax)
        b = pk + sh * (1 + i.return_leg_factor)
        return a, b, _zero(i.ads) / i.quantity
    cr = _zero(i.courier)
    gross = price + _zero(i.delivery_fee)
    pct, _, _ = direct_fee_pct(i)
    a = gross - gross * pct / 100 - i.cost - pk - cr - tax
    back = i.return_charge if i.return_charge is not None else cr * i.return_leg_factor
    b = pk + cr + back
    return a, b, (_zero(i.ads) + (_zero(i.site_cost) if i.channel == "website" else 0)) / i.quantity


def _net_per_delivered(price: float, i: Inputs, c_pct: float | None, r_pct: float) -> float:
    r = r_pct / 100
    a, b, fixed = _core(price, i, c_pct)
    return ((1 - r) * a - r * b - fixed) / (1 - r)


def _price_search(i: Inputs, c_pct: float | None, r_pct: float, margin_pct: float) -> float | None:
    """Lowest whole-rupee price whose real margin reaches margin_pct. None if not found up to 20x."""
    top = int(max(i.price, i.cost, 100) * 20)
    for p in range(max(1, int(i.cost * 0.5)), top + 1):
        if _net_per_delivered(p, i, c_pct, r_pct) >= margin_pct / 100 * p:
            return float(p)
    return None


def _return_limit(i: Inputs, c_pct: float | None, margin_pct: float) -> float | None:
    """Highest return rate (%) at which the real margin is still >= margin_pct.
    None = not reached even at 0% returns, or no limit below 99%."""
    a, b, fixed = _core(i.price, i, c_pct)
    m = margin_pct / 100 * i.price
    top = a - fixed - m
    den = a + b - m
    if top < 0 or den <= 0:
        return None
    r = top / den * 100
    return round(r, 2) if r < MAX_RETURN else None


def _lines(i: Inputs, c_pct: float | None, r_pct: float) -> list[Line]:
    p, r = i.price, r_pct / 100
    pk = _zero(i.packaging)
    a, b, fixed = _core(p, i, c_pct)
    out = [Line("Selling price", p, "you", sign="+")]
    if i.channel == "daraz":
        out += [
            Line(f"Daraz commission ({_zero(c_pct):g}%)", p * _zero(c_pct) / 100, "official", "agreement",
                 "Charged on the listed price including taxes. The category rate was recorded from Daraz's rate PDF "
                 "and not re-checked today."),
            Line("Payment fee (2.25%)", fees.payment_fee(p), "official", "policy"),
            Line("Item handling fee", fees.handling_fee_per_item(p), "official", "policy"),
            Line("Your cost per piece", i.cost, "you"),
            Line("Packaging", pk, "you"),
            Line("Delivery cost you pay", _zero(i.shipping), "you"),
            Line("Ads, shared over delivered pieces", fixed / (1 - r), "you"),
        ]
        ret_note = "Each returned order costs packaging plus delivery out and back. Returned goods are assumed resellable."
        ret_basis = "assumption"
    else:
        df = _zero(i.delivery_fee)
        if df:
            out.append(Line("Delivery fee the customer pays you", df, "you", sign="+"))
        pct, label, basis = direct_fee_pct(i)
        out += [
            Line(label, (p + df) * pct / 100, basis),
            Line("Your cost per piece", i.cost, "you"),
            Line("Packaging", pk, "you"),
            Line("Courier charge", _zero(i.courier), "you"),
            Line("Ads" + (" and website cost" if i.channel == "website" else "") + ", shared over delivered pieces",
                 fixed / (1 - r), "you"),
        ]
        if i.return_charge is None:
            ret_note, ret_basis = ("You did not give a return charge, so a return is assumed to cost the same as "
                                   "sending. Returned goods are assumed resellable."), "assumption"
        else:
            ret_note, ret_basis = "Packaging, courier out and your return charge. Returned goods are assumed resellable.", "you"
    out.append(Line(f"Cost of returned or refused orders ({r_pct:g}% of orders)", r / (1 - r) * b, ret_basis, note=ret_note))
    if i.tax_pct is not None:
        out.append(Line(f"Tax you entered ({i.tax_pct:g}% of price)", p * i.tax_pct / 100, "you"))
    return out


def _scenario(i: Inputs, c_pct: float | None, r_pct: float, basis: str) -> Scenario:
    p = i.price
    lines = _lines(i, c_pct, r_pct)
    net = sum(l.amount if l.sign == "+" else -l.amount for l in lines)
    assert abs(net - _net_per_delivered(p, i, c_pct, r_pct)) < 1e-6, "line items disagree with the model"
    delivered = i.quantity * (1 - r_pct / 100)
    return Scenario(
        commission_pct=c_pct, return_rate=r_pct, return_rate_basis=basis, lines=lines,
        net_per_piece=round(net, 2), real_margin=round(net / p * 100, 2),
        paper_margin=round((p - i.cost) / p * 100, 2),
        roi=round(net / i.cost * 100, 2) if i.cost > 0 else None,
        batch_net=round(net * delivered, 2),
        break_even_return_rate=_return_limit(i, c_pct, 0.0),
        return_rate_for_min_margin=_return_limit(i, c_pct, i.min_margin) if i.min_margin is not None else None,
        break_even_price=_price_search(i, c_pct, r_pct, 0.0),
        price_for_min_margin=_price_search(i, c_pct, r_pct, i.min_margin) if i.min_margin is not None else None,
    )


def price_table(i: Inputs, c_pct: float | None, r_pct: float, market_median: float | None = None) -> list[dict]:
    """What you keep at a few prices around yours (same costs and return rate)."""
    rows: dict[float, str] = {}
    for k in (0.8, 0.9, 1.1, 1.2):
        rows.setdefault(float(max(10, round(i.price * k / 10) * 10)), "")
    rows[float(i.price)] = "your price"
    if market_median:
        rows[float(market_median)] = (rows.get(float(market_median), "") + ", Daraz median").lstrip(", ")
    out = []
    for p in sorted(rows):
        net = _net_per_delivered(p, i, c_pct, r_pct)
        out.append({"price": p, "label": rows[p], "net": round(net, 2), "margin": round(net / p * 100, 2),
                    "roi": round(net / i.cost * 100, 2) if i.cost > 0 else None})
    return out


def evaluate(i: Inputs, market_median: float | None = None) -> Result:
    missing = []
    if i.price is None or i.price <= 0:
        missing.append("selling price")
    if i.cost is None or i.cost < 0:
        missing.append("cost per piece")
    if not i.quantity or i.quantity <= 0:
        missing.append("batch size")
    if i.min_margin is None:
        missing.append("your minimum margin")
    if i.channel == "daraz" and not i.commission_pcts:
        missing.append("Daraz commission rate for your category")
    if missing:
        return Result("cannot_judge", missing=missing, channel=i.channel,
                      verdict_reason="I will not guess these. Please give: " + ", ".join(missing) + ".")
    if i.return_rate is not None and not 0 <= i.return_rate <= MAX_RETURN:
        return Result("cannot_judge", missing=["return rate between 0 and 99%"], channel=i.channel,
                      verdict_reason="The return rate must be between 0% and 99%.")

    assumptions: list[str] = []
    not_included: list[str] = []
    if i.channel == "daraz":
        assumptions.append(f"A returned order costs packaging plus delivery out and back (back leg = "
                           f"{i.return_leg_factor:g}x the outward cost); returned goods can be resold.")
        unknown_costs = (("Packaging", i.packaging), ("Delivery cost", i.shipping), ("Ad budget", i.ads))
        if len(i.commission_pcts) > 1:
            assumptions.append("Your exact commission rate was not confirmed, so each possible rate is a scenario. "
                               "The first figures use the highest one.")
    else:
        assumptions.append("Returned goods can be resold." + (
            "" if i.return_charge is not None else " A return is assumed to cost the same as sending the parcel."))
        if i.payment_mode is None:
            assumptions.append("Payment mode was not given, so every order is treated as Cash on Delivery.")
        elif i.payment_mode == "mixed":
            assumptions.append("With mixed payments, every order is charged the higher of the COD fee and the gateway fee (the cautious case).")
        unknown_costs = [("Packaging", i.packaging), ("Courier charge", i.courier), ("Ad budget", i.ads)]
        mode = i.payment_mode or "cod"
        if mode in ("cod", "mixed"):
            unknown_costs.append(("Courier COD fee", i.cod_fee_pct))
        if i.channel == "website":
            unknown_costs.append(("Website cost", i.site_cost))
            if mode in ("prepaid", "mixed"):
                unknown_costs.append(("Payment gateway fee", i.gateway_pct))
    for name, v in unknown_costs:
        if v is None:
            not_included.append(f"{name} was unknown and is counted as Rs 0 here, so the real result is likely lower.")
    if i.tax_pct is None:
        not_included.append("Taxes (sales tax, income tax, withholding): no rate was given, so they are not in these numbers. This is not tax advice.")

    if i.return_rate is None:
        rates = [(r, "scenario") for r in RETURN_SCENARIOS]
        assumptions.append("You did not know your return rate, so 10% to 40% are shown as what-ifs, not predictions.")
    else:
        rates = [(i.return_rate, "you")]
    commissions = sorted(set(i.commission_pcts)) if i.channel == "daraz" else [None]
    scenarios = [_scenario(i, c, r, b) for c in commissions for r, b in rates]

    best = max(s.net_per_piece for s in scenarios)
    worst = min(s.real_margin for s in scenarios)
    if best <= 0:
        verdict, why = "STOP", "Even in the best case I tested, you keep nothing per piece after fees, costs and returns."
    elif worst >= i.min_margin:
        verdict, why = "BUILD", f"In every case I tested, your real margin stays at or above your own minimum of {i.min_margin:g}%."
    else:
        verdict, why = "REFINE", (f"You can make money in some cases, but in the weakest case tested your real margin is "
                                  f"{worst:g}%, below your own minimum of {i.min_margin:g}%.")
    res = Result("ok", verdict, why, scenarios, [], assumptions, not_included, i.channel)
    h = res.headline
    res.price_table = price_table(i, h.commission_pct, h.return_rate, market_median)
    return res


def from_intake(values: dict[str, dict], commission_pcts: list[float], channel: str = "daraz") -> Inputs | None:
    """Build Inputs for one channel from intake.collected_inputs(). None if a required value is missing."""
    def v(key):
        item = values.get(key) or {}
        return item.get("value") if item.get("status") != "unknown" else None

    price, cost, qty = v("price"), v("cost"), v("quantity")
    if price is None or cost is None or qty is None:
        return None
    pay = (values.get("payment_mode") or {})
    payment_mode = pay.get("value") if pay.get("status") in ("given", "estimate") else None  # assumed -> labelled in calc
    return Inputs(price=float(price), cost=float(cost), quantity=int(qty), commission_pcts=list(commission_pcts),
                  channel=channel, packaging=v("packaging"), shipping=v("shipping"), ads=v("ads"),
                  return_rate=v("return_rate"), min_margin=v("min_margin"), tax_pct=v("tax_pct"),
                  payment_mode=payment_mode, courier=v("courier"), cod_fee_pct=v("cod_fee"),
                  return_charge=v("return_charge"), delivery_fee=v("delivery_fee"), gateway_pct=v("gateway"),
                  site_cost=v("site_cost"))
