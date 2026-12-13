from __future__ import annotations

import asyncio
import re
import time

import reflex as rx

from .launchcheck import intake, pipeline
from .pdf_export import markdown_to_pdf_bytes
from .report_formatting import markdown_to_html, plain_markdown
from .research_assistant import run_research_assistant


_RUNNING_TASKS: dict[str, asyncio.Task] = {}

SCROLL_TO_BOTTOM = (
    "setTimeout(() => document.getElementById('chat-end')"
    "?.scrollIntoView({behavior: 'smooth', block: 'end'}), 60)"
)

# after the box text changes by code (pre-fill or clear): resize it to fit, focus it, and scroll the chat down
SCROLL_AND_RESIZE = SCROLL_TO_BOTTOM + (
    ";setTimeout(() => {const t = document.getElementById('composer-input'); if (t) {t.style.height = 'auto';"
    " t.style.height = Math.min(t.scrollHeight, window.innerHeight * 0.4) + 'px'; t.focus();}}, 120)"
)

_COMMISSION_RE = re.compile(r"\s*commission\s*(?:is|=|:)?\s*(\d{1,2}(?:\.\d{1,2})?)\s*%?\s*", re.I)


class State(rx.State):
    """Chat state. Each message is a dict: role ('user' | 'assistant' | 'error'),
    text (plain text or Markdown), html (rendered Markdown for assistant)."""

    messages: list[dict[str, str]] = []
    interview: dict = {}  # intake session; empty until the first message
    query: str = ""
    logs: list[str] = []
    is_running: bool = False
    status: str = "Ready"
    active_run_id: int = 0
    step_started_at: float = 0.0

    def set_query(self, value: str) -> None:
        self.query = value

    def _client_token(self) -> str:
        return self.router.session.client_token or "default"

    def _cancel_active_task(self) -> bool:
        task = _RUNNING_TASKS.pop(self._client_token(), None)
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    def clear_all(self):
        """Start a new chat."""
        self._cancel_active_task()
        self.active_run_id += 1
        self.messages = []
        self.interview = {}
        self.query = ""
        self.logs = []
        self.is_running = False
        self.status = "Ready"
        self.step_started_at = 0.0

    def stop_report(self) -> None:
        if not self.is_running:
            return
        self._cancel_active_task()
        self.active_run_id += 1
        self.is_running = False
        self.status = "Stopped"
        self.messages.append(
            {"role": "error", "text": "Stopped by you.", "html": ""}
        )

    def use_suggestion(self, text: str):
        self.query = text
        return State.send_message

    def send_message(self):
        """Feature 2: every message goes to the intake interviewer (plain code, no AI)."""
        text = self.query.strip()
        if not text:
            return
        self.messages.append({"role": "user", "text": text, "html": ""})
        self.query = ""
        was_done = self.interview.get("phase") == "done"
        if not self.interview:
            self.interview = intake.new_form_session()
            reply = intake.form_greeting()
        elif was_done:
            m = _COMMISSION_RE.fullmatch(text)
            if m and not self.is_running:
                self.interview = {**self.interview, "commission_pct": float(m.group(1))}
                self.messages.append({"role": "assistant_text", "text": f"Okay, using a commission of {m.group(1)}%. Re-running the check.",
                                      "html": markdown_to_html(f"Okay, using a commission of **{m.group(1)}%**. Re-running the check.")})
                return [rx.call_script(SCROLL_AND_RESIZE), State.run_launchcheck]
            reply = ("The check is finished. Click **New chat** to check another product, "
                     "or reply **commission 15** (your category's % from Seller Center) to re-run it.")
        else:
            self.interview, reply = intake.step(self.interview, text)
        self.messages.append(
            {"role": "assistant_text", "text": reply, "html": markdown_to_html(reply)}
        )
        if self.interview.get("phase") == "form":
            self.query = intake.FORM_TEMPLATE  # pre-fill the box: the seller only types after each colon
        if self.interview.get("phase") == "done" and not was_done and not self.is_running:
            return [rx.call_script(SCROLL_AND_RESIZE), State.run_launchcheck]
        return rx.call_script(SCROLL_AND_RESIZE)

    @rx.event(background=True)
    async def run_launchcheck(self):
        """Feature 5: market scan + seller-risk scan + calculator + report, then show it in the chat."""
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        run_id = 0
        async with self:
            if self.is_running:
                return
            self.active_run_id += 1
            run_id = self.active_run_id
            if task is not None:
                _RUNNING_TASKS[self._client_token()] = task
            values = intake.collected_inputs(self.interview)
            override = self.interview.get("commission_pct")
            self.logs = []
            self.is_running = True
            self.status = "Researching"
            self.step_started_at = time.monotonic()
        yield rx.call_script(SCROLL_TO_BOTTOM)

        def progress(message: str) -> None:
            asyncio.run_coroutine_threadsafe(self._log(message), loop)

        try:
            out = await asyncio.to_thread(pipeline.run, values, override, progress)
            async with self:
                if self.active_run_id == run_id:
                    self.messages.append(
                        {"role": "assistant", "text": out["markdown"], "html": markdown_to_html(out["markdown"])}
                    )
                    self.status = "Ready"
        except asyncio.CancelledError:
            async with self:
                if self.active_run_id == run_id:
                    self.status = "Stopped"
        except Exception as exc:
            async with self:
                if self.active_run_id == run_id:
                    self.messages.append(
                        {"role": "error", "text": f"Something went wrong: {type(exc).__name__}. Please try again.", "html": ""}
                    )
                    self.status = "Failed"
        finally:
            async with self:
                if self.active_run_id == run_id:
                    self.is_running = False
                    _RUNNING_TASKS.pop(self._client_token(), None)
        yield rx.call_script(SCROLL_TO_BOTTOM)

    async def _log(self, message: str) -> None:
        async with self:
            now = time.monotonic()
            elapsed = max(0.0, now - self.step_started_at) if self.step_started_at else 0.0
            self.step_started_at = now
            self.logs.append(f"{elapsed:.1f}s  {message}")
            self.logs = self.logs[-6:]

    def handle_key_down(self, key: str):
        if key == "Enter":
            return State.send_message

    @rx.event(background=True)
    async def run_report(self):
        task = asyncio.current_task()
        run_id = 0
        async with self:
            question = self.query.strip()
            if not question or self.is_running:
                return
            self.active_run_id += 1
            run_id = self.active_run_id
            if task is not None:
                _RUNNING_TASKS[self._client_token()] = task
            self.messages.append({"role": "user", "text": question, "html": ""})
            self.query = ""
            self.logs = []
            self.is_running = True
            self.status = "Researching"
            self.step_started_at = time.monotonic()
        yield rx.call_script(SCROLL_TO_BOTTOM)

        try:
            report, _trace_url = await run_research_assistant(question, progress=self._log)
            markdown_text = plain_markdown(report.markdown_report)
            async with self:
                if self.active_run_id == run_id:
                    self.messages.append(
                        {
                            "role": "assistant",
                            "text": markdown_text,
                            "html": markdown_to_html(markdown_text),
                        }
                    )
                    self.status = "Ready"
        except asyncio.CancelledError:
            async with self:
                if self.active_run_id == run_id:
                    self.status = "Stopped"
        except Exception as exc:
            async with self:
                if self.active_run_id == run_id:
                    self.messages.append(
                        {"role": "error", "text": f"Something went wrong: {exc}", "html": ""}
                    )
                    self.status = "Failed"
        finally:
            async with self:
                if self.active_run_id == run_id:
                    self.is_running = False
                    _RUNNING_TASKS.pop(self._client_token(), None)
        yield rx.call_script(SCROLL_TO_BOTTOM)

    def download_pdf(self, markdown_text: str):
        if not markdown_text:
            return rx.toast.error("Nothing to download yet.")
        try:
            pdf_bytes = markdown_to_pdf_bytes(markdown_text)
        except Exception as exc:
            return rx.toast.error(f"Could not generate PDF: {exc}")
        return rx.download(data=pdf_bytes, filename="launchcheck-report.pdf")

    def download_markdown(self, markdown_text: str):
        if not markdown_text:
            return rx.toast.error("Nothing to download yet.")
        return rx.download(data=markdown_text, filename="launchcheck-report.md")
