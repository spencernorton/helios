"""GTK-free tests for the rich chat parser, schema normalization, and path safety."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from helios.backend import browser_target, rich_chat
from helios.backend.process.streaming import stable_markdown_prefix

SRC = Path(__file__).resolve().parent.parent / "src"


def test_rich_chat_module_imports_no_gi():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, helios.backend.rich_chat as m; "
            "assert not [x for x in sys.modules if x == 'gi' or x.startswith('gi.')]",
        ],
        env={**os.environ, "PYTHONPATH": str(SRC)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_parse_callout_variants_and_custom_title():
    note = rich_chat.parse_callout(["[!NOTE]", "First line", "Second line"])
    assert note == rich_chat.CalloutBlock(kind="note", title="Note", body="First line\nSecond line")

    tip = rich_chat.parse_callout(["[!TIP] Shortcut", "Press Ctrl+K."])
    assert tip == rich_chat.CalloutBlock(kind="tip", title="Shortcut", body="Press Ctrl+K.")

    warn = rich_chat.parse_callout(["[!WARNING]", "Careful."])
    assert warn is not None and warn.kind == "warning" and warn.title == "Warning"

    assert rich_chat.parse_callout(["Plain quote"]) is None


def test_parse_task_item():
    assert rich_chat.parse_task_item("[x] Shipped") == (True, "Shipped")
    assert rich_chat.parse_task_item("[X] Also done") == (True, "Also done")
    assert rich_chat.parse_task_item("[ ] Still open") == (False, "Still open")
    assert rich_chat.parse_task_item("Regular bullet") == (None, "Regular bullet")


def test_extract_standalone_images_single_gallery_and_rejections():
    one = rich_chat.extract_standalone_images('![Hero](out/hero.png "Dark theme")')
    assert one == [rich_chat.ImageItem(src="out/hero.png", alt="Hero", caption="Dark theme")]

    two = rich_chat.extract_standalone_images(
        "![Dark](<shots/dark (1).png>)\n![Light](shots/light.png)"
    )
    assert two is not None and len(two) == 2
    assert two[0].src == "shots/dark (1).png"
    assert two[1].alt == "Light"

    assert rich_chat.extract_standalone_images("Inline ![img](a.png) in prose") is None
    assert rich_chat.extract_standalone_images("![bad](javascript:alert(1))") is None


def test_parse_svg_block_extracts_metadata_and_blocks_scripts():
    svg = '<svg viewBox="0 0 320 180"><title>Flow</title><rect width="320" height="180"/></svg>'
    parsed = rich_chat.parse_svg_block(svg)
    assert parsed is not None
    assert parsed.title == "Flow"
    assert parsed.width == 320 and parsed.height == 180
    assert 'xmlns="http://www.w3.org/2000/svg"' in parsed.svg

    assert rich_chat.parse_svg_block("<svg><script>alert(1)</script></svg>") is None
    assert rich_chat.parse_svg_block('<svg onload="x()"></svg>') is None
    assert rich_chat.parse_svg_block("<div>not svg</div>") is None


def test_parse_mermaid_flowchart_and_sequence():
    flow = rich_chat.parse_mermaid(
        "flowchart LR\n"
        "  A[Prompt] --> B{Model}\n"
        "  B -->|rich| C([Card]) & D((SVG))\n"
        "  C -.-> E[(Cache)]\n",
        title="Pipeline",
    )
    assert flow is not None
    assert flow.kind == "flowchart"
    assert flow.direction == "LR"
    assert flow.title == "Pipeline"
    shapes = {n.id: n.shape for n in flow.nodes}
    assert shapes == {"A": "rect", "B": "diamond", "C": "stadium", "D": "circle", "E": "cylinder"}
    assert len(flow.edges) == 4
    assert any(e.src == "B" and e.dst == "C" and e.label == "rich" for e in flow.edges)
    assert any(e.src == "C" and e.dst == "E" and e.style == "dotted" for e in flow.edges)

    seq = rich_chat.parse_mermaid(
        "sequenceDiagram\n"
        "  actor U as User\n"
        "  participant H as Helios\n"
        "  U->>H: Send prompt\n"
        "  Note over H: Render cards\n"
        "  H-->>U: Stream reply\n"
    )
    assert seq is not None
    assert seq.kind == "sequence"
    assert seq.participants == [("U", "User"), ("H", "Helios")]
    assert [m.style for m in seq.messages] == ["solid", "note", "dotted"]

    assert rich_chat.parse_mermaid("gantt\n  title Unsupported") is None


def test_classify_rich_fences_all_types_and_code_passthrough(tmp_path):
    html_file = tmp_path / "mockup.html"
    html_file.write_text("<h1>Hi</h1>", encoding="utf-8")

    # Browser prompt (KV format)
    browser = rich_chat.classify_rich_fence(
        "helios-browser",
        "",
        f"title: Mockup Preview\nurl: {html_file}\ndescription: Check both themes\n",
        cwd=str(tmp_path),
    )
    assert isinstance(browser, rich_chat.BrowserPromptBlock)
    assert browser.title == "Mockup Preview"
    assert browser.scope_kind == "local"

    # Files card (line list)
    files = rich_chat.classify_rich_fence(
        "helios-files",
        "Artifacts",
        f"- {html_file} | Mockup | Interactive preview\n- {tmp_path} | Workspace\n",
        cwd=str(tmp_path),
    )
    assert isinstance(files, rich_chat.FilesBlock)
    assert files.title == "Artifacts"
    assert len(files.items) == 2

    # Chart (JSON with trailing comma)
    chart = rich_chat.classify_rich_fence(
        "helios-chart",
        "",
        '{"chart": "bar", "title": "Latency", "unit": "ms", "data": [{"label": "A", "value": 12}, {"label": "B", "value": 28},]}',
    )
    assert isinstance(chart, rich_chat.ChartBlock)
    assert chart.chart_type == "bar" and len(chart.items) == 2

    # Metrics
    metrics = rich_chat.classify_rich_fence(
        "helios-metrics",
        "Build",
        '{"items": [{"label": "Tests", "value": "1940", "delta": "+24", "tone": "success"}]}',
    )
    assert isinstance(metrics, rich_chat.MetricsBlock)
    assert metrics.items[0].tone == "success"

    # Steps
    steps = rich_chat.classify_rich_fence(
        "helios-steps",
        "Release",
        '{"steps": [{"title": "Build", "status": "done"}, {"title": "Verify", "status": "running"}]}',
    )
    assert isinstance(steps, rich_chat.StepsBlock)
    assert [s.status for s in steps.items] == ["done", "active"]

    # Tabs
    tabs = rich_chat.classify_rich_fence(
        "helios-tabs",
        "Compare",
        '{"tabs": [{"label": "Before", "body": "Old"}, {"label": "After", "body": "New"}]}',
    )
    assert isinstance(tabs, rich_chat.TabsBlock) and len(tabs.tabs) == 2

    # Actions
    actions = rich_chat.classify_rich_fence(
        "helios-actions",
        "Next",
        '{"actions": [{"label": "Open", "kind": "browser", "target": "http://localhost:5173"}, '
        '{"label": "Bad", "kind": "browser", "target": "javascript:alert(1)"}, '
        '{"label": "Follow up", "kind": "composer", "target": "Run tests"}]}',
    )
    assert isinstance(actions, rich_chat.ActionsBlock)
    assert [a.kind for a in actions.actions] == ["browser", "composer"]

    # Generic helios dispatch + HTML preview
    card = rich_chat.classify_rich_fence(
        "helios",
        "",
        '{"type": "card", "title": "Summary", "badge": "Ready", "tone": "success", "fields": {"Branch": "main"}}',
    )
    assert isinstance(card, rich_chat.RichCardBlock)
    assert card.fields == [("Branch", "main")]

    html_card = rich_chat.classify_rich_fence("html", "preview", "<div>Hello</div>")
    assert isinstance(html_card, rich_chat.HtmlPreviewBlock)

    # Regular code fences stay code blocks
    assert rich_chat.classify_rich_fence("python", "", "print(1)") is None
    assert rich_chat.classify_rich_fence("html", "", "<div>code</div>") is None


def test_local_directory_and_file_inspection(tmp_path):
    sub = tmp_path / "reports"
    sub.mkdir()
    doc = sub / "index.html"
    doc.write_text("<html>ok</html>", encoding="utf-8")

    assert browser_target.resolve_directory(str(sub)) == str(sub.resolve())
    assert browser_target.resolve_directory(sub.as_uri()) == str(sub.resolve())
    assert browser_target.resolve_directory("reports", str(tmp_path)) == str(sub.resolve())
    assert browser_target.resolve_directory(str(doc)) is None
    assert browser_target.resolve_directory("https://example.com") is None

    dir_info = rich_chat.inspect_file_item(rich_chat.FileItem(path="reports"), str(tmp_path))
    assert dir_info.exists and dir_info.is_dir and "1 item" in dir_info.meta_label
    assert dir_info.icon_name == "folder-symbolic"

    file_info = rich_chat.inspect_file_item(rich_chat.FileItem(path="reports/index.html"), str(tmp_path))
    assert file_info.exists and not file_info.is_dir and file_info.previewable
    assert file_info.icon_name == "helios-html-symbolic"

    missing = rich_chat.inspect_file_item(rich_chat.FileItem(path="missing.txt"), str(tmp_path))
    assert not missing.exists and missing.meta_label == "Not found on disk"


def test_sandboxed_html_document_includes_strict_csp():
    doc = rich_chat.build_sandboxed_html_document("<p>Hello</p>", dark=True)
    assert "Content-Security-Policy" in doc
    assert "default-src 'none'" in doc
    assert "connect-src 'none'" in doc
    assert "<p>Hello</p>" in doc


def test_stable_markdown_prefix_holds_open_details_and_titled_fences():
    open_details = "Before\n\n<details>\n<summary>More</summary>\n\nInside\n\nStill open"
    assert stable_markdown_prefix(open_details) == len("Before\n\n")

    closed_details = "<details>\n<summary>More</summary>\n\nInside\n</details>\n\nAfter"
    n = stable_markdown_prefix(closed_details)
    assert closed_details[:n].endswith("</details>\n\n")

    titled_fence = "Intro\n\n```svg Architecture Diagram\n<svg>\n\n</svg>"
    assert stable_markdown_prefix(titled_fence) == len("Intro\n\n")
