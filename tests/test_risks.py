import json

import pytest

from app.launchcheck import risks

POST_A = ("COD is killing my Daraz store. Almost one in three parcels comes back because the buyer refuses "
          "at the door and I still pay the courier both ways.")
LINKS = [
    {"url": "https://reddit.com/r/PakStartups/comments/1/cod", "title": "Is COD killing your sales", "description": POST_A, "published_at": "2026-07-01"},
    {"url": "https://www.reddit.com/r/PakStartups/comments/1/cod/", "title": "dup", "description": POST_A},  # same post, www + slash
    {"url": "https://example.com/not-reddit", "title": "x", "description": "Some text that is long enough to count."},
    {"url": "https://reddit.com/r/x/comments/2/empty", "title": "empty", "description": ""},
    {"url": "https://notreddit.com/a", "title": "x", "description": "text"},
]


def _srcs():
    return risks.sources_from_search(LINKS)


def test_sources_keep_only_unique_reddit_posts_with_text():
    s = _srcs()
    assert len(s) == 1 and s[0].id == 1 and s[0].url.startswith("https://reddit.com/")


def _raw(*items):
    return json.dumps({"findings": list(items)})


def _item(**kw):
    base = {"source_id": 1, "category": "cod", "about_pakistan": "yes",
            "quote": "the buyer refuses at the door and I still pay the courier both ways"}
    return base | kw


def test_exact_quote_is_kept():
    kept, dropped = risks.verify_findings(_raw(_item()), _srcs())
    assert dropped == 0 and len(kept) == 1
    assert kept[0].url == "https://reddit.com/r/PakStartups/comments/1/cod"
    assert kept[0].category_label.startswith("Cash on delivery")


@pytest.mark.parametrize("bad", [
    {"quote": "the buyer refuses at the door and I never pay the courier at all"},  # edited words
    {"quote": "short quote"},                                                          # too short
    {"source_id": 99},                                                                 # unknown source
    {"category": "fraud"},                                                             # unknown category
    {"about_pakistan": "no"},                                                          # other country
    {"quote": "x" * 400},                                                              # too long
])
def test_bad_findings_are_dropped(bad):
    kept, dropped = risks.verify_findings(_raw(_item(**bad)), _srcs())
    assert kept == [] and dropped == 1


def test_duplicate_quote_dropped_and_whitespace_case_tolerated():
    q = "The buyer refuses  at the door\nand I still pay the courier both ways"
    kept, dropped = risks.verify_findings(_raw(_item(quote=q), _item()), _srcs())
    assert len(kept) == 1 and dropped == 1


@pytest.mark.parametrize("raw", ["not json", "[]", '{"findings": "x"}', '{"findings": [1, 2]}', ""])
def test_garbage_model_output_never_crashes(raw):
    kept, _ = risks.verify_findings(raw, _srcs())
    assert kept == []


def test_scan_risks_end_to_end_with_fakes(tmp_path, monkeypatch):
    monkeypatch.setattr(risks, "CACHE_DIR", tmp_path)
    prompts = []

    def fake_llm(system, user):
        prompts.append(user)
        return _raw(_item(), _item(quote="invented sentence that is not in any post at all"))

    out = risks.scan_risks(search=lambda q: LINKS, llm=fake_llm, queries=("q1",))
    assert len(out["findings"]) == 1 and out["findings"][0]["url"].startswith("https://reddit.com/")
    assert any("anecdotal" in n.lower() or "individual opinions" in n for n in out["notes"])
    assert any("dropped" in n for n in out["notes"])
    assert "<post id=1" in prompts[0]
    # second call comes from cache: no new search and no new AI call
    out2 = risks.scan_risks(search=lambda q: pytest.fail("should be cached"), llm=lambda s, u: pytest.fail("cached"), queries=("q1",))
    assert out2["findings"] == out["findings"]


def test_no_posts_found_is_reported_not_invented(tmp_path, monkeypatch):
    monkeypatch.setattr(risks, "CACHE_DIR", tmp_path)
    out = risks.scan_risks(search=lambda q: [], llm=lambda s, u: pytest.fail("no posts, no AI call"), queries=("q",))
    assert out["findings"] == [] and any("Not found" in n for n in out["notes"])


def test_verify_drops_quotes_that_look_like_statistics():
    q = "Almost one in three parcels comes back because the buyer refuses"
    src = [risks.Source(1, "https://reddit.com/r/x/1", "t", None, "A post: " + q + ". Also 30% return rate is common here.")]
    raw = json.dumps({"findings": [
        {"source_id": 1, "category": "cod", "about_pakistan": "yes", "quote": q},
        {"source_id": 1, "category": "cod", "about_pakistan": "yes", "quote": "Also 30% return rate is common here."}]})
    kept, dropped = risks.verify_findings(raw, src)
    assert [k.quote for k in kept] == [q] and dropped == 1
