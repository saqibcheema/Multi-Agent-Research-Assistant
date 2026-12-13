"""Daraz fee table loader. Numbers live in data/fees.json, each with a source and a status.

Pure functions only: no network, no AI. Anything not verified is returned as None so the
caller must ask the seller or show a labelled scenario instead of guessing.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

FEES_PATH = Path(__file__).resolve().parents[2] / "data" / "fees.json"


@lru_cache(maxsize=1)
def load_fees() -> dict:
    with FEES_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def source_url(key: str) -> str:
    return load_fees()["sources"][key]["url"]


def payment_fee(order_value: float) -> float:
    """Payment fee (2.25% of order value)."""
    return round(order_value * load_fees()["payment_fee_pct"]["value"] / 100, 2)


def handling_fee_per_item(price: float) -> float:
    """Item handling fee for one item at this price. Exactly the ambiguous price uses the higher bracket."""
    hf = load_fees()["handling_fee"]
    if price < 0:
        raise ValueError("price must not be negative")
    brackets = hf["brackets"]
    if price == hf["ambiguous_price"]:
        idx = next(i for i, b in enumerate(brackets) if b["up_to"] == price)
        return float(brackets[idx + 1]["fee"])
    for b in brackets:
        if b["up_to"] is None or price <= b["up_to"]:
            return float(b["fee"])
    raise AssertionError("unreachable: last bracket has no upper limit")


def handling_fee(price: float, items: int = 1) -> float:
    if items < 0:
        raise ValueError("items must not be negative")
    return handling_fee_per_item(price) * items


def pickup_fee(bulky: bool = False) -> float:
    pf = load_fees()["pickup_fee"]
    return float(pf["per_package_bulky_8kg_and_over"] if bulky else pf["per_package_non_bulky"])


def commission_candidates(category_text: str) -> list[dict]:
    """Possible commission rows for a category the seller typed. UNVERIFIED today: caller must confirm with the seller."""
    text = (category_text or "").lower()
    out = []
    for row in load_fees()["commission"]["rates"]:
        if any(k in text for k in row["keywords"]):
            out.append({"category": row["category"], "pct": row["pct"]})
    return out


def tax_rates() -> dict:
    """VAT/withholding: None unless the seller supplies them (never defaulted)."""
    t = load_fees()["taxes"]
    return {"vat_on_daraz_fees_pct": t["vat_on_daraz_fees_pct"], "withholding_tax_pct": t["withholding_tax_pct"], "status": t["status"]}
