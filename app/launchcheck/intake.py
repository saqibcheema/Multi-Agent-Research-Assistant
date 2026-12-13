"""Intake interviewer for LaunchCheck PK.

Deterministic slot-filling: a fixed list of questions, plain-code parsing, no AI and
no network. Nothing is ever filled in silently. Every value carries a status:

    given     the seller typed it
    estimate  the seller said "I don't know" first, then gave a guess or average
    assumed   we assumed it (only for fields listed in ASSUMPTIONS) and say so
    unknown   still unknown; later steps must show what-if scenarios, not a guess

The session is a plain JSON-friendly dict so it can live in Reflex state:
    {"phase": "asking" | "recheck" | "confirm" | "editing" | "done",
     "idx": int, "queue": [keys], "edit": key | None,
     "values": {key: {"value": ..., "status": ...}}}
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    question: str
    kind: str  # text | money | int | percent | choice
    hard: bool = False  # cannot be left unknown: needed for the calculation
    allow_zero: bool = False
    hint: str = ""  # shown when we re-ask after "I don't know"
    # choice fields: (value, label, regex) tried in order
    choices: tuple[tuple[str, str, str], ...] = ()
    supported: tuple[str, ...] = ()  # choice values we can actually analyse today


FIELDS: tuple[Field, ...] = (
    Field(
        "product", "Product", "What product do you want to sell? (for example: men's leather wallet)",
        "text", hard=True, hint="Even a rough name is fine.",
    ),
    Field(
        "channel", "Where you sell",
        "Where will you sell it: **Daraz**, **Instagram/Facebook**, or **your own website**?",
        "choice",
        choices=(
            ("daraz", "Daraz", r"daraz"),
            ("social", "Instagram/Facebook", r"insta|facebook|\bfb\b|social"),
            ("own_site", "Own website", r"own\s*(site|web)|website|shopify|\bsite\b"),
        ),
        supported=("daraz",),
    ),
    Field(
        "category", "Daraz category",
        "Which Daraz category does it belong to? (for example: Bags & Travel, Fashion). Say \"not sure\" if you don't know.",
        "text", hint="If you are unsure, say 'skip' and I will leave it unknown rather than guess.",
    ),
    Field(
        "cost", "Cost per piece", "What does **one piece cost you** to buy or make (in Rs)?",
        "money", hard=True, hint="A rough average of what you would pay per piece is fine.",
    ),
    Field(
        "quantity", "First batch size", "How many pieces will you buy or stock **in your first batch**?",
        "int", hard=True, hint="Your best guess for the first batch is fine.",
    ),
    Field(
        "price", "Selling price", "At what **price will you sell one piece** (in Rs)?",
        "money", hard=True, hint="A price you are thinking of, or the average price of similar products, is fine.",
    ),
    Field(
        "payment_mode", "Payment mode",
        "How will customers pay: **COD** (cash on delivery), **prepaid**, or **mixed**?",
        "choice",
        choices=(
            ("cod", "COD", r"\bcod\b|cash"),
            ("prepaid", "Prepaid", r"prepaid|online|card|advance"),
            ("mixed", "Mixed", r"mixed|\bmix\b|both"),
        ),
        supported=("cod", "prepaid", "mixed"),
    ),
    Field(
        "packaging", "Packaging cost per order",
        "How much does **packaging** cost per order (in Rs)? Say 0 if none.",
        "money", allow_zero=True, hint="A rough number is fine, or say 'skip'.",
    ),
    Field(
        "shipping", "Shipping cost per order",
        "How much do **you pay for shipping/courier** per order (in Rs)? Say 0 if the customer pays it.",
        "money", allow_zero=True, hint="A rough number is fine, or say 'skip'.",
    ),
    Field(
        "ads", "Ad budget (first batch)",
        "What is your **total ad budget** for this batch (in Rs)? Say 0 if you won't run ads.",
        "money", allow_zero=True, hint="A rough number is fine, or say 'skip'.",
    ),
    Field(
        "min_margin", "Your minimum margin",
        "What is the **minimum profit margin you need**, as a % of the selling price? This is your own limit; I will not pick one for you.",
        "percent", hard=True, allow_zero=True, hint="Only you can set this. Pick the lowest margin you would still accept.",
    ),
    Field(
        "return_rate", "Expected return rate",
        "What share of orders do you expect to be **returned or refused** (%)? If you don't know, say so and I will show what-if scenarios instead.",
        "percent", allow_zero=True, hint="A guess or an average is fine, or say 'skip' and I will show scenarios.",
    ),
    Field(
        "tax", "Tax status",
        "Are you a registered **tax filer** or a **non-filer**? If you don't know, say so.",
        "choice",
        choices=(
            ("non_filer", "Non-filer", r"non[\s-]*filer|not\s+(a\s+)?(filer|registered)|no\s+ntn|unregistered"),
            ("filer", "Filer", r"filer|\bntn\b|registered"),
        ),
        supported=("filer", "non_filer"),
        hint="If you are not sure, say 'skip'. This is not tax advice; please check with an accountant.",
    ),
)

FIELD_BY_KEY = {f.key: f for f in FIELDS}

# Fields where we may state an assumption (never silently). key -> (value, reason)
ASSUMPTIONS: dict[str, tuple[str, str]] = {
    "channel": ("daraz", "Today I only analyse Daraz."),
    "payment_mode": ("cod", "You did not say, so I assume Cash on Delivery. Change it if that is wrong."),
}

_UNKNOWN_RE = re.compile(
    r"(don'?t\s*know|do\s+not\s+know|dunno|not\s+sure|no\s+idea|\bidk\b|\bunknown\b|\bskip\b|"
    r"pata\s*nahi|pata\s*nhi|nahi\s*pata|nhi\s*pata|maloom\s*nahi|\bnot\s+known\b)",
    re.I,
)
_YES_RE = re.compile(r"^(yes|y|ok|okay|correct|right|confirm|confirmed|looks good|sahi|theek hai|thik hai|haan|han|ji)\b", re.I)
_EDIT_RE = re.compile(r"^(?:edit|change)\s*#?\s*(\d+)\s*$", re.I)
_NUM_RE = re.compile(
    r"(?<!\w)(\d[\d,]*(?:\.\d+)?)(?:\s*(k|thousand|lakhs?|lacs?|lac)(?![a-z]))?", re.I
)
_RANGE_RE = re.compile(r"\d\s*(?:to|-|–|—|se|or|and)\s*(?:rs\.?\s*)?\d", re.I)
_MULT = {"k": 1_000, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000}
_MAX = {"money": 10_000_000, "int": 1_000_000, "percent": 100}


@dataclass
class Parsed:
    kind: str  # value | unknown | invalid
    value: Any = None
    estimate: bool = False
    message: str = ""
    note: str = ""
    extra: dict = field(default_factory=dict)


def _clean(n: float) -> int | float:
    return int(n) if float(n).is_integer() else round(n, 2)


def _numbers(text: str) -> list[float]:
    out = []
    for m in _NUM_RE.finditer(text):
        n = float(m.group(1).replace(",", ""))
        if m.group(2):
            n *= _MULT[m.group(2).lower()]
        out.append(n)
    return out


def parse_answer(f: Field, text: str) -> Parsed:
    """Turn the seller's text into a value for one field. Pure function."""
    text = (text or "").strip()
    if not text:
        return Parsed("invalid", message="I did not catch an answer.")
    says_unknown = bool(_UNKNOWN_RE.search(text)) or text in {"?", "??"}

    if f.kind == "text":
        words = text.split()
        if says_unknown and len(words) <= 4:
            return Parsed("unknown")
        return Parsed("value", value=" ".join(words)[:120])

    if f.kind == "choice":
        low = text.lower()
        for value, label, pattern in f.choices:
            if re.search(pattern, low):
                if f.supported and value not in f.supported:
                    ok = ", ".join(lbl for v, lbl, _ in f.choices if v in f.supported)
                    return Parsed(
                        "invalid",
                        message=f"Today I can only analyse **{ok}**. {label} is on the roadmap. Please pick **{ok}** to continue.",
                    )
                return Parsed("value", value=value)
        if says_unknown:
            return Parsed("unknown")
        names = " / ".join(label for _, label, _ in f.choices)
        return Parsed("invalid", message=f"Please pick one of: {names}.")

    # numeric kinds
    nums = _numbers(text)
    if not nums:
        if says_unknown:
            return Parsed("unknown")
        return Parsed("invalid", message="I need a number for this one (for example 1500).")
    is_range = len(nums) == 2 and bool(_RANGE_RE.search(text))
    if not is_range and re.search(r"(?:^|\s)-\d", text):
        return Parsed("invalid", message="That number is negative. Please give a positive number.")
    if is_range:
        value, estimate = (nums[0] + nums[1]) / 2, True
        note = f"I used the **average of {_clean(nums[0]):,} and {_clean(nums[1]):,} = {_clean(value):,}** and marked it as your estimate."
    elif len(nums) == 1:
        value, estimate, note = nums[0], says_unknown, ""
        if says_unknown:
            note = "Got it. I marked that as **your estimate**."
    else:
        return Parsed("invalid", message="I found more than one number. Please give just one number (or a range like 500 to 700).")

    if f.kind == "int":
        value = round(value)
    if value < 0 or (value == 0 and not f.allow_zero):
        return Parsed("invalid", message="That number is too low. Please check it.")
    if value > _MAX[f.kind]:
        return Parsed("invalid", message="That looks very large. Please double-check the number and type it again.")
    if f.kind == "percent" and value >= 100 and f.key == "min_margin":
        return Parsed("invalid", message="A margin must be below 100%.")
    return Parsed("value", value=_clean(value), estimate=estimate, note=note)


