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
            ("cod", "COD", r"\bcod\b|(?<!jazz )(?<!jazz)\bcash\b"),
            ("prepaid", "Prepaid", r"prepaid|\bonline\b|\bcard\b|advance"),
            ("mixed", "Mixed", r"mixed|\bmix\b|\bboth\b"),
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
            ("non_filer", "Non-filer", r"non[\s-]*(filer|registered)|un[\s-]*(filer|registered)"),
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

_UNKNOWN_PHRASES = (
    r"don'?t\s*know|do\s+not\s+know|dunno|not\s+sure|not\s+certain|no\s+idea|no\s+clue|\bidk\b|"
    r"pata\s*(?:nahi|nhi|nai|ni)\b|pta\s*(?:nahi|nhi|nai)\b|nahi\s*pata|nhi\s*pata|nahin\s*pata|"
    r"maloom\s*nahi|malum\s*nahi|\bnot\s+known\b|معلوم\s*نہیں"
)
# numeric/choice answers: 'unknown' and 'skip' count as "I don't know"
_UNKNOWN_RE = re.compile(rf"({_UNKNOWN_PHRASES}|\bunknown\b|\bskip\b)", re.I)
# text answers: 'unknown'/'skip' only when they are the whole answer ("unknown brand wallet" is a product)
_UNKNOWN_TEXT_RE = re.compile(rf"({_UNKNOWN_PHRASES})", re.I)
_UNKNOWN_EXACT = {"unknown", "skip", "idk", "?", "??", "dunno"}
_YES_RE = re.compile(
    r"(?:yes|y|ok|okay|correct|confirm|confirmed|looks good|sahi|sahi hai|theek hai|thik hai|haan|han|ji|ji haan)"
    r"(?:\s+please)?[\s.!]*",
    re.I,
)
_EDIT_RE = re.compile(r"^(?:edit|change)\s*#?\s*(\d{1,3})\s*$", re.I)
_CANCEL_RE = re.compile(r"(?:cancel|back|undo|no|nahi|never\s*mind)[\s.!]*", re.I)
_NEGATION_RE = re.compile(r"\b(?:no|not|never|nahi|nahin|nhi|without)\b|n't\b|\bdont\b", re.I)
_ZERO_WORDS_RE = re.compile(
    r"(?:none|no|nil|nill|free|zero|nahi|nahin|nhi|nothing|no ads|customer pays|n/?a)[\s.!]*", re.I
)
_JUNK_TEXT_RE = re.compile(r"(?:none|no|yes|nil|n/?a|[\d\W_]+)", re.I)
# one number: grouped (1,50,000 / 1,500), plain (1500 / 1.5), or leading dot (.5)
_NUM_RE = re.compile(
    r"(?<!\w)(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s*(k|thousand|hazaar|hazar|lakhs?|lacs?|lac|crore|karor)(?![a-z]))?",
    re.I,
)
_RANGE_RE = re.compile(r"\d\s*(?:to|-|–|—|se|or)\s*(?:rs\.?\s*)?\d", re.I)
_MULT = {
    "k": 1_000, "thousand": 1_000, "hazar": 1_000, "hazaar": 1_000,
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
    "crore": 10_000_000, "karor": 10_000_000,
}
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
    text = (text or "").replace("’", "'").replace("‘", "'").replace("−", "-").strip()
    if not text:
        return Parsed("invalid", message="I did not catch an answer.")
    says_unknown = bool(_UNKNOWN_RE.search(text)) or text in {"?", "??"}

    if f.kind == "text":
        words = text.split()
        exact = text.lower().strip(" .!?") in _UNKNOWN_EXACT or text in {"?", "??"}
        # An "I don't know" phrase anywhere means unknown. The safe failure is to ask again,
        # never to store a don't-know sentence as the product or category.
        if exact or _UNKNOWN_TEXT_RE.search(text):
            return Parsed("unknown")
        if f.hard and _JUNK_TEXT_RE.fullmatch(text):
            return Parsed("invalid", message="Please name the product in a few words.")
        return Parsed("value", value=" ".join(words)[:120])

    if f.kind == "choice":
        low = text.lower()
        matched = [(v, lbl) for v, lbl, pattern in f.choices if re.search(pattern, low)]
        values = {v for v, _ in matched}
        if f.key == "tax" and "non_filer" in values:
            values = {"non_filer"}  # 'non-filer' also contains the word 'filer'
        negated = bool(_NEGATION_RE.search(low))
        names = " / ".join(label for _, label, _ in f.choices)
        if f.key == "tax" and negated and values == {"filer"}:
            values = {"non_filer"}  # 'not a filer', 'NTN nahi hai', 'filer nahi'
        elif negated and values:
            return Parsed("invalid", message=f"I read a 'no/not' in that, so I'm not sure what you mean. Please answer directly: {names}.")
        if f.key == "payment_mode" and values >= {"cod", "prepaid"}:
            values = {"mixed"}
        if len(values) > 1:
            return Parsed("invalid", message=f"That mentions more than one option. Please pick one: {names}.")
        if values:
            value = next(iter(values))
            label = next(lbl for v, lbl, _ in f.choices if v == value)
            if f.supported and value not in f.supported:
                ok = ", ".join(lbl for v, lbl, _ in f.choices if v in f.supported)
                return Parsed(
                    "invalid",
                    message=f"Today I can only analyse **{ok}**. {label} is on the roadmap. Please pick **{ok}** to continue.",
                )
            return Parsed("value", value=value)
        if says_unknown:
            return Parsed("unknown")
        return Parsed("invalid", message=f"Please pick one of: {names}.")

    # numeric kinds
    if f.kind == "money" and f.allow_zero and _ZERO_WORDS_RE.fullmatch(text):
        return Parsed("value", value=0, note="I read that as **0**.")
    if re.search(r"\d[eE]\d|\d_\d", text):
        return Parsed("invalid", message="Please write the number plainly, for example 1500 (no 1e5 or underscores).")
    nums = _numbers(text)
    if not nums:
        if says_unknown:
            return Parsed("unknown")
        return Parsed("invalid", message="I need a number for this one (for example 1500).")
    is_range = len(nums) == 2 and bool(_RANGE_RE.search(text))
    if not is_range and re.search(r"(?:^|\s)-\s?\d|\bminus\b", text, re.I):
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

    value = round(value) if f.kind == "int" else _clean(value)  # round BEFORE range checks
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
    # text: keep it inside one table cell (a '|' or newline would shift the columns)
    return " ".join(str(value).replace("|", "\\|").split())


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
    if phase == "form":
        return _form(s, text)
    if phase == "missing":
        return _missing(s, text)
    if phase == "asking":
        return _asking(s, text)
    if phase == "recheck":
        return _recheck(s, text)
    if phase == "editing":
        return _editing(s, text)
    if phase == "confirm":
        return _confirm(s, text)
    return s, "Your inputs are saved. Press **New chat** to start over. The live research step comes next in the build."


