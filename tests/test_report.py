import re
from pathlib import Path

import pytest

from app.launchcheck import calc, market, pipeline, report

SAMPLE = (Path(__file__).parent / "fixtures" / "daraz_wallet_sample.md").read_text(encoding="utf-8")
LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")


def vals(**over):
    base = {"product": "men leather wallet", "category": "wallet", "cost": 300, "quantity": 100, "price": 900,
            "payment_mode": "cod", "packaging": 20, "shipping": 150, "ads": 5000, "min_margin": 10, "return_rate": 20}
    base.update(over)
    out = {}
    for k, v in base.items():
        out[k] = {"value": v, "status": "unknown" if v is None else "given"}
    out["channel"] = {"value": "daraz", "status": "assumed"}
    return out


def fake_scan(product):
    return market.scan_market(product, fetch=lambda u, w: SAMPLE, use_cache=False, today="2026-12-13")


EVIL = '<script>alert(1)</script> [click](https://evil.example/x) **bold**'
RISK = {"findings": [
    {"category": "cod", "quote": EVIL, "source_id": 1, "url": "https://reddit.com/r/PakStartups/comments/1/x", "title": "t",
     "published_at": "2026-07-01T00:00:00Z", "about_pakistan": "yes", "category_label": "x"},
    {"category": "returns", "quote": "second one here", "source_id": 2, "url": "https://reddit.com/r/pakistan/comments/2/y",
     "title": "t", "published_at": None, "about_pakistan": "unclear", "category_label": "x"}],
    "sources": [], "notes": []}


def run(values=None, **kw):
    return pipeline.run(values or vals(), scan_fn=fake_scan, risk_fn=lambda: RISK, **kw)


def test_full_report_has_every_section_and_a_verdict():
    out = run()
    md = out["markdown"]
    assert out["verdict"] in ("BUILD", "REFINE", "STOP") and out["status"] == "ok"
    for h in ("## Verdict", "## What you really keep per piece", "## Paper margin vs real margin",
              "## The market on Daraz today", "## What people say about the risks", "## What I could not verify",
              "## Official sources for the fee rules"):
        assert h in md


def test_numbers_in_report_match_calculator():
    out = run()
    inputs = calc.from_intake(vals(), [14.44, 17.0, 18.5])  # category 'wallet' + product 'men leather wallet'
    cands = pipeline.commission_options(vals(), None)[0]
    res = calc.evaluate(calc.from_intake(vals(), cands))
    for s in res.scenarios:
        assert report.rs(s.net_per_piece) in out["markdown"] or len(res.scenarios) > 1
    assert report.rs(res.scenarios[len(res.scenarios) // 2].net_per_piece) in out["markdown"]


def test_every_link_is_from_this_run_or_official():
    md = run()["markdown"]
    allowed = {l.url for l in fake_scan("men leather wallet").listings} | {
        "https://www.daraz.pk/catalog/?q=men+leather+wallet",
        "https://university.daraz.pk/course/learn?id=42567",
        "https://pages.daraz.pk/wow/i/pk/help/marketplace-agreement?hybrid=1",
        "https://university.daraz.pk/course/learn?id=42462",
        RISK["findings"][0]["url"], RISK["findings"][1]["url"]}
    urls = {m.group(2) for m in LINK.finditer(md)}
    assert urls and urls <= allowed


def test_untrusted_reddit_text_cannot_inject_html_or_links():
    md = run()["markdown"]
    assert "<script" not in md
    assert "evil.example" not in {m.group(2) for m in LINK.finditer(md)}
    assert "link removed" in md  # the escaped lookalike was also neutralised by the guard


def test_guard_removes_foreign_links():
    out = report.guard_links("see [a](https://ok.example/1) and [b](https://bad.example/2)", {"https://ok.example/1"})
    assert "(https://ok.example/1)" in out and "bad.example" not in {m.group(2) for m in LINK.finditer(out)}
    assert "link removed" in out


def test_unknown_return_rate_report_shows_what_ifs():
    md = run(vals(return_rate=None))["markdown"]
    assert "What-if table" in md and "(what-if)" in md and "not predictions" in md


def test_missing_min_margin_means_no_verdict():
    out = run(vals(min_margin=None))
    assert out["status"] == "cannot_judge" and out["verdict"] is None
    assert "I cannot give a verdict yet" in out["markdown"] and "minimum margin" in out["markdown"]


def test_no_commission_match_asks_for_it_instead_of_guessing():
    out = run(vals(product="garden hose", category=None))
    assert out["status"] == "cannot_judge"
    assert "commission 15" in out["markdown"]


def test_commission_override_is_used():
    out = run(commission_override=12.0)
    assert out["status"] == "ok" and "12%" in out["markdown"]


def test_failed_scan_and_risk_become_notes_not_numbers():
    def boom(*a, **k):
        raise RuntimeError("secret-key-in-message")
    out = pipeline.run(vals(), scan_fn=boom, risk_fn=boom)
    md = out["markdown"]
    assert "Not found; nothing is assumed" in md and "RuntimeError" in md
    assert "secret-key-in-message" not in md  # error details are not leaked
    assert "Competitor prices on Daraz" in md


def test_not_verified_section_names_the_tax_and_commission_gaps():
    md = run()["markdown"]
    assert "could not be re-checked today" in md and "withholding tax" in md


def test_market_wording_does_not_claim_monthly_demand_or_competitor_profit():
    md = run()["markdown"].lower()
    assert "not monthly demand" in md and "do not estimate competitors' profit" in md
    assert "monthly sales" not in md


def test_markdown_labels_are_not_over_escaped():
    md = run()["markdown"]
    assert "Daraz commission (18.5%)" in md and "\\(" not in md


def test_html_links_become_source_buttons_with_full_url_on_hover():
    from app.report_formatting import markdown_to_html
    h = markdown_to_html("see [Daraz Payment Policy](https://university.daraz.pk/course/learn?id=42567)")
    assert 'class="src-btn"' in h and 'title="https://university.daraz.pk/course/learn?id=42567"' in h
    assert 'target="_blank"' in h and 'rel="noopener noreferrer"' in h


def test_rendered_report_has_no_script_tag():
    from app.report_formatting import markdown_to_html
    assert "<script" not in markdown_to_html(run()["markdown"]).lower()


def test_quotes_with_percentages_are_never_shown():
    risk = {"findings": [dict(RISK["findings"][0], quote="they have 30-40% return rate and bear the logistics"),
                         dict(RISK["findings"][1], quote="Customers returning empty boxes sometimes")], "sources": [], "notes": []}
    md = pipeline.run(vals(), scan_fn=fake_scan, risk_fn=lambda: risk)["markdown"]
    assert "30-40%" not in md and "empty boxes" in md


def test_market_bullets_are_a_real_list_in_html():
    from app.report_formatting import markdown_to_html
    h = markdown_to_html(run()["markdown"])
    assert h.count("<li>") >= 5 and "- Listed prices" not in h