def fmt_value(f: Field, value: Any) -> str:
    if value is None:
        return "-"
    if f.kind == "money":
        return f"Rs {value:,}"
    if f.kind == "percent":
        return f"{value}%"
    if f.kind == "int":
        return f"{value:,}"
    if f.kind == "choice":
        return next((label for v, label, _ in f.choices if v == value), str(value))
    return str(value)


def new_session() -> dict:
    return {"phase": "asking", "idx": 0, "queue": [], "edit": None, "values": {}}


def greeting() -> str:
    return (
        "Hi! I'm **LaunchCheck**. I'll ask a few questions about your product, then check what you would "
        "**really keep** after Daraz fees, returns and Cash on Delivery problems.\n\n"
        "A few rules: you can say **\"I don't know\"** to anything. I will come back to it and ask for your best guess or an average. "
        "I will **never fill in a number for you silently**.\n\n"
        + _question(FIELDS[0], 0)
    )


def _question(f: Field, idx: int) -> str:
    return f"**Question {idx + 1} of {len(FIELDS)}**\n\n{f.question}"


def _set(s: dict, key: str, value: Any, status: str) -> None:
    s["values"][key] = {"value": value, "status": status}


def step(session: dict, text: str) -> tuple[dict, str]:
    """Advance the interview by one seller message. Returns (new_session, reply_markdown)."""
    s = copy.deepcopy(session)
    text = (text or "").strip()
    phase = s["phase"]
    if phase == "asking":
        return _asking(s, text)
    if phase == "recheck":
        return _recheck(s, text)
    if phase == "editing":
        return _editing(s, text)
    if phase == "confirm":
        return _confirm(s, text)
    return s, "Your inputs are saved. Press **New chat** to start over. The live research step comes next in the build."