# ---------------------------------------------------------------------------
# One-message form: show every item up front, parse one reply, then ask ONLY about what is missing.
# ---------------------------------------------------------------------------

_LABEL_ALIASES = (  # order matters: more specific words first ("shipping cost" is shipping, not cost)
    ("min_margin", r"margin|minimum"),
    ("packaging", r"packag|packing"),
    ("shipping", r"shipping|courier|delivery"),
    ("ads", r"\bads?\b|advert|budget"),
    ("return_rate", r"return|refund"),
    ("tax", r"\btax|filer"),
    ("payment_mode", r"payment|\bcod\b|prepaid"),
    ("quantity", r"batch|quantity|qty|pieces|stock"),
    ("price", r"price|selling"),
    ("cost", r"cost"),
    ("category", r"categor"),
    ("channel", r"where|channel|platform|\bsell"),
    ("product", r"product|item"),
)
_FORM_LINE_RE = re.compile(r"^\s*(?:(\d{1,2})\s*[.)]\s*)?(?:([^:=]{1,60}?)\s*[:=]\s*)?(.*?)\s*$")

FORM_TEMPLATE = (
    "1. Product: \n"
    "2. Where you sell (Daraz): \n"
    "3. Daraz category: \n"
    "4. Cost per piece (Rs): \n"
    "5. First batch size (pieces): \n"
    "6. Selling price (Rs): \n"
    "7. Payment (COD / prepaid / mixed): \n"
    "8. Packaging cost per order (Rs): \n"
    "9. Shipping cost per order (Rs): \n"
    "10. Total ad budget (Rs): \n"
    "11. Your minimum margin (%): \n"
    "12. Expected return rate (%): \n"
    "13. Tax status (filer / non-filer): "
)


