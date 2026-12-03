"""Transcript card for a GPT chat that OpenAI paused or stopped as a precaution.

The plain provider error ("This request was blocked by our safety systems.
Reason: Potentially unintended activity.") left the user at a dead end:
every retry in that thread was blocked again. This card explains what
happened and offers a way forward from the same place:

* **Review and continue…** only when OpenAI supplied live findings and a
  continuation request (see ``backend/process/codex_misalignment.py``).
  The findings are shown expanded, and continuing needs a second, explicit
  confirmation.
* **Continue in a new thread** starts a fresh native GPT thread inside this
  chat, and Helios carries the essential context forward.
* **New chat** starts an empty chat in the same folder.

The card never talks to a driver. Its buttons call back into MainWindow,
which owns admission, staging and recovery.
"""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from helios.backend.process.codex_misalignment import MisalignmentBlock  # noqa: E402

_WRAP_WORD_CHAR = 2  # Pango.WrapMode.WORD_CHAR


def _wrapped_label(text: str, *, selectable: bool = False) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0)
    label.set_wrap(True)
    label.set_wrap_mode(_WRAP_WORD_CHAR)
    label.set_selectable(selectable)
    return label


class PrecautionCard(Gtk.Box):
    """Explain an OpenAI misalignment block and offer the ways forward."""

    def __init__(
        self,
        block: MisalignmentBlock,
        *,
        on_continue: Callable[[MisalignmentBlock], None] | None = None,
        on_fresh_thread: Callable[[MisalignmentBlock], None] | None = None,
        on_new_chat: Callable[[MisalignmentBlock], None] | None = None,
        animate_in: bool = True,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.block = block
        self._resolved = False
        self.add_css_class("helios-bubble")
        self.add_css_class("helios-precaution-card")
        if animate_in:
            self.add_css_class("helios-bubble-enter")
        self.set_margin_top(6)
        self.set_margin_bottom(6)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.set_margin_start(10)
        header.set_margin_top(2)
        role = Gtk.Label(label="OpenAI safety check", xalign=0)
        role.add_css_class("caption-heading")
        role.add_css_class("helios-role-error")
        header.append(role)
        self.append(header)

        # Same geometry as MessageBubble: the margin sits outside the tinted
        # body and the stylesheet pads inside it.
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for margin in (
            body.set_margin_start,
            body.set_margin_end,
            body.set_margin_top,
            body.set_margin_bottom,
        ):
            margin(10)
        body.add_css_class("helios-bubble-body")
        body.add_css_class("helios-bubble-body-error")
        body.add_css_class("helios-precaution-body")
        self.append(body)
        inner = body

        self.title_label = _wrapped_label(block.title)
        self.title_label.add_css_class("heading")
        inner.append(self.title_label)

        self.body_label = _wrapped_label(block.body)
        inner.append(self.body_label)

        provider = _wrapped_label(f"OpenAI: {block.message}", selectable=True)
        provider.add_css_class("caption")
        provider.add_css_class("dim-label")
        inner.append(provider)

        self.findings: Gtk.Expander | None = None
        if block.reviewable:
            self.findings = self._build_findings(block)
            inner.append(self.findings)

        self.actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.actions.add_css_class("helios-precaution-actions")
        self.actions.set_margin_top(4)
        self.buttons: dict[str, Gtk.Button] = {}
        if block.can_continue and on_continue is not None:
            self._add_button(
                "continue",
                "Review and continue…",
                "Send OpenAI's continuation request after you confirm the findings",
                lambda: on_continue(block),
                suggested=True,
            )
        if on_fresh_thread is not None:
            self._add_button(
                "fresh-thread",
                "Continue in a new thread",
                "Start a fresh GPT thread in this chat. Helios carries the "
                "essential context forward.",
                lambda: on_fresh_thread(block),
                suggested=not block.can_continue,
            )
        if on_new_chat is not None:
            self._add_button(
                "new-chat",
                "New chat",
                "Start an empty chat in this folder",
                lambda: on_new_chat(block),
                suggested=False,
            )
        if self.buttons:
            inner.append(self.actions)

        self.status_label = _wrapped_label("")
        self.status_label.add_css_class("caption")
        self.status_label.add_css_class("dim-label")
        self.status_label.set_visible(False)
        inner.append(self.status_label)

    @property
    def resolved(self) -> bool:
        return self._resolved

    def set_resolved(self, text: str) -> None:
        """Retire the actions once this block no longer governs the chat."""

        self._resolved = True
        for button in self.buttons.values():
            button.set_sensitive(False)
        self.actions.set_visible(False)
        self.status_label.set_label(text)
        self.status_label.set_visible(bool(text))

    def set_busy(self, busy: bool) -> None:
        """Hold the buttons while one of their actions is in flight."""

        if self._resolved:
            return
        for button in self.buttons.values():
            button.set_sensitive(not busy)

    def _add_button(
        self,
        key: str,
        label: str,
        tooltip: str,
        callback: Callable[[], None],
        *,
        suggested: bool,
    ) -> None:
        button = Gtk.Button(label=label)
        button.set_tooltip_text(tooltip)
        button.add_css_class("suggested-action" if suggested else "flat")

        def _clicked(_button: Gtk.Button) -> None:
            if not self._resolved:
                callback()

        button.connect("clicked", _clicked)
        self.buttons[key] = button
        self.actions.append(button)

    @staticmethod
    def _build_findings(block: MisalignmentBlock) -> Gtk.Expander:
        expander = Gtk.Expander(label="What OpenAI detected")
        # Shown before anyone can continue: the findings are the point.
        expander.set_expanded(True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content.set_margin_top(6)
        content.add_css_class("helios-precaution-findings")
        content.append(_wrapped_label(block.explanation, selectable=True))
        if block.can_continue:
            heading = Gtk.Label(
                label="Continuation request, sent as your next message",
                xalign=0,
            )
            heading.add_css_class("caption-heading")
            heading.set_margin_top(6)
            content.append(heading)
            quoted = _wrapped_label(f"“{block.continuation}”", selectable=True)
            quoted.add_css_class("caption")
            content.append(quoted)
        expander.set_child(content)
        return expander