def _asking(s: dict, text: str) -> tuple[dict, str]:
    f = FIELDS[s["idx"]]
    p = parse_answer(f, text)
    if p.kind == "invalid":
        return s, f"{p.message}\n\n{_question(f, s['idx'])}"
    prefix = ""
    if p.kind == "unknown":
        _set(s, f.key, None, "unknown")
        prefix = "No problem, I'll come back to this one.\n\n"
    else:
        _set(s, f.key, p.value, "estimate" if p.estimate else "given")
        prefix = f"{p.note}\n\n" if p.note else ""
    s["idx"] += 1
    if s["idx"] < len(FIELDS):
        return s, prefix + _question(FIELDS[s["idx"]], s["idx"])
    return _begin_recheck(s, prefix)


def _begin_recheck(s: dict, prefix: str) -> tuple[dict, str]:
    for key, (value, _why) in ASSUMPTIONS.items():
        if s["values"].get(key, {}).get("status") == "unknown":
            _set(s, key, value, "assumed")
    s["queue"] = [f.key for f in FIELDS if s["values"].get(f.key, {}).get("status") == "unknown"]
    if not s["queue"]:
        return _begin_confirm(s, prefix)
    s["phase"] = "recheck"
    return s, prefix + "That's all the questions. A few were unknown, so let me ask once more.\n\n" + _recheck_question(s)


