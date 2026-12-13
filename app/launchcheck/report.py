"""Build the final report as Markdown. Numbers come from calc.py and fees.json; links only from sources
that Olostep returned in this run or the official fee sources. Everything from the web is escaped."""
from __future__ import annotations

import html
import re
from datetime import date
from urllib.parse import urlparse

from . import calc, fees
from .intake import ASSUMPTIONS
from .market import MarketScan
from .risks import CATEGORIES, has_statistic

MAX_QUOTES_PER_CATEGORY = 2
_MD_SPECIAL = re.compile(r"([\\`*_\[\]|<>~])")
_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")


def esc(text: str) -> str:
    """Make untrusted text safe to place in Markdown: no HTML, no links, no formatting."""
    t = html.escape(" ".join(str(text).split()), quote=False)
    return _MD_SPECIAL.sub(r"\\\1", t)


def rs(x: float | None) -> str:
    if x is None:
        return "n/a"
    sign = "-" if x < 0 else ""
    x = abs(x)
    return f"{sign}Rs {x:,.0f}" if abs(x - round(x)) < 0.005 else f"{sign}Rs {x:,.2f}"


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:g}%"


def btn(label: str, url: str, allowed: set[str]) -> str:
    """A source button: short label, full URL in the link (shown on hover, opens in a new tab in the UI)."""
    allowed.add(url)
    return f"[{esc(label)[:48]}]({url})"


def source_label(url: str, title: str = "") -> str:
    host = (urlparse(url).hostname or "").removeprefix("www.")
    m = re.search(r"/r/([^/]+)/", url)
    if m:
        return f"r/{m.group(1)}"
    return host or "source"


def guard_links(markdown_text: str, allowed: set[str]) -> str:
    """Last line of defence: any link that is not in `allowed` is replaced by its plain text."""
    def fix(m: re.Match) -> str:
        return m.group(0) if m.group(2) in allowed else f"{m.group(1)} (link removed: not a source from this run)"
    return _LINK_RE.sub(fix, markdown_text)


def _verdict_icon(v: str) -> str:
    return {"BUILD": "BUILD", "REFINE": "REFINE", "STOP": "STOP"}[v]


def _waterfall(s: calc.Scenario, allowed: set[str]) -> list[str]:
    basis = {"official": "Daraz rule", "you": "you told me", "assumption": "assumption"}
    out = ["| Line | Per delivered piece | Where it comes from |", "|---|---:|---|"]
    for n, l in enumerate(s.lines):
        sign = "" if n == 0 else "- "
        src = basis[l.basis]
        if l.source:
            src += " " + btn("source", fees.source_url(l.source), allowed)
        out.append(f"| {esc(l.label)} | {sign}{rs(l.amount)} | {src} |")
    out.append(f"| **What you keep** | **{rs(s.net_per_piece)}** ({pct(s.real_margin)} of price) | calculated |")
    return out


