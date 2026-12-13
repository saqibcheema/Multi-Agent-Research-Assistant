"""Market scan: what similar products cost on a Daraz search page.

Design: Olostep returns the search page as markdown (1 credit). The listing fields are parsed
by plain code, not by an AI model, so nothing can be invented: every listing is a link that
really appeared on the page Olostep returned. Fields that are missing stay None.
"""
from __future__ import annotations

import hashlib
import json
import re
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable
from urllib.parse import quote_plus

CACHE_DIR = Path(__file__).resolve().parents[2] / "cache"
SEARCH_URL = "https://www.daraz.pk/catalog/?q={q}"

_IMG_RE = re.compile(r"\(data:image/[^)]*\)")
_LISTING_RE = re.compile(
    r'\[([^\]]+)\]\(((?://|https://)www\.daraz\.pk/products/[^\s)]+) "([^"]*)"\)\s*\n\n(?=(.{0,260}))',
    re.S,
)
_PRICE_RE = re.compile(r"Rs\.?\s*([\d,]+(?:\.\d+)?)")
_DISCOUNT_RE = re.compile(r"(\d{1,2})%\s*Off", re.I)
_SOLD_RE = re.compile(r"([\d.,]+)\s*([KkMm]?)\s*sold", re.I)
_REVIEWS_RE = re.compile(r"\(\s*([\d,]+)\s*\)")
_STOP = {"for", "the", "and", "with", "men", "mens", "women", "womens", "of", "a", "in", "to"}


@dataclass
class Listing:
    title: str
    url: str
    price: float | None
    discount_pct: int | None = None
    units_sold: int | None = None  # total shown on the page, not a monthly figure
    reviews: int | None = None
    location: str | None = None


@dataclass
class MarketScan:
    query: str
    search_url: str
    fetched_on: str
    listings: list[Listing] = field(default_factory=list)
    total_on_page: int = 0
    stats: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


def _to_int(text: str, suffix: str = "") -> int | None:
    try:
        n = float(text.replace(",", ""))
    except ValueError:
        return None
    mult = {"k": 1_000, "m": 1_000_000}.get(suffix.lower(), 1)
    return int(round(n * mult))


def parse_listings(markdown: str) -> list[Listing]:
    """Parse Daraz search-page markdown into listings. Pure function; duplicates by URL removed."""
    text = _IMG_RE.sub("(IMG)", markdown)
    seen: set[str] = set()
    out: list[Listing] = []
    for m in _LISTING_RE.finditer(text):
        raw_url = m.group(2)
        url = ("https:" + raw_url) if raw_url.startswith("//") else raw_url
        if url in seen:
            continue
        # keep only the text before the next markdown link/image starts
        tail = m.group(4).split("[")[0]
        title = (m.group(3) or m.group(1)).strip()
        price_m = _PRICE_RE.search(tail)
        if not title or not price_m:
            continue
        seen.add(url)
        disc = _DISCOUNT_RE.search(tail)
        sold = _SOLD_RE.search(tail)
        # reviews: the parenthesised number after the sold figure (or after price)
        rev_src = tail[sold.end():] if sold else tail[price_m.end():]
        rev = _REVIEWS_RE.search(rev_src)
        lines = [ln.strip() for ln in tail.split("\n") if ln.strip()]
        loc = lines[-1] if lines and not re.search(r"[\d%(]", lines[-1]) else None
        out.append(Listing(
            title=title,
            url=url,
            price=float(price_m.group(1).replace(",", "")),
            discount_pct=int(disc.group(1)) if disc else None,
            units_sold=_to_int(sold.group(1), sold.group(2)) if sold else None,
            reviews=_to_int(rev.group(1)) if rev else None,
            location=loc,
        ))
    return out


def _tokens(s: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", s.lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words} - _STOP


def filter_relevant(listings: list[Listing], product: str) -> list[Listing]:
    """Keep listings whose title shares a core word with the seller's product description."""
    core = _tokens(product)
    if not core:
        return listings
    need = 1 if len(core) <= 2 else 2
    return [l for l in listings if len(core & _tokens(l.title)) >= need]


def price_stats(listings: list[Listing]) -> dict:
    prices = sorted(l.price for l in listings if l.price is not None)
    if not prices:
        return {}
    q = statistics.quantiles(prices, n=4, method="inclusive") if len(prices) >= 2 else [prices[0]] * 3
    return {
        "count": len(prices),
        "min": prices[0],
        "p25": round(q[0], 2),
        "median": round(statistics.median(prices), 2),
        "p75": round(q[2], 2),
        "max": prices[-1],
    }


def _cache_path(query: str) -> Path:
    h = hashlib.sha1(query.strip().lower().encode("utf-8")).hexdigest()[:16]
    return CACHE_DIR / f"market_{h}.json"


WAITS_MS = (0, 4000, 8000)  # Daraz sometimes returns the page shell before products render


def olostep_fetch(url: str, wait_ms: int = 0) -> str:
    """One plain Olostep scrape (1 credit). Imported lazily so tests need no key."""
    import os
    from dotenv import load_dotenv
    from olostep import Olostep

    load_dotenv(".env")
    key = os.getenv("OLOSTEP_API_KEY")
    if not key:
        raise RuntimeError("OLOSTEP_API_KEY is not set")
    kwargs = {"wait_before_scraping": wait_ms} if wait_ms else {}
    res = Olostep(api_key=key).scrapes.create(url_to_scrape=url, formats=["markdown"], **kwargs)
    return res.markdown_content or ""


def scan_market(product: str, fetch: Callable[[str, int], str] = olostep_fetch, use_cache: bool = True,
                today: str | None = None) -> MarketScan:
    """Search Daraz for `product` and summarise price spread. Missing data becomes a note, never a guess."""
    query = " ".join(product.split())
    url = SEARCH_URL.format(q=quote_plus(query))
    cache = _cache_path(query)
    if use_cache and cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        scan = MarketScan(**{**data, "listings": [Listing(**l) for l in data["listings"]]})
        scan.notes.append("Loaded from local cache of an earlier Olostep scrape.")
        return scan

    all_listings: list[Listing] = []
    attempts = 0
    for wait in WAITS_MS:
        attempts += 1
        all_listings = parse_listings(fetch(url, wait))
        if all_listings:
            break
    relevant = filter_relevant(all_listings, query)
    scan = MarketScan(query=query, search_url=url, fetched_on=today or date.today().isoformat(),
                      listings=relevant, total_on_page=len(all_listings), stats=price_stats(relevant))
    if attempts > 1:
        scan.notes.append(f"The page needed {attempts} scrape attempts ({attempts} Olostep credits).")
    if not all_listings:
        scan.notes.append("No listings could be read from the Daraz search page. Not found; nothing is assumed.")
    elif len(relevant) < 5:
        scan.notes.append(f"Only {len(relevant)} relevant listings found, so the price spread is weak evidence.")
    if len(relevant) < len(all_listings):
        scan.notes.append(f"{len(all_listings) - len(relevant)} listings on the page did not match the product and were dropped.")
    if relevant:
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(json.dumps(scan.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    return scan