def _recheck_question(s: dict) -> str:
    f = FIELD_BY_KEY[s["queue"][0]]
    if f.hard:
        return f"I **need** this to do the calculation: **{f.label}**. {f.hint}\n\n{f.question}"
    return f"**{f.label}**: {f.hint}\n\n{f.question}"


def _recheck(s: dict, text: str) -> tuple[dict, str]:
    f = FIELD_BY_KEY[s["queue"][0]]
    p = parse_answer(f, text)
    if p.kind == "invalid":
        return s, f"{p.message}\n\n{_recheck_question(s)}"
    if p.kind == "unknown":
        if f.hard:
            return s, f"I can't calculate without **{f.label}**. {f.hint}\n\n{f.question}"
        _set(s, f.key, None, "unknown")
        prefix = "Okay, I'll leave that unknown and show what-if scenarios instead of guessing.\n\n"
    else:
        _set(s, f.key, p.value, "estimate")
        prefix = f"{p.note}\n\n" if p.note else "Thanks, I marked that as **your estimate**.\n\n"
    s["queue"].pop(0)
    if s["queue"]:
        return s, prefix + _recheck_question(s)
    return _begin_confirm(s, prefix)


def _begin_confirm(s: dict, prefix: str = "") -> tuple[dict, str]:
    s["phase"] = "confirm"
    return s, prefix + summary_markdown(s) + (
        "\n\nIs this right? Reply **yes** to continue, or **edit 4** (any item number) to change one."
    )


STATUS_LABEL = {
    "given": "Given",
    "estimate": "Your estimate",
    "assumed": "Assumed by me",
    "unknown": "Unknown",
}


def summary_markdown(s: dict) -> str:
    rows = ["| # | Item | Your input | Status |", "|---|---|---|---|"]
    for i, f in enumerate(FIELDS, 1):
        v = s["values"].get(f.key, {"value": None, "status": "unknown"})
        rows.append(f"| {i} | {f.label} | {fmt_value(f, v['value'])} | {STATUS_LABEL[v['status']]} |")
    notes = []
    for key, (_val, why) in ASSUMPTIONS.items():
        if s["values"].get(key, {}).get("status") == "assumed":
            notes.append(f"- **{FIELD_BY_KEY[key].label}** is assumed. {why}")
    if any(v["status"] == "unknown" for v in s["values"].values()):
        notes.append("- **Unknown** items stay unknown. I will show what-if scenarios for them and never a silent guess.")
    if any(v["status"] == "estimate" for v in s["values"].values()):
        notes.append("- **Your estimate** values are your own guesses, not verified data. The report will say so.")
    return "Here is what I have:\n\n" + "\n".join(rows) + ("\n\n" + "\n".join(notes) if notes else "")


def _confirm(s: dict, text: str) -> tuple[dict, str]:
    m = _EDIT_RE.match(text.strip())
    if m:
        n = int(m.group(1))
        if not 1 <= n <= len(FIELDS):
            return s, f"Pick a number from 1 to {len(FIELDS)}, for example **edit 4**."
        f = FIELDS[n - 1]
        s["phase"], s["edit"] = "editing", f.key
        return s, f"Okay, let's change **{f.label}**.\n\n{f.question}"
    if _YES_RE.match(text.strip()):
        s["phase"] = "done"
        return s, (
            "Inputs saved. Next I will research the live Daraz market, the fee rules and what sellers report, "
            "then show what you would really keep.\n\n_(That research step is the next feature in the build.)_"
        )
    return s, "Please reply **yes** to continue, or **edit 4** (any item number) to change one."


def _editing(s: dict, text: str) -> tuple[dict, str]:
    f = FIELD_BY_KEY[s["edit"]]
    p = parse_answer(f, text)
    if p.kind == "invalid":
        return s, f"{p.message}\n\n{f.question}"
    if p.kind == "unknown":
        if f.hard:
            return s, f"I can't calculate without **{f.label}**. {f.hint}\n\n{f.question}"
        _set(s, f.key, None, "unknown")
    else:
        _set(s, f.key, p.value, "estimate" if p.estimate else "given")
    s["phase"], s["edit"] = "confirm", None
    return s, "Updated.\n\n" + summary_markdown(s) + "\n\nReply **yes** to continue, or **edit N** to change another."


def collected_inputs(session: dict) -> dict[str, dict]:
    """The values for later steps: {key: {"value": ..., "status": ...}}."""
    return copy.deepcopy(session.get("values", {}))
