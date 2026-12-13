"""The final report, rendered three ways from the same data: HTML (in the app), Markdown (PDF/MD download)
and CSV (spreadsheet download).

Safety rules enforced here, in code:
  * Numbers come only from calc.py results and data/fees.json. Nothing here computes or invents a figure.
  * A link can only point to a URL registered in this run's source list (official Daraz pages, the Daraz
    search page Olostep read, listings found on it, Reddit posts Olostep returned). Anything else is dropped.
  * All text from the web or from the seller is escaped (HTML and Markdown), so it cannot inject links,
    markup or scripts. CSV cells are protected against spreadsheet formula injection.
"""
from __future__ import annotations

import csv
import html
import io
import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlparse

from . import calc, fees
from .intake import ASSUMPTIONS
from .market import MarketScan
from .risks import CATEGORIES, has_statistic

MAX_QUOTES_PER_CATEGORY = 2
MAX_QUOTES = 6
_MD_SPECIAL = re.compile(r"([\\`*_\[\]|<>~])")
_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
VERDICT_WORD = {"BUILD": "Build it", "REFINE": "Refine first", "STOP": "Stop here"}
CHANNEL_LABEL = {"daraz": "Daraz", "social": "Instagram / Facebook / WhatsApp", "website": "Own website",
                 "compare": "Daraz vs social vs own website"}
KIND_LABEL = {"official": "Official Daraz page", "search": "Daraz search page, read live with Olostep",
              "listing": "Daraz listing on that search page", "reddit": "Reddit post, found with Olostep search"}


# ---------------------------------------------------------------- helpers

def esc(text) -> str:
    """Make untrusted text safe inside Markdown: no HTML, no links, no formatting."""
    t = html.escape(" ".join(str(text).split()), quote=False)
    return _MD_SPECIAL.sub(r"\\\1", t)


def h(text) -> str:
    """Escape for HTML text and attribute values."""
    return html.escape(" ".join(str(text).split()), quote=True)


def rs(x: float | None, sign: str = "") -> str:
    """Rupee amount. sign='-' shows a cost as '− Rs 20'; negative numbers always get a minus."""
    if x is None:
        return "n/a"
    neg = x < 0 or sign == "-"
    x = abs(x)
    body = f"{x:,.0f}" if abs(x - round(x)) < 0.005 else f"{x:,.2f}"
    return ("− " if neg else "") + f"Rs {body}"


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:g}%"