def build_report(product: str, values: dict, res: calc.Result, scan: MarketScan | None,
                 risk: dict | None, market_error: str | None = None, risk_error: str | None = None,
                 today: str | None = None) -> str:
    allowed: set[str] = set()
    today = today or date.today().isoformat()
    L: list[str] = [f"# LaunchCheck PK: {esc(product)}", "",
                    f"_Checked on {today}. Daraz Pakistan only. Not financial or tax advice._", ""]
    unverified: list[str] = []

    if res.status != "ok":
        L += ["## I cannot give a verdict yet", "", esc(res.verdict_reason), "",
              "Nothing was guessed. Give me the missing item and I will run the check again.", ""]
        unverified += [f"Missing input: {m}" for m in res.missing]
    else:
        L += [f"## Verdict: {_verdict_icon(res.verdict)}", "", esc(res.verdict_reason), ""]
        s = res.scenarios[len(res.scenarios) // 2] if len(res.scenarios) > 1 else res.scenarios[0]
        what_if = len(res.scenarios) > 1
        L += ["## What you really keep per piece", ""]
        if what_if:
            L += [f"_Shown for commission {pct(s.commission_pct)} and a return rate of {pct(s.return_rate)}. "
                  f"These are what-ifs, not predictions. All cases are in the table below._", ""]
        L += _waterfall(s, allowed) + [""]
        L += ["## Paper margin vs real margin", "",
              f"- Paper margin (price minus your cost only): **{pct(s.paper_margin)}**",
              f"- Real margin after Daraz fees, shipping and returns: **{pct(s.real_margin)}**",
              f"- If you ship this batch and returns match this case, you keep about **{rs(s.batch_net)}** in total.",
              f"- Returns stop being profitable above **{pct(s.break_even_return_rate)}** "
              f"(at that point you keep Rs 0 per piece)."]
        if s.return_rate_for_min_margin is not None:
            L.append(f"- Your own minimum margin is still met up to a return rate of **{pct(s.return_rate_for_min_margin)}**.")
        elif values.get("min_margin", {}).get("value") is not None:
            L.append("- Your own minimum margin is not met even with no returns at this price.")
        if s.break_even_price is not None:
            L.append(f"- The lowest price where you break even in this case: **{rs(s.break_even_price)}**.")
        if s.price_for_min_margin is not None:
            L.append(f"- The lowest price that reaches your minimum margin in this case: **{rs(s.price_for_min_margin)}**.")
        L.append("")
        if what_if or len(res.scenarios) > 1:
            L += ["## What-if table", "", "| Commission | Return rate | You keep per piece | Real margin |", "|---:|---:|---:|---:|"]
            for sc in res.scenarios:
                tag = "" if sc.return_rate_basis == "you" else " (what-if)"
                L.append(f"| {pct(sc.commission_pct)} | {pct(sc.return_rate)}{tag} | {rs(sc.net_per_piece)} | {pct(sc.real_margin)} |")
            L.append("")

    # Market
    L += ["## The market on Daraz today", ""]
    if scan and scan.stats:
        st = scan.stats
        L.append(f"I read {st['count']} relevant listings from the Daraz search page "
                 f"{btn('Daraz search', scan.search_url, allowed)}.")
        L.append("")
        L.append(f"- Listed prices: lowest {rs(st['min'])}, middle half {rs(st['p25'])} to {rs(st['p75'])}, "
                 f"median {rs(st['median'])}, highest {rs(st['max'])}.")
        mine = values.get("price", {}).get("value")
        if mine is not None:
            where = ("below the middle half" if mine < st["p25"] else "above the middle half" if mine > st["p75"]
                     else "inside the middle half")
            L.append(f"- Your price {rs(mine)} sits {where} of these listings.")
        sold = sorted((l for l in scan.listings if l.units_sold), key=lambda l: -l.units_sold)[:3]
        if sold:
            L.append("- Listings with the most units sold shown on the page (a running total, not monthly demand): " + ", ".join(
                f"{btn(l.title[:30] + '...' if len(l.title) > 30 else l.title, l.url, allowed)} ({l.units_sold:,} sold at {rs(l.price)})" for l in sold))
        L += [f"- {esc(n)}" for n in scan.notes if "cache" not in n.lower()]
        L.append("- Listed prices are what sellers ask, not what they earn. I do not estimate competitors' profit.")
    else:
        L.append("I could not read market prices this time. " + esc(market_error or "No listings found.") + " Not found; nothing is assumed.")
        unverified.append("Competitor prices on Daraz")
    L.append("")

    # Risks
    L += ["## What people say about the risks (Reddit, anecdotal)", ""]
    if risk and risk.get("findings"):
        L += ["_These are individual posts. They show what people report, not how common it is. "
              "Some may be about buyers or older rules._", ""]
        per: dict[str, int] = {}
        for f in risk["findings"]:
            if has_statistic(f["quote"]) or per.get(f["category"], 0) >= MAX_QUOTES_PER_CATEGORY or f["category"] not in CATEGORIES:
                continue
            per[f["category"]] = per.get(f["category"], 0) + 1
            when = f" ({f['published_at'][:10]})" if f.get("published_at") else ""
            L.append(f"- **{esc(CATEGORIES[f['category']])}:** \"{esc(f['quote'])}\" {btn(source_label(f['url']), f['url'], allowed)}{when}")
    else:
        L.append("No verified seller-risk posts were found this time. " + esc(risk_error or "") + " Not found; nothing is assumed.")
        unverified.append("What sellers report about returns and COD")
    L.append("")

    # Not verified + assumptions
    unverified += [
        "Your exact Daraz commission rate. The category rates were recorded from Daraz's official rate PDF earlier and could not be re-checked today.",
        "Sales tax, income tax and withholding tax on your sales. No official rate was found, so none is applied unless you gave one.",
        "Courier charges and Daraz pickup fees for your city and parcel size, apart from what you told me.",
    ]
    L += ["## What I could not verify", ""] + [f"- {esc(u)}" for u in unverified]
    if res.not_included:
        L += [f"- {esc(n)}" for n in res.not_included]
    L.append("")
    assumed = [esc(ASSUMPTIONS[k][1]) for k, v in values.items() if v.get("status") == "assumed" and k in ASSUMPTIONS]
    if res.assumptions or assumed:
        L += ["## Assumptions I made", ""] + [f"- {esc(a)}" for a in res.assumptions]
        L += [f"- {a}" for a in assumed if a]
        L.append("")

    L += ["## Official sources for the fee rules", "",
          f"- {btn('Daraz Payment Policy', fees.source_url('policy'), allowed)}: payment fee 2.25%, item handling fee, penalties, pickup fees.",
          f"- {btn('Daraz Marketplace Agreement', fees.source_url('agreement'), allowed)}: commission is charged on the price including taxes.",
          f"- {btn('Daraz commission page', fees.source_url('commission_page'), allowed)}: where category commission rates are published.",
          ""]
    return guard_links("\n".join(L), allowed)