def new_form_session() -> dict:
    return {"phase": "form", "idx": 0, "queue": [], "edit": None, "values": {}, "form": True}


def form_greeting() -> str:
    return (
        "Hi! I'm **LaunchCheck**. I will check what you would **really keep** per piece after Daraz fees, "
        "returns and Cash on Delivery problems.\n\n"
        "To save your time, I have put **all 13 things I need** in the box below. "
        "Type your answer after each colon and send it **in one message** (Shift+Enter makes a new line).\n\n"
        "- Not sure about something? Write **don't know** or leave the line empty. I will only ask again about what is missing, one at a time.\n"
        "- A range is fine (for example **500 to 700**). I will use the average and mark it as your estimate.\n"
        "- I will **never fill in a number for you silently**."
    )


def _field_for_line(num: str | None, label: str | None) -> Field | None:
    if label:
        low = label.lower()
        for key, pat in _LABEL_ALIASES:
            if re.search(pat, low):
                return FIELD_BY_KEY[key]
    if num and 1 <= int(num) <= len(FIELDS):
        return FIELDS[int(num) - 1]
    return None


def parse_form(text: str) -> tuple[dict[str, str], list[str]]:
    """Split one message into {field key: raw answer}. Second value: lines that could not be matched to an item."""
    found: dict[str, str] = {}
    ignored: list[str] = []
    for raw in re.split(r"[\r\n;]+", text or ""):
        if not raw.strip():
            continue
        m = _FORM_LINE_RE.match(raw)
        num, label, value = m.group(1), m.group(2), m.group(3)
        f = _field_for_line(num, label)
        if f is None:
            ignored.append(raw.strip())
        elif value:
            found[f.key] = value
    return found, ignored


def _form(s: dict, text: str) -> tuple[dict, str]:
    found, ignored = parse_form(text)
    if not found and not ignored:
        return s, "I did not see any answers. Please fill in the list and send it in one message:\n\n```\n" + FORM_TEMPLATE + "\n```"
    if not found:
        return s, ("I could not match your message to the items. Please keep each answer on its own line, "
                   "starting with its number or name:\n\n```\n" + FORM_TEMPLATE + "\n```")
    notes: list[str] = []
    issues: dict[str, str] = {}
    for f in FIELDS:
        if f.key not in found:
            _set(s, f.key, None, "unknown")  # not given yet: asked below, assumed (if allowed), or left unknown
            continue
        p = parse_answer(f, found[f.key])
        if p.kind == "invalid":
            issues[f.key] = p.message
            _set(s, f.key, None, "unknown")
        elif p.kind == "unknown":
            _set(s, f.key, None, "unknown")
        else:
            _set(s, f.key, p.value, "estimate" if p.estimate else "given")
            if p.note:
                notes.append(f"{f.label}: {p.note}")
    # ask only about items that are absent or unreadable (assumption fields that are simply absent get a labelled assumption)
    s["queue"] = [f.key for f in FIELDS
                  if f.key in issues or (f.key not in found and f.key not in ASSUMPTIONS)]
    s["issues"] = issues
    head = f"Thanks, I read **{len(found) - len(issues)} of {len(FIELDS)}** items."
    if notes:
        head += "\n\n" + "\n".join(f"- {n}" for n in notes)
    if ignored:
        head += "\n\nI could not use these lines: " + "; ".join(f"`{i[:40]}`" for i in ignored[:4])
    if not s["queue"]:
        return _begin_recheck(s, head + "\n\n", only_hard=True)
    s["phase"] = "missing"
    names = ", ".join(FIELD_BY_KEY[k].label for k in s["queue"])
    return s, f"{head}\n\nI still need: **{names}**. I will ask one at a time.\n\n" + _missing_question(s)


