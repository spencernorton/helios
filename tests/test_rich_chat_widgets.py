"""Native GTK4 tests for inline media, illustrations, charts, diagrams, and rich cards."""

from __future__ import annotations

import base64

import pytest

gi = pytest.importorskip("gi")
cairo = pytest.importorskip("cairo")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
try:
    gi.require_version("GtkSource", "5")
except ValueError:
    pytest.skip("GtkSource 5 unavailable", allow_module_level=True)

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from helios.backend.process.streaming import stable_markdown_prefix  # noqa: E402
from helios.backend.transcript import Turn  # noqa: E402
from helios.widgets.markdown import _inline_markup, _parse, render_markdown  # noqa: E402
from helios.widgets.message_bubble import MessageBubble  # noqa: E402
from helios.widgets.rich_cards import (  # noqa: E402
    ActionsCard,
    BrowserPromptCard,
    CalloutCard,
    DisclosureCard,
    FilesCard,
    GenericRichCard,
    HtmlPreviewCard,
    MetricsCard,
    StepsCard,
    TabsCard,
)
from helios.widgets.rich_charts import ChartCard, MermaidDiagramCard  # noqa: E402
from helios.widgets.rich_media import (  # noqa: E402
    SvgIllustrationCard,
    _ImageGalleryCard,
    _SingleImageCard,
    present_media_lightbox,
)

# Valid 2x2 PNG bytes
_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAEklEQVR42mP8z8BQz0AEYBxVSF+FABJADveWkH6oAAAAAElFTkSuQmCC"
)


def _need_display() -> None:
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("GTK display unavailable")


def _walk(widget: Gtk.Widget) -> list[Gtk.Widget]:
    out = [widget]
    child = widget.get_first_child()
    while child is not None:
        out.extend(_walk(child))
        child = child.get_next_sibling()
    return out


def test_inline_markup_strikethrough_and_kbd():
    assert _inline_markup("~~old~~ and <kbd>Ctrl</kbd>+<kbd>Enter</kbd>") == (
        "<s>old</s> and <tt><b>Ctrl</b></tt>+<tt><b>Enter</b></tt>"
    )


def test_stable_prefix_parse_equivalence_with_rich_constructs():
    corpus = [
        "Intro\n\n<details>\n<summary>Logs</summary>\n\nLine 1\n\nLine 2\n</details>\n\nTail",
        "```svg Architecture Diagram\n<svg viewBox='0 0 100 50'><rect width='100' height='50'/></svg>\n```\n\nNext",
        "> [!NOTE] Context\n> Body line\n\nAfter",
        "- [x] Done\n  - Nested\n- [ ] Todo\n\nEnd",
        "![One](/tmp/a.png)\n![Two](/tmp/b.png)\n\nCaption text",
    ]
    for text in corpus:
        n = stable_markdown_prefix(text)
        assert _parse(text[:n]) + _parse(text[n:]) == _parse(text), text


def test_inline_images_gallery_and_fallback_render(tmp_path):
    _need_display()
    img1 = tmp_path / "shot1.png"
    img2 = tmp_path / "shot2.png"
    img1.write_bytes(_PNG_BYTES)
    img2.write_bytes(_PNG_BYTES)

    single = render_markdown("![Preview](shot1.png)", cwd=str(tmp_path))
    assert any(isinstance(w, _SingleImageCard) for w in _walk(single))

    gallery = render_markdown(
        "![Dark](shot1.png)\n![Light](shot2.png)", cwd=str(tmp_path)
    )
    assert any(isinstance(w, _ImageGalleryCard) for w in _walk(gallery))

    remote = render_markdown("![Remote](https://example.com/a.png)")
    assert any(w.has_css_class("helios-media-fallback") for w in _walk(remote))


def test_svg_illustration_card_renders_and_switches_canvas():
    _need_display()
    md = (
        "```svg System Box\n"
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 60">'
        '<rect width="120" height="60" rx="8" fill="#3584e4"/>'
        "</svg>\n"
        "```\n"
    )
    root = render_markdown(md)
    cards = [w for w in _walk(root) if isinstance(w, SvgIllustrationCard)]
    assert len(cards) == 1
    card = cards[0]
    assert card._stack.get_visible_child_name() == "preview"
    card._on_cycle_canvas(Gtk.Button())
    assert card._stage_wrap.has_css_class("helios-svg-canvas-light")
    card._on_cycle_canvas(Gtk.Button())
    assert card._stage_wrap.has_css_class("helios-svg-canvas-dark")


