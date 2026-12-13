"""Runs the whole check after the interview: market scan, risk scan, calculator, report.

Each step is a plain function call in a fixed order (code decides the order, not an AI agent).
A failed step becomes a visible 'could not verify' note; it never becomes an invented number.
"""
from __future__ import annotations

from typing import Callable

from . import calc, fees, market, report, risks

Progress = Callable[[str], None]


def commission_options(values: dict, override: float | None) -> tuple[list[float], str]:
    """(percentages, explanation). An override from the seller wins; otherwise recorded category candidates."""
    if override is not None:
        return [override], "Commission rate given by you."
    cat = (values.get("category") or {})
    text = cat.get("value") if cat.get("status") in ("given", "estimate") else None
    product = (values.get("product") or {}).get("value") or ""
    cands = fees.commission_candidates(f"{text or ''} {product}")
    pcts = sorted({c["pct"] for c in cands})
    return pcts, "; ".join(f"{c['category']} {c['pct']:g}%" for c in cands)


def run(values: dict, commission_override: float | None = None, progress: Progress = lambda m: None,
        scan_fn=market.scan_market, risk_fn=risks.scan_risks) -> dict:
    product = (values.get("product") or {}).get("value") or "your product"

    progress("Reading live Daraz prices with Olostep...")
    scan, market_error = None, None
    try:
        scan = scan_fn(product)
    except Exception as exc:  # network, key, quota: report it, do not hide it
        market_error = f"Market scan failed ({type(exc).__name__})."

    progress("Reading seller discussions with Olostep...")
    risk, risk_error = None, None
    try:
        risk = risk_fn()
    except Exception as exc:
        risk_error = f"Risk search failed ({type(exc).__name__})."

    progress("Calculating what you keep...")
    pcts, _ = commission_options(values, commission_override)
    inputs = calc.from_intake(values, pcts)
    if inputs is None:
        res = calc.Result("cannot_judge", missing=["price, cost or batch size"],
                          verdict_reason="I will not guess these. Please give: price, cost per piece and batch size.")
    else:
        res = calc.evaluate(inputs)
        if not pcts:
            res.verdict_reason = ("I could not match your category to a Daraz commission rate. Reply with **commission 15** "
                                  "(use the % shown for your category in Seller Center) and I will run the check again.")

    progress("Writing the report...")
    md = report.build_report(product, values, res, scan, risk, market_error, risk_error)
    return {"markdown": md, "verdict": res.verdict, "status": res.status}
