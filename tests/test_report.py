import csv
import io
import re
from pathlib import Path

import pytest

from app.launchcheck import calc, market, pipeline, report
from app.report_formatting import markdown_to_html

SAMPLE = (Path(__file__).parent / "fixtures" / "daraz_wallet_sample.md").read_text(encoding="utf-8")
MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
HREF = re.compile(r'href="([^"]+)"')
OFFICIAL = {
    "https://university.daraz.pk/course/learn?id=42567",
    "https://pages.daraz.pk/wow/i/pk/help/marketplace-agreement?hybrid=1",
    "https://university.daraz.pk/course/learn?id=42462",
}


def vals(channel="daraz", **over):
    base = {"product": "men leather wallet", "category": "wallet", "cost": 300, "quantity": 100, "price": 900,
            "packaging": 20, "shipping": 150, "ads": 5000, "min_margin": 10, "return_rate": 20,
            "payment_mode": "cod", "courier": 180, "cod_fee": 4, "return_charge": 120, "delivery_fee": 150,
            "gateway": 3, "site_cost": 8000}
    base.update(over)
    out = {k: {"value": v, "status": "unknown" if v is None else "given"} for k, v in base.items()}
    out["channel"] = {"value": channel, "status": "given"}
    return out


def fake_scan(product):
    return market.scan_market(product, fetch=lambda u, w: SAMPLE, use_cache=False, today="2026-12-13")


EVIL = '<script>alert(1)</script> [click](https://evil.example/x) <img src=x onerror=alert(1)> **bold**'
RISK = {"findings": [
    {"category": "cod", "quote": EVIL, "source_id": 1, "url": "https://reddit.com/r/PakStartups/comments/1/x",
     "title": 'Evil "title" <b>', "published_at": "2026-07-01T00:00:00Z", "about_pakistan": "yes"},
    {"category": "returns", "quote": "Customers returning empty boxes sometimes", "source_id": 2,
     "url": "https://reddit.com/r/pakistan/comments/2/y", "title": "t", "published_at": None, "about_pakistan": "unclear"},
    {"category": "returns", "quote": "javascript link", "source_id": 3, "url": "javascript:alert(1)", "title": "x",
     "published_at": None, "about_pakistan": "yes"}],
    "sources": [], "notes": []}


def run(values=None, risk=None, **kw):
    return pipeline.run(values or vals(), scan_fn=fake_scan, risk_fn=lambda: (risk or RISK), **kw)


def allowed_urls():
    return ({l.url for l in fake_scan("men leather wallet").listings} | OFFICIAL
            | {"https://www.daraz.pk/catalog/?q=men+leather+wallet"}
            | {f["url"] for f in RISK["findings"][:2]})


def daraz_result(values):
    cands = pipeline.commission_options(values, None)[0]
    return calc.evaluate(calc.from_intake(values, cands), market_median=fake_scan(values["product"]["value"]).stats["median"])


# ---------------------------------------------------------------- structure and numbers

@pytest.mark.parametrize("channel", ["daraz", "social", "website", "compare"])
def test_every_channel_produces_html_markdown_and_csv(channel):
    out = run(vals(channel))
    assert out["html"].startswith('<article class="lc-report">')
    assert out["markdown"].startswith("# LaunchCheck PK")
    assert out["csv"].startswith("LaunchCheck PK")
    assert out["status"] == "ok" and out["verdict"] in ("BUILD", "REFINE", "STOP")


def test_daraz_receipt_numbers_match_the_calculator():
    out = run()
    res = daraz_result(vals())
    kept = report.rs(res.headline.net_per_piece)
    assert report.h(kept) in out["html"] and kept in out["markdown"]
    assert f'lc-stamp-{res.verdict.lower()}' in out["html"]


def test_social_receipt_has_no_daraz_fees_and_shows_delivery_fee_income():
    html = run(vals("social"))["html"]
    receipt = html.split('class="lc-receipt"')[1].split("</div></div>")[0]
    assert "Daraz commission" not in receipt and "Courier COD fee (4%)" in receipt
    assert "Delivery fee the customer pays you" in receipt


def test_compare_shows_three_channels_and_a_sentence():
    out = run(vals("compare"))
    for label in ("Daraz", "Instagram / Facebook / WhatsApp", "Own website"):
        assert label in out["html"]
    assert out["html"].count('class="lc-card"') == 3
    assert "In your numbers" in out["html"] and set(out["verdicts"]) == {"daraz", "social", "website"}


def test_price_table_and_roi_are_in_the_report():
    out = run()
    assert "What if you change the price" in out["html"] and "Return on cost" in out["html"]
    assert "your price" in out["html"]


# ---------------------------------------------------------------- links and sources

def test_every_html_link_is_a_registered_source():
    out = run()
    hrefs = {report.html.unescape(u) for u in HREF.findall(out["html"])}
    assert hrefs and hrefs <= allowed_urls()
    assert hrefs == set(out["sources"])


def test_every_markdown_link_is_a_registered_source():
    urls = {m.group(2) for m in MD_LINK.finditer(run()["markdown"])}
    assert urls and urls <= allowed_urls()