def test_charts_and_mermaid_draw_cleanly_on_cairo_surface():
    _need_display()
    for chart_type in ("hbar", "bar", "line", "progress"):
        md = (
            "```helios-chart\n"
            f'{{"chart": "{chart_type}", "title": "Perf", "unit": "ms", '
            '"data": [{"label": "A", "value": 12}, {"label": "B", "value": 24, "tone": "success"}]}\n'
            "```"
        )
        root = render_markdown(md)
        charts = [w for w in _walk(root) if isinstance(w, ChartCard)]
        assert len(charts) == 1
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 480, 220)
        cr = cairo.Context(surf)
        charts[0]._canvas._on_draw(charts[0]._canvas, cr, 480, 220)

    for mermaid_src in (
        "flowchart LR\n  A[Input] --> B{Check}\n  B -->|ok| C([Done])\n",
        "sequenceDiagram\n  User->>Helios: Render\n  Helios-->>User: Ready\n",
    ):
        root = render_markdown(f"```mermaid\n{mermaid_src}```")
        cards = [w for w in _walk(root) if isinstance(w, MermaidDiagramCard)]
        assert len(cards) == 1
        areas = [w for w in _walk(cards[0]) if isinstance(w, Gtk.DrawingArea)]
        assert areas
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 520, 240)
        cr = cairo.Context(surf)
        areas[0]._on_draw(areas[0], cr, 520, 240)


def test_all_interactive_rich_cards_and_bubble_shutdown(tmp_path):
    _need_display()
    folder = tmp_path / "output"
    folder.mkdir()
    page = folder / "preview.html"
    page.write_text("<h1>Hello</h1>", encoding="utf-8")

    md = "\n\n".join([
        "> [!WARNING] Heads up\n> Check the build log.",
        "<details>\n<summary>Inspect details</summary>\n\nHidden **markdown** body.\n</details>",
        f"```helios-browser\ntitle: UI Mockup\nurl: {page}\ndescription: Inspect layout\n```",
        f"```helios-files\ntitle: Generated Files\n- {folder} | Output Folder\n- {page} | Preview HTML\n```",
        '```helios-metrics\n{"title": "Summary", "items": [{"label": "Pass", "value": "100%", "delta": "+2", "tone": "success"}]}\n```',
        '```helios-steps\n{"title": "Plan", "steps": [{"title": "Parse", "status": "done"}, {"title": "Render", "status": "active"}]}\n```',
        '```helios-tabs\n{"title": "Diff", "tabs": [{"label": "Before", "body": "Old"}, {"label": "After", "body": "New"}]}\n```',
        '```helios-actions\n{"title": "Next", "actions": [{"label": "Open", "kind": "browser", "target": "http://localhost:8080"}, {"label": "Reply", "kind": "composer", "target": "Looks good"}]}\n```',
        "```helios-html\n<div>Interactive widget</div>\n```",
        '```helios-card\n{"title": "Release Ready", "badge": "OK", "tone": "success", "fields": {"Tag": "v1.0"}}\n```',
        "- [x] Complete\n  - Nested sub-item\n- [ ] Pending",
        "| A | B | C | D | E |\n| --- | --- | --- | --- | --- |\n| 1 | 2 | 3 | 4 | 5 |",
    ])

    turn = Turn(role="assistant")
    turn.add("text", md)
    bubble = MessageBubble(turn, cwd=str(tmp_path))
    nodes = _walk(bubble)

    for expected in (
        CalloutCard,
        DisclosureCard,
        BrowserPromptCard,
        FilesCard,
        MetricsCard,
        StepsCard,
        TabsCard,
        ActionsCard,
        HtmlPreviewCard,
        GenericRichCard,
    ):
        assert any(isinstance(w, expected) for w in nodes), f"missing {expected.__name__}"

    # Open disclosure lazily and verify nested body renders
    disclosure = next(w for w in nodes if isinstance(w, DisclosureCard))
    toggle = next(w for w in _walk(disclosure) if isinstance(w, Gtk.ToggleButton))
    toggle.set_active(True)
    assert disclosure._revealer.get_reveal_child() is True
    assert disclosure._built is True

    # Shutdown cleans up nested preview cards cleanly
    bubble.shutdown()


