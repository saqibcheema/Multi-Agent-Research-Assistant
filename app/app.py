from __future__ import annotations

import reflex as rx

from .report_formatting import MARKDOWN_CSS
from .state import State


PAGE_BG = "#f7f7f8"
INK = "#1f2328"
MUTED = "#6b7280"
BORDER = "#e5e7eb"
ACCENT = "#0f766e"

SUGGESTIONS = [
    "Check if my product is worth launching on Daraz",
]


def avatar(label: str, background: str) -> rx.Component:
    return rx.center(
        rx.text(label, size="1", weight="bold", color="white"),
        width="2rem",
        height="2rem",
        min_width="2rem",
        border_radius="999px",
        background=background,
    )


def user_bubble(msg: rx.Var) -> rx.Component:
    return rx.hstack(
        rx.box(
            rx.text(msg["text"], white_space="pre-wrap", color="white", size="3"),
            background="#2b2f36",
            padding="0.7rem 1rem",
            border_radius="1.2rem",
            max_width="85%",
        ),
        justify="end",
        width="100%",
    )


def assistant_bubble(msg: rx.Var) -> rx.Component:
    return rx.hstack(
        avatar("LC", ACCENT),
        rx.vstack(
            rx.html(
                '<div class="md-report" style="padding:0">' + msg["html"] + "</div>",
                width="100%",
                overflow_x="auto",
            ),
            rx.hstack(
                rx.button(
                    rx.icon("download", size=15),
                    "PDF",
                    on_click=State.download_pdf(msg["text"]),
                    variant="soft",
                    color_scheme="gray",
                    size="1",
                    cursor="pointer",
                ),
                rx.button(
                    rx.icon("file-text", size=15),
                    "Markdown",
                    on_click=State.download_markdown(msg["text"]),
                    variant="soft",
                    color_scheme="gray",
                    size="1",
                    cursor="pointer",
                ),
                spacing="2",
            ),
            align="start",
            spacing="2",
            flex="1",
            min_width="0",
        ),
        align="start",
        spacing="3",
        width="100%",
    )


def assistant_text_bubble(msg: rx.Var) -> rx.Component:
    """A normal assistant chat message (questions, summaries). No download buttons."""
    return rx.hstack(
        avatar("LC", ACCENT),
        rx.html(
            '<div class="md-report" style="padding:0">' + msg["html"] + "</div>",
            flex="1",
            min_width="0",
            overflow_x="auto",
        ),
        align="start",
        spacing="3",
        width="100%",
    )


def error_bubble(msg: rx.Var) -> rx.Component:
    return rx.callout(msg["text"], icon="triangle_alert", color_scheme="red", width="100%")


def message_view(msg: rx.Var) -> rx.Component:
    return rx.match(
        msg["role"],
        ("user", user_bubble(msg)),
        ("assistant", assistant_bubble(msg)),
        ("assistant_text", assistant_text_bubble(msg)),
        error_bubble(msg),
    )


def working_bubble() -> rx.Component:
    return rx.hstack(
        avatar("LC", ACCENT),
        rx.vstack(
            rx.hstack(
                rx.spinner(size="2"),
                rx.text("Researching the live web with Olostep...", size="2", color=MUTED),
                align="center",
                spacing="2",
            ),
            rx.foreach(
                State.logs,
                lambda line: rx.text(
                    line,
                    font_family="monospace",
                    font_size="0.75rem",
                    color=MUTED,
                ),
            ),
            align="start",
            spacing="1",
            flex="1",
            min_width="0",
        ),
        align="start",
        spacing="3",
        width="100%",
    )


def empty_state() -> rx.Component:
    return rx.vstack(
        rx.heading("What do you want to check?", size="7", weight="medium", color=INK),
        rx.text(
            "Tell me about your product. I'll ask a few questions, then research live sources and show where each fact comes from.",
            color=MUTED,
            size="3",
            text_align="center",
        ),
        rx.vstack(
            *[
                rx.button(
                    text,
                    on_click=State.use_suggestion(text),
                    variant="outline",
                    color_scheme="gray",
                    size="3",
                    cursor="pointer",
                    width="100%",
                    justify_content="start",
                    white_space="normal",
                    height="auto",
                    padding="0.7rem 1rem",
                )
                for text in SUGGESTIONS
            ],
            spacing="2",
            width="100%",
            max_width="560px",
        ),
        align="center",
        spacing="4",
        padding_top="18vh",
        width="100%",
    )


