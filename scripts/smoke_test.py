"""Phase 0.4 smoke test: checks that Nebius and Olostep work before we build on them.

Run:  .venv\\Scripts\\python.exe scripts\\smoke_test.py
Cost: 3 small Nebius calls and 1 Olostep scrape of example.com (1 request).
Keys are read from .env and are never printed.
"""

from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

NEBIUS_API_KEY = os.getenv("NEBIUS_API_KEY", "")
NEBIUS_BASE_URL = os.getenv("NEBIUS_BASE_URL", "https://api.tokenfactory.nebius.com/v1/")
NEBIUS_MODEL = os.getenv("NEBIUS_MODEL", "openai/gpt-oss-120b")
OLOSTEP_API_KEY = os.getenv("OLOSTEP_API_KEY", "")

results: dict[str, bool] = {}


def is_placeholder(value: str) -> bool:
    return not value or value.startswith("your_")


def report(name: str, ok: bool, detail: str = "") -> None:
    results[name] = ok
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))


def main() -> int:
    if is_placeholder(NEBIUS_API_KEY) or is_placeholder(OLOSTEP_API_KEY):
        print("Missing keys. Open .env and fill in NEBIUS_API_KEY and OLOSTEP_API_KEY.")
        return 2

    client = OpenAI(base_url=NEBIUS_BASE_URL, api_key=NEBIUS_API_KEY)

    # a) Nebius: list models and check our model id exists
    try:
        ids = sorted(m.id for m in client.models.list())
        report("nebius: list models", True, f"{len(ids)} models")
        found = NEBIUS_MODEL in ids
        report(f"nebius: model '{NEBIUS_MODEL}' exists", found)
        if not found:
            hints = [i for i in ids if "gpt-oss" in i.lower() or "glm" in i.lower() or "nemotron" in i.lower()]
            print("   Similar model ids on your account:", *hints[:15], sep="\n   - ")
    except Exception as exc:
        report("nebius: list models", False, f"{type(exc).__name__}: {exc}")
        return 1

    # b1) Nebius: tool calling
    try:
        tools = [{
            "type": "function",
            "function": {
                "name": "get_price",
                "description": "Get the price of a product by name.",
                "parameters": {
                    "type": "object",
                    "properties": {"product": {"type": "string"}},
                    "required": ["product"],
                },
            },
        }]
        resp = client.chat.completions.create(
            model=NEBIUS_MODEL,
            messages=[{"role": "user", "content": "What is the price of a leather wallet? Use the tool."}],
            tools=tools,
            tool_choice={"type": "function", "function": {"name": "get_price"}},
            max_tokens=300,
        )
        calls = resp.choices[0].message.tool_calls or []
        args = json.loads(calls[0].function.arguments) if calls else {}
        report("nebius: tool calling", bool(calls) and "product" in args, f"args={args}")
    except Exception as exc:
        report("nebius: tool calling", False, f"{type(exc).__name__}: {exc}")

    # b2) Nebius: structured output (json_schema)
    try:
        schema = {
            "type": "object",
            "properties": {"verdict": {"type": "string", "enum": ["build", "refine", "stop"]}, "reason": {"type": "string"}},
            "required": ["verdict", "reason"],
            "additionalProperties": False,
        }
        resp = client.chat.completions.create(
            model=NEBIUS_MODEL,
            messages=[
                {"role": "system", "content": "Reply only with JSON matching the schema."},
                {"role": "user", "content": "A seller makes a loss of Rs 20 per item. Verdict?"},
            ],
            response_format={"type": "json_schema", "json_schema": {"name": "verdict", "strict": True, "schema": schema}},
            max_tokens=500,
        )
        data = json.loads(resp.choices[0].message.content)
        report("nebius: json_schema output", data.get("verdict") in {"build", "refine", "stop"}, f"data={data}")
    except Exception as exc:
        report("nebius: json_schema output", False, f"{type(exc).__name__}: {exc}")

    # c) Olostep: one scrape (1 request)
    try:
        from olostep import Olostep

        scrape = Olostep(api_key=OLOSTEP_API_KEY).scrapes.create(url="https://example.com", formats=["markdown"])
        text = getattr(scrape, "markdown_content", None) or ""
        report("olostep: scrape example.com", "documentation" in text.lower(), f"{len(text)} characters")
    except Exception as exc:
        report("olostep: scrape example.com", False, f"{type(exc).__name__}: {exc}")

    failed = [name for name, ok in results.items() if not ok]
    print("\nALL PASSED" if not failed else f"\nFAILED: {failed}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