def test_directory_link_routes_to_file_manager_action(tmp_path):
    _need_display()
    folder = tmp_path / "workspace"
    folder.mkdir()

    fired: list[tuple[str, str]] = []
    win = Gtk.Window()
    group = Gio.SimpleActionGroup()
    fm_act = Gio.SimpleAction.new("open-file-manager", GLib.VariantType.new("s"))
    fm_act.connect("activate", lambda _a, p: fired.append(("files", p.get_string())))
    media_act = Gio.SimpleAction.new("open-media", GLib.VariantType.new("s"))
    media_act.connect("activate", lambda _a, p: fired.append(("media", p.get_string())))
    group.add_action(fm_act)
    group.add_action(media_act)
    win.insert_action_group("win", group)

    doc = folder / "notes.md"
    doc.write_text("hi", encoding="utf-8")

    box = render_markdown(
        f"Open [folder]({folder.as_uri()}) or [file]({doc.as_uri()}).",
        cwd=str(tmp_path),
    )
    win.set_child(box)
    labels = [w for w in _walk(box) if isinstance(w, Gtk.Label) and '<a href="' in w.get_label()]
    assert labels
    try:
        labels[0].emit("activate-link", folder.as_uri())
        labels[0].emit("activate-link", doc.as_uri())
        assert fired == [("files", str(folder.resolve())), ("media", doc.as_uri())]
    finally:
        win.destroy()


def test_lightbox_dialog_opens_and_closes(tmp_path):
    _need_display()
    img = tmp_path / "pic.png"
    img.write_bytes(_PNG_BYTES)

    from helios.widgets.rich_media import LightboxItem, load_full_texture

    win = Gtk.Window()
    btn = Gtk.Button(label="Anchor")
    win.set_child(btn)
    win.present()
    try:
        dialog = present_media_lightbox(
            btn,
            [
                LightboxItem(
                    title="pic.png",
                    subtitle="2×2",
                    texture_loader=lambda: load_full_texture(img),
                    file_path=img,
                )
            ],
        )
        assert dialog is not None
        dialog.force_close()
    finally:
        win.destroy()


def test_removing_a_rich_reply_releases_nested_native_widgets():
    import gc

    from helios.widgets.code_block import _THEME_SUBSCRIBERS
    from helios.widgets.rich_charts import _CANVAS_SUBSCRIBERS

    _need_display()
    turn = Turn(role="assistant")
    turn.add("text", """<details>
<summary>More</summary>

Details
</details>

```python
print(1)
```

```helios-chart
{"chart":"bar","title":"Counts","data":[{"label":"A","value":1}]}
```

```mermaid
flowchart LR
 A --> B
```

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><rect width="80" height="66"/></svg>
```

```helios-html
<div>Hi</div>
```

```helios-browser
title: Example
url: https://example.com
```""")
    bubble = MessageBubble(turn)
    parent = Gtk.Box()
    parent.append(bubble)
    refs = [(type(w).__name__, w.weak_ref()) for w in _walk(bubble)
            if type(w).__module__.startswith("helios.")]
    assert {"CodeBlock", "DisclosureCard", "ChartCard", "HtmlPreviewCard"} <= {n for n, _ in refs}
    # The native parent alone now owns the reply. Both theme tracking and
    # callbacks must keep working even when GTK recreates a Python wrapper.
    del bubble
    gc.collect()
    assert all(ref()._buf in _THEME_SUBSCRIBERS for n, ref in refs if n == "CodeBlock")
    assert all(ref() in _CANVAS_SUBSCRIBERS for n, ref in refs if n.endswith("Canvas"))
    parent.get_first_child().shutdown()
    parent.remove(parent.get_first_child())
    gc.collect()
    assert not [name for name, ref in refs if ref() is not None]


def test_copy_feedback_preserves_custom_action_label_and_icon(monkeypatch):
    from helios.backend.rich_chat import ActionItem
    from helios.widgets.rich_cards import _build_action_button

    _need_display()
    button = _build_action_button(ActionItem("Copy", "copy", "text", icon="starred-symbolic"))
    content = button.get_child()
    restore = []
    monkeypatch.setattr(GLib, "timeout_add", lambda ms, callback: restore.append(callback) or 1)
    button.emit("clicked")
    assert content.get_first_child().get_icon_name() == "object-select-symbolic"
    assert restore.pop()() is False
    assert content.get_first_child().get_icon_name() == "starred-symbolic"
    assert button.get_child().get_last_child().get_text() == "Copy"