def composer() -> rx.Component:
    return rx.box(
        rx.hstack(
            rx.text_area(
                value=State.query,
                on_change=State.set_query,
                id="composer-input",
                placeholder="Message LaunchCheck...",
                rows="1",
                variant="soft",
                size="3",
                flex="1",
                min_width="0",
                max_height="40vh",
                background="transparent",
                box_shadow="none",
                resize="none",
                outline="none",
                _focus={"outline": "none", "box_shadow": "none"},
                disabled=State.is_running,
            ),
            rx.cond(
                State.is_running,
                rx.button(
                    rx.icon("square", size=16),
                    on_click=State.stop_report,
                    aria_label="Stop",
                    border_radius="999px",
                    background="#111111",
                    color="white",
                    cursor="pointer",
                ),
                rx.button(
                    rx.icon("arrow-up", size=18),
                    on_click=State.send_message,
                    id="send-btn",
                    aria_label="Send",
                    border_radius="999px",
                    background="#111111",
                    color="white",
                    cursor="pointer",
                ),
            ),
            align="end",
            spacing="2",
            padding="0.45rem 0.55rem 0.45rem 1rem",
            border=f"1px solid {BORDER}",
            border_radius="1.6rem",
            background="white",
            box_shadow="0 6px 24px rgba(16, 24, 40, 0.08)",
            width="100%",
        ),
        rx.text(
            "Answers come from live sources and can be wrong. Not financial or tax advice.",
            size="1",
            color=MUTED,
            text_align="center",
            margin_top="0.4rem",
        ),
        width="100%",
        max_width="760px",
        margin_x="auto",
        padding="0.5rem 1rem 0.9rem",
    )


def header() -> rx.Component:
    return rx.hstack(
        rx.hstack(
            rx.icon("shield-check", size=20, color=ACCENT),
            rx.text("LaunchCheck PK", weight="bold", color=INK),
            align="center",
            spacing="2",
        ),
        rx.button(
            rx.icon("square-pen", size=16),
            "New chat",
            on_click=State.clear_all,
            variant="soft",
            color_scheme="gray",
            size="2",
            cursor="pointer",
        ),
        justify="between",
        align="center",
        width="100%",
        padding="0.6rem 1rem",
        border_bottom=f"1px solid {BORDER}",
        background="white",
    )


def chat_area() -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.cond(
                State.messages.length() == 0,
                rx.cond(State.is_running, rx.box(), empty_state()),
                rx.box(),
            ),
            rx.foreach(State.messages, message_view),
            rx.cond(State.is_running, working_bubble()),
            rx.box(id="chat-end", height="1px"),
            spacing="5",
            align="stretch",
            width="100%",
            max_width="760px",
            margin_x="auto",
            padding="1.2rem 1rem 0.5rem",
        ),
        flex="1",
        overflow_y="auto",
        width="100%",
    )


def index() -> rx.Component:
    return rx.box(
        rx.html(MARKDOWN_CSS),
        header(),
        chat_area(),
        composer(),
        display="flex",
        flex_direction="column",
        height="100vh",
        width="100%",
        background=PAGE_BG,
        color=INK,
    )


# The HTML sanitiser strips target="_blank", so source buttons are opened in a new tab by this handler.
OPEN_SOURCES_IN_NEW_TAB = """
// Composer: Enter sends, Shift+Enter adds a new line, and the box grows with its text.
document.addEventListener('keydown', function (e) {
  var t = e.target;
  if (t && t.id === 'composer-input' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    var b = document.getElementById('send-btn');
    if (b) b.click();
  }
});
document.addEventListener('input', function (e) {
  var t = e.target;
  if (t && t.id === 'composer-input') { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, window.innerHeight * 0.4) + 'px'; }
});
document.addEventListener('click', function (e) {
  var a = e.target.closest && e.target.closest('a.src-btn');
  if (!a) return;
  e.preventDefault();
  window.open(a.href, '_blank', 'noopener,noreferrer');
});
"""

app = rx.App(head_components=[rx.script(OPEN_SOURCES_IN_NEW_TAB)])
app.add_page(index, route="/", title="LaunchCheck PK")
