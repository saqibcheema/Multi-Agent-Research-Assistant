# LaunchCheck PK

**An AI chat agent that tells a first-time Daraz seller what they will really keep per piece, after Daraz fees, shipping, returns and Cash on Delivery problems. Every claim comes with a source button.**

Built for the Olostep "Agents at Work" hackathon.

## What it does

1. **Asks everything once.** The chat shows the 13 things it needs (product, cost, price, batch size, packaging, shipping, ads, return rate, your own minimum margin, ...) in one pre-filled box. The seller answers in one message. If something is missing or unreadable, it asks only about that, one item at a time. "I don't know" is allowed; a range like "500 to 700" becomes an average marked as the seller's estimate.
2. **Reads the live market with Olostep.** Real Daraz search results (prices, units sold shown on the page, reviews) and real seller discussions from Reddit.
3. **Calculates what the seller keeps.** Commission, payment fee, handling fee, shipping, returns, ads. Shows paper margin vs real margin, the break-even return rate, the lowest workable price, and a what-if table when something is unknown.
4. **Gives a verdict against the seller's own limit:** BUILD, REFINE or STOP. The minimum margin is always the seller's number, never ours.
5. **Shows sources as buttons.** A short label on the page, the full URL on hover, a click opens a new tab. A PDF or Markdown copy can be downloaded.

## How Olostep is used

| Step | Olostep call | Cost | Why |
|---|---|---|---|
| Market scan | `scrapes.create` on the Daraz search page (markdown) | 1 credit (retried with a wait if the product grid has not rendered, max 3) | Gets real listings: title, price, units sold, reviews, product URL. |
| Seller risks | `searches.create` limited to `reddit.com` | about 15 credits per query | Finds posts where sellers and buyers describe returns, COD refusals, payouts, courier problems. |
| Fee rules | `scrapes.create` on Daraz's official pages, run when `data/fees.json` was built | 1 credit per page | Payment fee 2.25%, handling-fee brackets, penalties, pickup fees, and the rule that commission is charged on the price including taxes. Each number in `data/fees.json` records its source URL and check date. |

Results are cached locally (`cache/`), so repeating the same product costs no extra credits.

## How hallucination is kept low

- **The AI never produces a number.** All maths is plain tested Python (`app/launchcheck/calc.py`). Daraz listings are parsed with ordinary code from Olostep's markdown, not by an AI.
- **The only AI step** picks quotes from Reddit posts (Nebius, `gpt-oss-120b`). Code then keeps a quote only if it appears **word for word** in a post Olostep returned in this run. Quotes containing percentages are dropped, so no return-rate "statistics" are shown.
- **Every link in the report is checked by code** against the sources of this run plus three official Daraz pages. Anything else is removed. Text from the web is escaped, so a Reddit post cannot inject HTML or links.
- **Unknown stays unknown.** Missing inputs become labelled what-if scenarios or a "cannot judge yet" message. Assumptions are listed in the report.
- **"What I could not verify"** is part of every report. Today that includes: the exact category commission rate (recorded from Daraz's May 2026 rate PDF, not re-checked), and sales, income and withholding tax (no official rate found, so none is applied unless the seller gives one).

## What it deliberately does not do

No competitor profit estimates, no courier rankings, no return-rate statistics, no "monthly demand" claims (Daraz shows a running total of units sold), no fraud accusations, no tax or financial advice.

## Known limits

- Daraz only. Instagram and own-website selling are not analysed yet.
- Reddit posts are anecdotes. The AI may occasionally pick a quote about a buyer rather than a seller; the quote is still real and linked.
- Daraz sometimes returns the page before products render; the app retries, and says so in the report.
- Category commission rates need a manual refresh when Daraz publishes new ones.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows; use source .venv/bin/activate on macOS/Linux
pip install -r requirements.txt
copy .env.template .env         # then fill in your keys; never commit .env
reflex run
```

Open http://localhost:3000. Keys needed: `NEBIUS_API_KEY` (Nebius Token Factory) and `OLOSTEP_API_KEY`. `REFLEX_SECRET_KEY` is any random string so browser sessions survive restarts.

Run the tests (no keys or network needed): `python -m pytest tests -q`

## Project layout

```
app/app.py, app/state.py        Reflex chat UI and state
app/launchcheck/intake.py       one-message form + follow-up questions (no AI)
app/launchcheck/fees.py         loads data/fees.json (official fee numbers with sources)
app/launchcheck/market.py       Olostep scrape of the Daraz search page, parsed by code
app/launchcheck/risks.py        Olostep Reddit search + verbatim-quote check
app/launchcheck/calc.py         the calculator and verdict
app/launchcheck/report.py       report builder, link guard, escaping
app/launchcheck/pipeline.py     runs the steps in a fixed order
data/fees.json                  fee table with source URL and status per number
tests/                          unit tests, including injection and hallucination guards
```

## Credits

Started from the open-source [Multi-Agent Research Assistant](https://github.com/kingabzpro/Multi-Agent-Research-Assistant) guide by Abid Ali Awan (Apache 2.0), which provided the Reflex + Olostep + agents starting point. The LaunchCheck intake, evidence engine, calculator, report and source guards are new. See `NOTICE`.
