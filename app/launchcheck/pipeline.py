"""Runs the whole check after the interview: market scan, risk scan, calculator, report.

Each step is a plain function call in a fixed order (code decides the order, not an AI agent).
A failed step becomes a visible 'could not verify' note; it never becomes an invented number.
"""
from __future__ import annotations

import inspect
from typing import Callable

from . import calc, fees, market, report, risks

Progress = Callable[[str], None]
STEPS = ("Reading live Daraz prices", "Reading seller discussions", "Calculating what you keep", "Writing the report")
COMPARE_CHANNELS = ("daraz", "social", "website")


def commission_options(values: dict, override: float | None) -> tuple[list[float], str]:
    """(percentages, explanation). An override from the seller wins; otherwise recorded category candidates."""
    if override is not None:
        return [override], "Commission rate given by you."
    cat = values.get("category") or {}
    text = cat.get("value") if cat.get("status") in ("given", "estimate") else None
    product = (values.get("product") or {}).get("value") or ""
    cands = fees.commission_candidates(f"{text or ''} {product}")
    pcts = sorted({c["pct"] for c in cands})
    return pcts, "; ".join(f"{c['category']} {c['pct']:g}%" for c in cands)


def _evaluate(values: dict, channel: str, pcts: list[float], median: float | None) -> calc.Result:
    inputs = calc.from_intake(values, pcts if channel == "daraz" else [], channel)
    if inputs is None:
        return calc.Result("cannot_judge", missing=["price, cost or batch size"], channel=channel,
                           verdict_reason="I will not guess these. Please give: price, cost per piece and batch size.")
    res = calc.evaluate(inputs, market_median=median)
    if channel == "daraz" and not pcts:
        res.verdict_reason = ("I could not match your category to a Daraz commission rate. Reply with commission 15 "
                              "(use the % shown for your category in Seller Center) and I will run the check again.")
    return res


def _call_risk(risk_fn, channel: str):
    """Pass channel-specific queries when the risk function accepts them (test doubles may not)."""
    try:
        accepts = "queries" in inspect.signature(risk_fn).parameters
    except (TypeError, ValueError):
        accepts = False
    return risk_fn(queries=risks.queries_for(channel)) if accepts else risk_fn()


def run(values: dict, commission_override: float | None = None, progress: Progress = lambda m: None,
        scan_fn=market.scan_market, risk_fn=risks.scan_risks, channel: str | None = None) -> dict:
    channel = channel or (values.get("channel") or {}).get("value") or "daraz"
    if channel not in ("daraz", "social", "website", "compare"):
        channel = "daraz"
    product = (values.get("product") or {}).get("value") or "your product"

    progress(STEPS[0])
    scan, market_error = None, None
    try:
        scan = scan_fn(product)
    except Exception as exc:  # network, key, quota: report it, never hide it, never leak details
        market_error = f"Market scan failed ({type(exc).__name__})."

    progress(STEPS[1])
    risk, risk_error = None, None
    try:
        risk = _call_risk(risk_fn, channel)
    except Exception as exc:
        risk_error = f"Risk search failed ({type(exc).__name__})."

    progress(STEPS[2])
    pcts, _ = commission_options(values, commission_override)
    median = scan.stats.get("median") if scan and scan.stats else None
    channels = COMPARE_CHANNELS if channel == "compare" else (channel,)
    results = {ch: _evaluate(values, ch, pcts, median) for ch in channels}

    progress(STEPS[3])
    out = report.build(report.ReportInput(product=product, channel=channel, results=results, values=values,
                                          scan=scan, risk=risk, market_error=market_error, risk_error=risk_error))
    first = results[channels[0]]
    out.update({"verdict": first.verdict, "status": first.status,
                "verdicts": {ch: r.verdict for ch, r in results.items()}})
    return out