def test_footnotes_carry_full_url_for_hover_and_are_numbered():
    html = run()["html"]
    fns = re.findall(r'<a class="lc-fn" href="([^"]+)" data-title="[^"]*" data-url="([^"]+)"[^>]*>(\d+)</a>', html)
    assert fns and all(a == b for a, b, _ in fns)
    assert '<section class="lc-block lc-sources">' in html


def test_non_web_urls_never_become_links():
    out = run()
    assert "javascript:" not in out["html"] and "javascript:" not in out["markdown"]


def test_guard_removes_foreign_markdown_links():
    out = report.guard_links("see [a](https://ok.example/1) and [b](https://bad.example/2)", {"https://ok.example/1"})
    assert "(https://ok.example/1)" in out and "link removed" in out
    assert "bad.example" not in {m.group(2) for m in MD_LINK.finditer(out)}


def test_sources_only_accept_web_links():
    with pytest.raises(ValueError):
        report.Sources().add("javascript:alert(1)", "x", "reddit")


# ---------------------------------------------------------------- injection

def test_untrusted_text_cannot_inject_html():
    html = run()["html"]
    assert "<script" not in html.lower() and "<img" not in html.lower()
    assert "&lt;script&gt;" in html
    assert 'Evil &quot;title&quot; &lt;b&gt;' in html  # attribute values are quoted safely


def test_untrusted_text_cannot_inject_markdown_links():
    md = run()["markdown"]
    assert "evil.example" not in {m.group(2) for m in MD_LINK.finditer(md)}
    assert "<script" not in markdown_to_html(md).lower()


def test_product_name_is_escaped_in_html_and_csv():
    out = run(vals(product='<b onmouseover="x">Wallet</b>'))
    assert "<b onmouseover" not in out["html"] and "&lt;b onmouseover=" in out["html"]
    out = run(vals(product='=HYPERLINK("http://evil")'))
    assert next(csv.reader(io.StringIO(out["csv"])))[1] == "'=HYPERLINK(\"http://evil\")"


@pytest.mark.parametrize("cell,safe", [("=1+1", "'=1+1"), ("+cmd", "'+cmd"), ("@SUM(A1)", "'@SUM(A1)"),
                                       ("-12.5", "-12.5"), ("-x", "'-x"), ("Wallet", "Wallet"), (None, "")])
def test_csv_cells_are_protected_from_formula_injection(cell, safe):
    assert report.csv_cell(cell) == safe


def test_csv_has_listing_rows_and_no_formula_cells():
    rows = list(csv.reader(io.StringIO(run()["csv"])))
    assert any(r and r[0] == "Daraz listing" for r in rows)
    assert all(c[:1] not in ("=", "+", "@") for r in rows for c in r)


# ---------------------------------------------------------------- honesty rules

def test_quotes_with_percentages_are_never_shown():
    risk = {"findings": [dict(RISK["findings"][1], quote="they have 30-40% return rate and bear the logistics"),
                         dict(RISK["findings"][1], quote="Customers returning empty boxes sometimes")],
            "sources": [], "notes": []}
    out = run(risk=risk)
    assert "30-40%" not in out["html"] and "30-40%" not in out["markdown"] and "empty boxes" in out["html"]


def test_unknown_return_rate_shows_labelled_what_ifs():
    html = run(vals(return_rate=None))["html"]
    assert "What if returns or commission change" in html and "(what-if)" in html and "not a prediction" in html


def test_missing_min_margin_means_no_verdict():
    out = run(vals(min_margin=None))
    assert out["status"] == "cannot_judge" and out["verdict"] is None
    assert "Not enough to judge yet" in out["html"] and "minimum margin" in out["html"]


def test_no_commission_match_asks_for_it_instead_of_guessing():
    out = run(vals(product="garden hose", category=None))
    assert out["status"] == "cannot_judge" and "commission 15" in out["html"]


def test_commission_override_is_used():
    out = run(commission_override=12.0)
    assert out["status"] == "ok" and "Daraz commission (12%)" in out["html"]


def test_failed_scan_and_risk_become_notes_not_numbers():
    def boom(*a, **k):
        raise RuntimeError("secret-key-in-message")
    out = pipeline.run(vals(), scan_fn=boom, risk_fn=boom)
    for text in (out["html"], out["markdown"]):
        assert "Not found; nothing is assumed" in text and "RuntimeError" in text
        assert "secret-key-in-message" not in text


def test_not_verified_section_names_tax_and_commission_gaps():
    html = run()["html"]
    assert "could not be re-checked today" in html and "withholding tax" in html


def test_market_wording_never_claims_monthly_demand_or_competitor_profit():
    html = run()["html"].lower()
    assert "not monthly demand" in html and "do not estimate competitors" in html
    assert "monthly sales" not in html


def test_markdown_labels_are_readable_and_lists_render():
    md = run()["markdown"]
    assert "Daraz commission (18.5%)" in md and "\\(" not in md
    assert markdown_to_html(md).count("<li>") >= 5


def test_risk_queries_follow_the_channel():
    seen = {}

    def risk_fn(queries=()):
        seen["q"] = queries
        return RISK
    pipeline.run(vals("social"), scan_fn=fake_scan, risk_fn=risk_fn)
    assert any("Instagram" in q for q in seen["q"])