def _missing_question(s: dict) -> str:
    key = s["queue"][0]
    f = FIELD_BY_KEY[key]
    problem = s.get("issues", {}).get(key)
    pre = f"{problem}\n\n" if problem else ""
    return pre + f"**{f.label}**: {f.question}\n\n_({f.hint or 'A rough answer is fine.'} Say **don't know** if you are unsure.)_"


def _missing(s: dict, text: str) -> tuple[dict, str]:
    key = s["queue"][0]
    f = FIELD_BY_KEY[key]
    p = parse_answer(f, text)
    if p.kind == "invalid":
        return s, f"{p.message}\n\n" + _missing_question({**s, "issues": {}})
    s.get("issues", {}).pop(key, None)
    if p.kind == "unknown":
        _set(s, key, None, "unknown")
        prefix = "No problem.\n\n"
    else:
        _set(s, key, p.value, "estimate" if p.estimate else "given")
        prefix = f"{p.note}\n\n" if p.note else ""
    s["queue"].pop(0)
    if s["queue"]:
        return s, prefix + _missing_question(s)
    return _begin_recheck(s, prefix, only_hard=True)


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


def _begin_recheck(s: dict, prefix: str, only_hard: bool = False) -> tuple[dict, str]:
    for key, (value, _why) in ASSUMPTIONS.items():
        if s["values"].get(key, {}).get("status") == "unknown":
            _set(s, key, value, "assumed")
    s["queue"] = [f.key for f in FIELDS
                  if s["values"].get(f.key, {}).get("status") == "unknown" and (f.hard or not only_hard)]
    if not s["queue"]:
        return _begin_confirm(s, prefix)
    s["phase"] = "recheck"
    intro = ("I still need " + ("these" if len(s["queue"]) > 1 else "this") + " to do the calculation, so let me ask once more.\n\n") \
        if only_hard else "That's all the questions. A few were unknown, so let me ask once more.\n\n"
    return s, prefix + intro + _recheck_question(s)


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
    if _YES_RE.fullmatch(text.strip()):
        s["phase"] = "done"
        return s, (
            "Inputs saved. Now I am reading live Daraz prices and seller discussions with Olostep, then I will "
            "calculate what you would really keep. This takes about a minute."
        )
    return s, "Please reply **yes** to continue, or **edit 4** (any item number) to change one."


def _editing(s: dict, text: str) -> tuple[dict, str]:
    f = FIELD_BY_KEY[s["edit"]]
    if _CANCEL_RE.fullmatch(text.strip()):
        s["phase"], s["edit"] = "confirm", None
        return s, "No change made.\n\n" + summary_markdown(s) + "\n\nReply **yes** to continue, or **edit N** to change one."
    p = parse_answer(f, text)
    if p.kind == "invalid":
        return s, f"{p.message}\n\n{f.question}"
    if p.kind == "unknown":
        if f.hard:
            return s, f"I can't calculate without **{f.label}**. {f.hint}\n\n{f.question}"
        if f.key in ASSUMPTIONS:
            _set(s, f.key, ASSUMPTIONS[f.key][0], "assumed")
        else:
            _set(s, f.key, None, "unknown")
    else:
        _set(s, f.key, p.value, "estimate" if p.estimate else "given")
    s["phase"], s["edit"] = "confirm", None
    return s, "Updated.\n\n" + summary_markdown(s) + "\n\nReply **yes** to continue, or **edit N** to change another."


def collected_inputs(session: dict) -> dict[str, dict]:
    """The values for later steps: {key: {"value": ..., "status": ...}}."""
    return copy.deepcopy(session.get("values", {}))