def day(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return ""
    return f"{d.day} {d.strftime('%b %Y')}"


def domain(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


def reddit_label(url: str) -> str:
    m = re.search(r"/r/([^/]+)/", url)
    return f"r/{m.group(1)}" if m else domain(url)


def csv_cell(v) -> str:
    """Stop spreadsheet formula injection: text starting with = + - @ (or tab/CR) gets a leading quote.
    Plain numbers (including negative ones) are left alone."""
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r") and not re.fullmatch(r"-?\d+(\.\d+)?", s):
        return "'" + s
    return s


def guard_links(markdown_text: str, allowed: set[str]) -> str:
    """Last line of defence for Markdown: any link not in `allowed` is replaced by its plain text."""
    def fix(m: re.Match) -> str:
        return m.group(0) if m.group(2) in allowed else f"{m.group(1)} (link removed: not a source from this run)"
    return _LINK_RE.sub(fix, markdown_text)


@dataclass
class Source:
    n: int
    url: str
    title: str
    kind: str


@dataclass
class Sources:
    """Numbered source list. The only way a link gets into the HTML report."""
    items: list[Source] = field(default_factory=list)

    def add(self, url: str, title: str, kind: str) -> Source:
        for s in self.items:
            if s.url == url:
                return s
        if not str(url).startswith(("https://", "http://")):
            raise ValueError("only web links can be sources")
        src = Source(len(self.items) + 1, url, title, kind)
        self.items.append(src)
        return src

    @property
    def allowed(self) -> set[str]:
        return {s.url for s in self.items}

    @staticmethod
    def fn_html(src: Source) -> str:
        """Footnote marker: a small number; hover/focus shows title and full URL; click opens a new tab."""
        return (f'<sup class="lc-fn-wrap"><a class="lc-fn" href="{h(src.url)}" data-title="{h(src.title)}" '
                f'data-url="{h(src.url)}" aria-label="Source {src.n}: {h(src.title)}">{src.n}</a></sup>')

    @staticmethod
    def link_html(src: Source, text: str, cls: str = "lc-link") -> str:
        return (f'<a class="{cls}" href="{h(src.url)}" data-title="{h(src.title)}" data-url="{h(src.url)}">'
                f"{h(text)}</a>")


# ---------------------------------------------------------------- report data

@dataclass
class ReportInput:
    product: str
    channel: str                     # daraz | social | website | compare
    results: dict[str, calc.Result]  # one per analysed channel
    values: dict
    scan: MarketScan | None = None
    risk: dict | None = None
    market_error: str | None = None
    risk_error: str | None = None
    today: str = ""


def _official(src: Sources, key: str) -> Source:
    meta = fees.load_fees()["sources"][key]
    return src.add(meta["url"], meta["title"], "official")


def _quotes(risk: dict | None) -> list[dict]:
    out, per = [], {}
    for f in (risk or {}).get("findings", []):
        cat = f.get("category")
        if cat not in CATEGORIES or has_statistic(f.get("quote", "")) or per.get(cat, 0) >= MAX_QUOTES_PER_CATEGORY:
            continue
        if not str(f.get("url", "")).startswith(("https://", "http://")):
            continue
        per[cat] = per.get(cat, 0) + 1
        out.append(f)
        if len(out) >= MAX_QUOTES:
            break
    return out


def _unverified(ri: ReportInput) -> list[str]:
    out = []
    if "daraz" in ri.results:
        out.append("Your exact Daraz commission rate. Category rates were recorded from Daraz's official rate PDF "
                   "earlier and could not be re-checked today.")
    if any(c in ri.results for c in ("social", "website")):
        out.append("Courier, COD and payment-gateway charges. Couriers do not publish one standard rate, so only the "
                   "numbers you gave are used.")
    out.append("Sales tax, income tax and withholding tax. No official rate was found, so none is applied unless you "
               "gave one.")
    if not (ri.scan and ri.scan.stats):
        out.append("Prices of similar products on Daraz (the market scan did not return listings this time).")
    if not _quotes(ri.risk):
        out.append("What sellers report about returns and Cash on Delivery (no verified posts this time).")
    return out


def _notes(ri: ReportInput) -> tuple[list[str], list[str]]:
    """(assumptions, not_included), de-duplicated, across all channels."""
    assumptions, not_included = [], []
    for ch, res in ri.results.items():
        tag = f"{CHANNEL_LABEL[ch]}: " if len(ri.results) > 1 else ""
        for a in res.assumptions:
            if tag + a not in assumptions:
                assumptions.append(tag + a)
        for n in res.not_included:
            if tag + n not in not_included:
                not_included.append(tag + n)
    for k, v in ri.values.items():
        if v.get("status") == "assumed" and k in ASSUMPTIONS and k != "channel":
            assumptions.append(ASSUMPTIONS[k][1])
    return assumptions, not_included


def _headline_caption(res: calc.Result) -> str:
    s = res.headline
    bits = []
    if s.return_rate_basis == "scenario":
        bits.append(f"at a {pct(s.return_rate)} return rate (a what-if, not a prediction)")
    else:
        bits.append(f"at your {pct(s.return_rate)} return rate")
    if s.commission_pct is not None and len({x.commission_pct for x in res.scenarios}) > 1:
        bits.append(f"{pct(s.commission_pct)} commission (the higher possible rate)")
    return "Per delivered piece, " + " and ".join(bits) + "."


def best_channel_sentence(results: dict[str, calc.Result]) -> str:
    ok = [(ch, r.headline) for ch, r in results.items() if r.status == "ok"]
    if len(ok) < 2:
        return ""
    ok.sort(key=lambda x: -x[1].net_per_piece)
    (best, b), (second, s2) = ok[0], ok[1]
    diff = b.net_per_piece - s2.net_per_piece
    if abs(diff) < 0.5:
        return f"In your numbers, {CHANNEL_LABEL[best]} and {CHANNEL_LABEL[second]} leave you about the same per piece."
    return (f"In your numbers, {CHANNEL_LABEL[best]} leaves you {rs(diff)} more per delivered piece than "
            f"{CHANNEL_LABEL[second]}. The same return rate is used for every channel; in real life it differs.")


# ---------------------------------------------------------------- HTML

def _receipt_html(res: calc.Result, src: Sources, title: str) -> str:
    s = res.headline
    rows = []
    for n, l in enumerate(s.lines):
        fn = src.fn_html(_official(src, l.source)) if l.source else ""
        cls = "lc-row is-plus" if (l.sign == "+" and n > 0) else "lc-row"
        tag = ' <span class="lc-tag">assumption</span>' if l.basis == "assumption" else ""
        amount = rs(l.amount, "-" if l.sign == "-" else "")
        if l.sign == "+" and n > 0:
            amount = "+ " + amount
        rows.append(f'<div class="{cls}"><span class="lc-row-label">{h(l.label)}{tag}{fn}</span>'
                    f'<span class="lc-leader" aria-hidden="true"></span>'
                    f'<span class="lc-row-amt">{h(amount)}</span></div>')
    v = res.verdict.lower()
    return (
        '<div class="lc-receipt"><div class="lc-receipt-paper">'
        f'<div class="lc-receipt-head"><span>LaunchCheck PK</span><span>{h(title)}</span></div>'
        '<div class="lc-receipt-sub">Per delivered piece</div>'
        + "".join(rows) +
        '<div class="lc-row lc-total"><span class="lc-row-label">You keep</span>'
        f'<span class="lc-leader" aria-hidden="true"></span><span class="lc-row-amt">{h(rs(s.net_per_piece))}</span></div>'
        f'<div class="lc-receipt-foot"><span>Real margin {h(pct(s.real_margin))}</span>'
        f'<span>Return on cost {h(pct(s.roi))}</span></div>'
        f'<div class="lc-stamp lc-stamp-{v}" role="img" aria-label="Verdict: {h(res.verdict)}">{h(res.verdict)}</div>'
        '</div></div>'
    )


def _kpis_html(s: calc.Scenario) -> str:
    items = [("You keep per piece", rs(s.net_per_piece)), ("Real margin", pct(s.real_margin)),
             ("Return on your cost", pct(s.roi)),
             ("Returns can reach", pct(s.break_even_return_rate) if s.break_even_return_rate is not None else "n/a")]
    return '<dl class="lc-kpis">' + "".join(
        f'<div class="lc-kpi"><dt>{h(k)}</dt><dd>{h(v)}</dd></div>' for k, v in items) + "</dl>"


def _verdict_html(res: calc.Result, src: Sources, channel: str) -> str:
    if res.status != "ok":
        miss = "".join(f"<li>{h(m)}</li>" for m in res.missing)
        return (f'<section class="lc-block lc-cannot"><p class="lc-eyebrow">{h(CHANNEL_LABEL[channel])}</p>'
                f'<h2 class="lc-h2">Not enough to judge yet</h2><p class="lc-lede">{h(res.verdict_reason)}</p>'
                f'<ul class="lc-list">{miss}</ul><p class="lc-muted">Nothing was guessed. Give me the missing item and '
                'I will run the check again.</p></section>')
    v = res.verdict.lower()
    return (
        '<section class="lc-block lc-hero-result">'
        f'{_receipt_html(res, src, CHANNEL_LABEL[channel])}'
        '<div class="lc-verdict-copy"><p class="lc-eyebrow">Verdict</p>'
        f'<h2 class="lc-verdict-word lc-v-{v}">{h(VERDICT_WORD[res.verdict])}</h2>'
        f'<p class="lc-lede">{h(res.verdict_reason)}</p>{_kpis_html(res.headline)}'
        f'<p class="lc-caption">{h(_headline_caption(res))}</p></div></section>'
    )


def _table_html(head: list[str], rows: list[list[str]], num_cols: set[int], highlight: set[int] = frozenset()) -> str:
    th = "".join(f'<th class="{"num" if i in num_cols else ""}">{h(c)}</th>' for i, c in enumerate(head))
    trs = []
    for r_i, r in enumerate(rows):
        cls = ' class="is-mine"' if r_i in highlight else ""
        tds = "".join(f'<td class="{"num" if i in num_cols else ""}">{h(c)}</td>' for i, c in enumerate(r))
        trs.append(f"<tr{cls}>{tds}</tr>")
    return (f'<div class="lc-table-wrap"><table class="lc-table"><thead><tr>{th}</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table></div>')


def _details_html(res: calc.Result, values: dict) -> str:
    s = res.headline
    facts = [
        ("Paper margin (price minus your cost only)", pct(s.paper_margin)),
        ("Real margin after fees, delivery and returns", pct(s.real_margin)),
        ("If the whole batch ships like this, you keep", rs(s.batch_net)),
        ("Returns stop being profitable above",
         pct(s.break_even_return_rate) if s.break_even_return_rate is not None else "no limit below 99%"),
    ]
    if values.get("min_margin", {}).get("value") is not None:
        facts.append(("Your own minimum margin holds up to a return rate of",
                      pct(s.return_rate_for_min_margin) if s.return_rate_for_min_margin is not None else "not met even at 0%"))
    if s.break_even_price is not None:
        facts.append(("Lowest price that breaks even", rs(s.break_even_price)))
    if s.price_for_min_margin is not None:
        facts.append(("Lowest price that reaches your minimum margin", rs(s.price_for_min_margin)))
    out = ['<section class="lc-block"><h3 class="lc-h3">How the margin shrinks</h3><dl class="lc-facts">']
    out += [f'<div class="lc-fact"><dt>{h(k)}</dt><dd>{h(v)}</dd></div>' for k, v in facts]
    out.append("</dl></section>")
    if len(res.scenarios) > 1:
        rows, mine = [], set()
        for n, sc in enumerate(res.scenarios):
            tag = "" if sc.return_rate_basis == "you" else " (what-if)"
            c = pct(sc.commission_pct) if sc.commission_pct is not None else "none"
            rows.append([c, pct(sc.return_rate) + tag, rs(sc.net_per_piece), pct(sc.real_margin), pct(sc.roi)])
            if sc is s:
                mine.add(n)
        out.append('<section class="lc-block"><h3 class="lc-h3">What if returns or commission change</h3>'
                   + _table_html(["Commission", "Returns", "You keep / piece", "Real margin", "Return on cost"],
                                 rows, {2, 3, 4}, mine) + "</section>")
    if res.price_table:
        rows, mine = [], set()
        for n, r in enumerate(res.price_table):
            rows.append([rs(r["price"]) + (f" ({r['label']})" if r["label"] else ""), rs(r["net"]),
                         pct(r["margin"]), pct(r["roi"])])
            if "your price" in r["label"]:
                mine.add(n)
        out.append('<section class="lc-block"><h3 class="lc-h3">What if you change the price</h3>'
                   '<p class="lc-muted">Same costs and the same return rate as above.</p>'
                   + _table_html(["Price", "You keep / piece", "Real margin", "Return on cost"], rows, {1, 2, 3}, mine)
                   + "</section>")
    return "".join(out)


def _compare_html(results: dict[str, calc.Result], src: Sources, values: dict) -> str:
    cards = []
    for ch, res in results.items():
        if res.status != "ok":
            cards.append(f'<div class="lc-card"><p class="lc-eyebrow">{h(CHANNEL_LABEL[ch])}</p>'
                         f'<p class="lc-card-word">Not enough data</p><p class="lc-muted">{h(res.verdict_reason)}</p></div>')
            continue
        s = res.headline
        v = res.verdict.lower()
        be = pct(s.break_even_return_rate) if s.break_even_return_rate is not None else "n/a"
        cards.append(
            f'<div class="lc-card"><div class="lc-card-top"><p class="lc-eyebrow">{h(CHANNEL_LABEL[ch])}</p>'
            f'<span class="lc-stamp lc-stamp-{v} lc-stamp-sm">{h(res.verdict)}</span></div>'
            f'<p class="lc-card-big">{h(rs(s.net_per_piece))}</p><p class="lc-card-unit">kept per delivered piece</p>'
            f'<dl class="lc-mini"><div><dt>Real margin</dt><dd>{h(pct(s.real_margin))}</dd></div>'
            f'<div><dt>Return on cost</dt><dd>{h(pct(s.roi))}</dd></div>'
            f'<div><dt>Returns can reach</dt><dd>{h(be)}</dd></div></dl></div>')
    sentence = best_channel_sentence(results)
    out = ['<section class="lc-block"><p class="lc-eyebrow">Side by side</p>'
           '<h2 class="lc-h2">Where this product pays best</h2>'
           f'<div class="lc-cards">{"".join(cards)}</div>'
           + (f'<p class="lc-lede">{h(sentence)}</p>' if sentence else "") + "</section>"]
    for ch, res in results.items():
        if res.status != "ok":
            continue
        out.append(f'<details class="lc-details"><summary>Full receipt and what-ifs: {h(CHANNEL_LABEL[ch])}</summary>'
                   f'{_verdict_html(res, src, ch)}{_details_html(res, values)}</details>')
    return "".join(out)


def _market_html(ri: ReportInput, src: Sources) -> str:
    scan = ri.scan
    title = "What similar products sell for on Daraz"
    if not (scan and scan.stats):
        reason = ri.market_error or "No listings could be read."
        return (f'<section class="lc-block"><h3 class="lc-h3">{title}</h3><p class="lc-muted">{h(reason)} '
                'Not found; nothing is assumed.</p></section>')
    st = scan.stats
    s_src = src.add(scan.search_url, f'Daraz search: "{scan.query}"', "search")
    lo, hi = st["min"], st["max"]
    span = max(hi - lo, 1)

    def pos(x):
        return max(0.0, min(100.0, (x - lo) / span * 100))

    mine = ri.values.get("price", {}).get("value")
    you, where = "", ""
    if mine is not None:
        where = ("below the middle half" if mine < st["p25"] else "above the middle half" if mine > st["p75"]
                 else "inside the middle half")
        you = f'<span class="lc-range-you" style="left:{pos(mine):.1f}%"><span>You {h(rs(mine))}</span></span>'
    iqr_w = max(pos(st["p75"]) - pos(st["p25"]), 1)
    viz = (f'<div class="lc-range" role="img" aria-label="Daraz prices from {h(rs(lo))} to {h(rs(hi))}, '
           f'median {h(rs(st["median"]))}">'
           f'<div class="lc-range-track"><span class="lc-range-iqr" style="left:{pos(st["p25"]):.1f}%;width:{iqr_w:.1f}%"></span>'
           f'<span class="lc-range-median" style="left:{pos(st["median"]):.1f}%"></span>{you}</div>'
           f'<div class="lc-range-scale"><span>{h(rs(lo))}</span><span>median {h(rs(st["median"]))}</span>'
           f'<span>{h(rs(hi))}</span></div></div>')
    items = []
    for l in sorted((l for l in scan.listings if l.units_sold), key=lambda l: -l.units_sold)[:3]:
        ls = src.add(l.url, l.title[:90], "listing")
        short = l.title[:60] + ("…" if len(l.title) > 60 else "")
        items.append(f'<li>{src.link_html(ls, short)}<span class="lc-muted"> {h(f"{l.units_sold:,}")} sold · '
                     f'{h(rs(l.price))}</span></li>')
    out = (f'<section class="lc-block"><h3 class="lc-h3">{title}</h3>'
           f'<p>I read {st["count"]} matching listings on the Daraz search page{src.fn_html(s_src)}. '
           f'The middle half are priced {h(rs(st["p25"]))} to {h(rs(st["p75"]))}.'
           + (f" Your price sits {h(where)}." if where else "") + "</p>" + viz)
    if items:
        out += ('<p class="lc-muted">Most sold on that page (a running total shown by Daraz, not monthly demand):</p>'
                f'<ol class="lc-toplist">{"".join(items)}</ol>')
    if ri.channel in ("social", "website"):
        out += '<p class="lc-muted">Even if you sell elsewhere, Daraz prices show what buyers expect to pay.</p>'
    out += ('<p class="lc-muted">Listed prices are what sellers ask, not what they earn. '
            "I do not estimate competitors' profit.</p></section>")
    return out


def _voices_html(ri: ReportInput, src: Sources) -> str:
    qs = _quotes(ri.risk)
    if not qs:
        reason = ri.risk_error or "No verified posts this time."
        return (f'<section class="lc-block"><h3 class="lc-h3">What sellers say</h3><p class="lc-muted">{h(reason)} '
                'Not found; nothing is assumed.</p></section>')
    figs = []
    for f in qs:
        s = src.add(f["url"], f.get("title") or reddit_label(f["url"]), "reddit")
        when = day(f.get("published_at"))
        figs.append(f'<figure class="lc-quote"><blockquote>{h(f["quote"])}</blockquote>'
                    f'<figcaption><span class="lc-quote-cat">{h(CATEGORIES[f["category"]])}</span>'
                    f'<span>{src.link_html(s, reddit_label(f["url"]))}{(" · " + h(when)) if when else ""}</span>'
                    '</figcaption></figure>')
    return ('<section class="lc-block"><h3 class="lc-h3">What sellers say</h3>'
            '<p class="lc-muted">Individual Reddit posts, quoted word for word. They show what people report, '
            'not how common it is.</p>'
            f'<div class="lc-quotes">{"".join(figs)}</div></section>')


def _notes_html(ri: ReportInput) -> str:
    assumptions, not_included = _notes(ri)

    def ul(items):
        return '<ul class="lc-list">' + "".join(f"<li>{h(i)}</li>" for i in items) + "</ul>"
    out = ['<section class="lc-block lc-notes">',
           f'<div><h3 class="lc-h3">Could not verify</h3>{ul(_unverified(ri))}</div>']
    if not_included:
        out.append(f'<div><h3 class="lc-h3">Not included in the numbers</h3>{ul(not_included)}</div>')
    if assumptions:
        out.append(f'<div><h3 class="lc-h3">Assumptions I made</h3>{ul(assumptions)}</div>')
    out.append("</section>")
    return "".join(out)


def _sources_html(src: Sources, today: str) -> str:
    checked = fees.load_fees()["meta"]["checked_on"]
    items = []
    for s in src.items:
        when = f"checked {day(checked)}" if s.kind == "official" else f"read {day(today)}"
        items.append(f'<li><span class="lc-src-n">{s.n}</span><div>{src.link_html(s, s.title, "lc-src")}'
                     f'<span class="lc-src-meta">{h(domain(s.url))} · {h(KIND_LABEL[s.kind])} · {h(when)}</span>'
                     '</div></li>')
    return f'<section class="lc-block lc-sources"><h3 class="lc-h3">Sources</h3><ol>{"".join(items)}</ol></section>'


def render_html(ri: ReportInput) -> tuple[str, Sources]:
    src = Sources()
    head = (f'<header class="lc-r-head"><p class="lc-eyebrow">Profit check · {h(CHANNEL_LABEL[ri.channel])} · '
            f'{h(day(ri.today))}</p><h1 class="lc-r-title">{h(ri.product)}</h1></header>')
    if ri.channel == "compare":
        body = _compare_html(ri.results, src, ri.values)
    else:
        res = ri.results[ri.channel]
        body = _verdict_html(res, src, ri.channel) + (_details_html(res, ri.values) if res.status == "ok" else "")
    body += _market_html(ri, src) + _voices_html(ri, src) + _notes_html(ri)
    if "daraz" in ri.results:  # list every official fee page, even ones no line cited
        for key in ("policy", "agreement", "commission_page"):
            _official(src, key)
    foot = ('<p class="lc-disclaimer">Not financial or tax advice. Fees come from official Daraz pages; market prices '
            'and seller posts were read live with Olostep. Your own numbers are marked as yours.</p>')
    return f'<article class="lc-report">{head}{body}{_sources_html(src, ri.today)}{foot}</article>', src


# ---------------------------------------------------------------- Markdown (PDF / .md download)

def _md_receipt(res: calc.Result, src: Sources) -> list[str]:
    s = res.headline
    basis = {"official": "Daraz rule", "you": "you told me", "assumption": "assumption"}
    out = ["| Line | Per delivered piece | Basis |", "|---|---:|---|"]
    for n, l in enumerate(s.lines):
        ref = ""
        if l.source:
            o = _official(src, l.source)
            ref = f" [{o.n}]({o.url})"
        amount = rs(l.amount, "-" if l.sign == "-" else "")
        if l.sign == "+" and n > 0:
            amount = "+ " + amount
        out.append(f"| {esc(l.label)} | {amount} | {basis[l.basis]}{ref} |")
    out.append(f"| **You keep** | **{rs(s.net_per_piece)}** | {pct(s.real_margin)} real margin |")
    return out


def _md_channel(res: calc.Result, src: Sources, ch: str, values: dict, level: str = "##") -> list[str]:
    if res.status != "ok":
        return [f"{level} {CHANNEL_LABEL[ch]}: not enough to judge yet", "", esc(res.verdict_reason), ""]
    s = res.headline
    L = [f"{level} {CHANNEL_LABEL[ch]}: {res.verdict}", "", esc(res.verdict_reason), "",
         f"_{esc(_headline_caption(res))}_", ""]
    L += _md_receipt(res, src) + [""]
    L += [f"- Paper margin: **{pct(s.paper_margin)}**. Real margin: **{pct(s.real_margin)}**. "
          f"Return on your cost: **{pct(s.roi)}**.",
          f"- If the whole batch ships like this, you keep about **{rs(s.batch_net)}**.",
          f"- Returns stop being profitable above **{pct(s.break_even_return_rate)}**."]
    if s.return_rate_for_min_margin is not None:
        L.append(f"- Your minimum margin holds up to a return rate of **{pct(s.return_rate_for_min_margin)}**.")
    if s.break_even_price is not None:
        L.append(f"- Lowest price that breaks even: **{rs(s.break_even_price)}**.")
    if s.price_for_min_margin is not None:
        L.append(f"- Lowest price that reaches your minimum margin: **{rs(s.price_for_min_margin)}**.")
    L.append("")
    if len(res.scenarios) > 1:
        L += ["**What if returns or commission change**", "",
              "| Commission | Returns | You keep / piece | Real margin |", "|---:|---:|---:|---:|"]
        for sc in res.scenarios:
            tag = "" if sc.return_rate_basis == "you" else " (what-if)"
            c = pct(sc.commission_pct) if sc.commission_pct is not None else "none"
            L.append(f"| {c} | {pct(sc.return_rate)}{tag} | {rs(sc.net_per_piece)} | {pct(sc.real_margin)} |")
        L.append("")
    if res.price_table:
        L += ["**What if you change the price**", "",
              "| Price | You keep / piece | Real margin | Return on cost |", "|---:|---:|---:|---:|"]
        for r in res.price_table:
            lbl = f" ({r['label']})" if r["label"] else ""
            L.append(f"| {rs(r['price'])}{lbl} | {rs(r['net'])} | {pct(r['margin'])} | {pct(r['roi'])} |")
        L.append("")
    return L


def render_markdown(ri: ReportInput, src: Sources) -> str:
    L = [f"# LaunchCheck PK: {esc(ri.product)}", "",
         f"_{CHANNEL_LABEL[ri.channel]} · checked on {ri.today}. Not financial or tax advice._", ""]
    if ri.channel == "compare":
        L += ["## Side by side", "", "| Channel | Verdict | You keep / piece | Real margin | Return on cost |",
              "|---|---|---:|---:|---:|"]
        for ch, res in ri.results.items():
            if res.status == "ok":
                s = res.headline
                L.append(f"| {CHANNEL_LABEL[ch]} | {res.verdict} | {rs(s.net_per_piece)} | {pct(s.real_margin)} | {pct(s.roi)} |")
            else:
                L.append(f"| {CHANNEL_LABEL[ch]} | not enough data | n/a | n/a | n/a |")
        sentence = best_channel_sentence(ri.results)
        L += (["", esc(sentence), ""] if sentence else [""])
        for ch, res in ri.results.items():
            L += _md_channel(res, src, ch, ri.values, "###")
    else:
        L += _md_channel(ri.results[ri.channel], src, ri.channel, ri.values)
    scan = ri.scan
    L += ["## What similar products sell for on Daraz", ""]
    if scan and scan.stats:
        st = scan.stats
        s_src = src.add(scan.search_url, f'Daraz search: "{scan.query}"', "search")
        L += [f"I read {st['count']} matching listings on the Daraz search page [{s_src.n}]({s_src.url}).", "",
              f"- Prices: lowest {rs(st['min'])}, middle half {rs(st['p25'])} to {rs(st['p75'])}, "
              f"median {rs(st['median'])}, highest {rs(st['max'])}."]
        for l in sorted((l for l in scan.listings if l.units_sold), key=lambda l: -l.units_sold)[:3]:
            ls = src.add(l.url, l.title[:90], "listing")
            L.append(f"- {esc(l.title[:60])}: {l.units_sold:,} sold (running total, not monthly) at {rs(l.price)} "
                     f"[{ls.n}]({ls.url})")
        L.append("- Listed prices are what sellers ask, not what they earn. I do not estimate competitors' profit.")
    else:
        L.append(esc(ri.market_error or "No listings could be read.") + " Not found; nothing is assumed.")
    L += ["", "## What sellers say (Reddit, anecdotal)", ""]
    qs = _quotes(ri.risk)
    if qs:
        for f in qs:
            s = src.add(f["url"], f.get("title") or reddit_label(f["url"]), "reddit")
            when = f" ({day(f.get('published_at'))})" if f.get("published_at") else ""
            L.append(f"- **{esc(CATEGORIES[f['category']])}:** \"{esc(f['quote'])}\" {esc(reddit_label(f['url']))}"
                     f"{when} [{s.n}]({s.url})")
    else:
        L.append(esc(ri.risk_error or "No verified posts this time.") + " Not found; nothing is assumed.")
    L.append("")
    assumptions, not_included = _notes(ri)
    L += ["## Could not verify", ""] + [f"- {esc(u)}" for u in _unverified(ri)] + [""]
    if not_included:
        L += ["## Not included in the numbers", ""] + [f"- {esc(n)}" for n in not_included] + [""]
    if assumptions:
        L += ["## Assumptions I made", ""] + [f"- {esc(a)}" for a in assumptions] + [""]
    L += ["## Sources", ""] + [f"{s.n}. [{esc(s.title)}]({s.url}) ({KIND_LABEL[s.kind]})" for s in src.items] + [""]
    return guard_links("\n".join(L), src.allowed)


# ---------------------------------------------------------------- CSV

def render_csv(ri: ReportInput) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)

    def row(*cells):
        w.writerow([csv_cell(c) for c in cells])

    row("LaunchCheck PK", ri.product, CHANNEL_LABEL[ri.channel], ri.today)
    row()
    for ch, res in ri.results.items():
        name = CHANNEL_LABEL[ch]
        if res.status != "ok":
            row(name, "not enough data", res.verdict_reason)
            row()
            continue
        s = res.headline
        row("Channel", "Line", "Rs per delivered piece", "Basis")
        for l in s.lines:
            row(name, l.label, round(l.amount if l.sign == "+" else -l.amount, 2), l.basis)
        row(name, "You keep", s.net_per_piece, "calculated")
        row(name, "Verdict", res.verdict, "")
        row(name, "Real margin %", s.real_margin, "")
        row(name, "Return on cost %", s.roi, "")
        row(name, "Break-even return rate %", s.break_even_return_rate, "")
        row()
        row("Channel", "Commission %", "Return rate %", "Rs kept per piece", "Real margin %", "Return on cost %", "What-if")
        for sc in res.scenarios:
            row(name, "" if sc.commission_pct is None else sc.commission_pct, sc.return_rate, sc.net_per_piece,
                sc.real_margin, sc.roi, "yes" if sc.return_rate_basis == "scenario" else "no")
        row()
        row("Channel", "Price", "Rs kept per piece", "Real margin %", "Return on cost %", "Note")
        for r in res.price_table:
            row(name, r["price"], r["net"], r["margin"], r["roi"], r["label"])
        row()
    if ri.scan and ri.scan.listings:
        row("Daraz listing", "Price", "Units sold (running total)", "Reviews", "URL")
        for l in ri.scan.listings:
            row(l.title, l.price, l.units_sold, l.reviews, l.url)
    return buf.getvalue()


# ---------------------------------------------------------------- entry point

def build(ri: ReportInput) -> dict:
    ri.today = ri.today or date.today().isoformat()
    html_out, src = render_html(ri)
    md = render_markdown(ri, src)
    return {"html": html_out, "markdown": md, "csv": render_csv(ri), "sources": [s.url for s in src.items]}
