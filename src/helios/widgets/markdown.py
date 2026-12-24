"""Rich Markdown → native GTK4/libadwaita widget tree.

Renders standard Markdown plus rich interactive surfaces for every model in
Helios (Claude, Codex/GPT, Gemini/Antigravity, Muse, Kimi, OpenRouter):

  * fenced code blocks (```lang)             -> CodeBlock (GtkSourceView5)
  * inline SVG illustrations (```svg)        -> SvgIllustrationCard
  * Mermaid diagrams (```mermaid)            -> MermaidDiagramCard (Cairo)
  * structured rich blocks (```helios-*)     -> BrowserPromptCard, FilesCard,
                                                ChartCard, MetricsCard, StepsCard,
                                                TabsCard, ActionsCard, HtmlPreviewCard,
                                                GenericRichCard
  * standalone image paragraphs (![a](p))    -> InlineImageCard / ImageGalleryCard
  * GitHub-style callouts (> [!NOTE] ...)    -> CalloutCard
  * collapsible disclosures (<details>)      -> DisclosureCard (Gtk.Revealer)
  * ATX headings (# .. ######)               -> Gtk.Label with title-N CSS
  * nested unordered / ordered / task lists  -> indented rows with checkboxes
  * GFM-style pipe tables                    -> accessible compact row grid
  * blockquotes (> )                         -> styled accent-rail quote
  * horizontal rules (---, ***, ___)         -> Gtk.Separator
  * inline: **bold**, *italic*, ~~strike~~, `code`, <kbd>, [link](url), bare URLs
  * paragraphs                               -> Gtk.Label with Pango markup

The output is a Gtk.Box of vertically-stacked widgets, ready to slot into a
MessageBubble.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from helios.backend.browser_target import is_preview_link, resolve_directory
from helios.backend.rich_chat import (
    ActionsBlock,
    BrowserPromptBlock,
    CalloutBlock,
    ChartBlock,
    DetailsBlock,
    FilesBlock,
    HtmlPreviewBlock,
    ImageGalleryBlock,
    MermaidDiagram,
    MetricsBlock,
    RichCardBlock,
    StepsBlock,
    SvgBlock,
    TabsBlock,
    classify_rich_fence,
    extract_standalone_images,
    parse_callout,
    parse_fence_info,
    parse_task_item,
)
from helios.desktop import CODE_FONT, WINDOWS
from helios.widgets.code_block import CodeBlock
from helios.widgets.rich_cards import (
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
from helios.widgets.rich_charts import ChartCard, MermaidDiagramCard
from helios.widgets.rich_media import SvgIllustrationCard, build_image_gallery_widget

_MAX_NESTED_DEPTH = 4


# --- Block model -----------------------------------------------------------


@dataclass(slots=True)
class _ListItem:
    text: str
    indent: int = 0
    checked: bool | None = None
    number: int = 0


@dataclass(slots=True)
class _Block:
    kind: str  # para | heading | ul | ol | table | quote | rule | code | callout | details | gallery
    text: str = ""
    level: int = 0
    lang: str = ""
    items: list[str] | None = None  # kept for simple/legacy callers
    list_items: list[_ListItem] | None = None
    table_header: list[str] | None = None
    table_rows: list[list[str]] | None = None
    table_alignments: list[str] | None = None
    rich: object | None = None


# --- Public API ------------------------------------------------------------


def render_markdown(text: str, *, cwd: str = "", _depth: int = 0) -> Gtk.Widget:
    """Returns a Gtk.Box stacking all rendered blocks."""
    container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    container.set_hexpand(True)
    for block in _parse(text):
        widget = _render_block(block, cwd=cwd, depth=_depth)
        if widget is not None:
            container.append(widget)
    return container


# --- Block parser ----------------------------------------------------------


_FENCE = re.compile(r"^(?:(`{3,})\s*([^`\r\n]*)|(~{3,})\s*([^\r\n]*))\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_RULE = re.compile(r"^(?:[-*_])(?:\s*[-*_]){2,}\s*$")
_UL_ITEM = re.compile(r"^(\s{0,8})[-*+]\s+(.+)$")
_OL_ITEM = re.compile(r"^(\s{0,8})(\d+)[.)]\s+(.+)$")
_QUOTE = re.compile(r"^>\s?(.*)$")
_TABLE_DELIMITER = re.compile(r"^(:)?-{3,}(:)?$")
_DETAILS_OPEN = re.compile(r"^<details(\s+open)?\s*>\s*$", re.IGNORECASE)
_DETAILS_CLOSE = re.compile(r"^</details>\s*$", re.IGNORECASE)
_SUMMARY_INLINE = re.compile(r"^<summary>(.*?)</summary>\s*$", re.IGNORECASE)


def _split_table_row(line: str) -> list[str] | None:
    """Split one pipe row, honoring backslash-escaped pipes.

    ``None`` means the line has no delimiter pipe and therefore cannot be a
    table row.  Leading/trailing wrapper pipes are optional.  Backslashes only
    receive special treatment immediately before a pipe; all other Markdown
    escapes are left for the inline renderer.
    """
    source = line.strip()
    if not source:
        return None

    cells: list[str] = []
    cell: list[str] = []
    saw_delimiter = False
    ended_with_delimiter = False
    i = 0
    while i < len(source):
        char = source[i]
        if char == "\\":
            run_start = i
            while i < len(source) and source[i] == "\\":
                i += 1
            slash_count = i - run_start
            if i < len(source) and source[i] == "|":
                cell.extend("\\" * (slash_count // 2))
                if slash_count % 2:
                    cell.append("|")
                    i += 1
                    ended_with_delimiter = False
                    continue
                # An even slash run leaves the pipe unescaped.  Fall through
                # to the delimiter branch after retaining half the slashes.
            else:
                cell.extend("\\" * slash_count)
                ended_with_delimiter = False
                continue

        if i < len(source) and source[i] == "|":
            cells.append("".join(cell).strip())
            cell = []
            saw_delimiter = True
            ended_with_delimiter = True
            i += 1
            continue

        cell.append(source[i])
        ended_with_delimiter = False
        i += 1

    cells.append("".join(cell).strip())
    if not saw_delimiter:
        return None
    if source.startswith("|"):
        cells.pop(0)
    if ended_with_delimiter:
        cells.pop()
    return cells


def _table_start(lines: list[str], index: int) -> tuple[list[str], list[str]] | None:
    """Return a validated table header and its column alignments."""
    if index + 1 >= len(lines):
        return None
    header = _split_table_row(lines[index])
    delimiters = _split_table_row(lines[index + 1])
    if not header or not delimiters or len(header) != len(delimiters):
        return None

    alignments: list[str] = []
    for cell in delimiters:
        match = _TABLE_DELIMITER.fullmatch(cell)
        if match is None:
            return None
        left, right = match.groups()
        if left and right:
            alignments.append("center")
        elif right:
            alignments.append("right")
        else:
            alignments.append("left")
    return header, alignments


def _indent_level(spaces: str) -> int:
    expanded = spaces.replace("\t", "    ")
    return min(3, len(expanded) // 2)


def _parse(text: str) -> list[_Block]:
    blocks: list[_Block] = []
    lines = text.splitlines()
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]

        # Fenced code / rich block
        m = _FENCE.match(line)
        if m:
            fence = m.group(1) or m.group(3)
            fence_char = fence[0]
            fence_len = len(fence)
            info = (m.group(2) if m.group(1) else m.group(4)) or ""
            i += 1
            buf: list[str] = []
            while i < n:
                close = lines[i]
                stripped_close = close.strip()
                if (
                    close.startswith(fence_char * fence_len)
                    and stripped_close.count(fence_char) >= fence_len
                    and stripped_close.replace(fence_char, "") == ""
                ):
                    i += 1
                    break
                buf.append(lines[i])
                i += 1
            blocks.append(_Block(kind="code", text="\n".join(buf), lang=info.strip()))
            continue

        # Collapsible <details> block
        dm = _DETAILS_OPEN.match(line.strip())
        if dm:
            open_default = bool(dm.group(1))
            i += 1
            depth = 1
            inner: list[str] = []
            while i < n:
                cur = lines[i]
                cur_s = cur.strip()
                if _DETAILS_OPEN.match(cur_s):
                    depth += 1
                elif _DETAILS_CLOSE.match(cur_s):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                inner.append(cur)
                i += 1
            summary = "Details"
            body_lines = inner
            for idx, ln in enumerate(inner):
                sm = _SUMMARY_INLINE.match(ln.strip())
                if sm:
                    summary = sm.group(1).strip() or "Details"
                    body_lines = inner[:idx] + inner[idx + 1:]
                    break
            blocks.append(
                _Block(
                    kind="details",
                    rich=DetailsBlock(
                        summary=summary,
                        body="\n".join(body_lines).strip(),
                        open_default=open_default,
                    ),
                )
            )
            continue

        # Horizontal rule
        if _RULE.match(line.strip()):
            blocks.append(_Block(kind="rule"))
            i += 1
            continue

        # Heading
        m = _HEADING.match(line)
        if m:
            blocks.append(_Block(kind="heading", text=m.group(2).strip(), level=len(m.group(1))))
            i += 1
            continue

        # Blockquote or GitHub-style Callout (> [!NOTE] ...)
        if _QUOTE.match(line):
            buf = []
            while i < n and _QUOTE.match(lines[i]):
                m = _QUOTE.match(lines[i])
                buf.append(m.group(1))
                i += 1
            callout = parse_callout(buf)
            if callout is not None:
                blocks.append(_Block(kind="callout", rich=callout))
            else:
                blocks.append(_Block(kind="quote", text="\n".join(buf).strip()))
            continue

        # Unordered list (with nesting + task checkboxes)
        if _UL_ITEM.match(line):
            items: list[str] = []
            rich_items: list[_ListItem] = []
            while i < n and _UL_ITEM.match(lines[i]):
                m = _UL_ITEM.match(lines[i])
                indent = _indent_level(m.group(1))
                raw_text = m.group(2)
                i += 1
                while (
                    i < n
                    and lines[i].startswith("  ")
                    and not _UL_ITEM.match(lines[i])
                    and not _OL_ITEM.match(lines[i])
                ):
                    raw_text += " " + lines[i].strip()
                    i += 1
                checked, clean_text = parse_task_item(raw_text)
                items.append(raw_text)
                rich_items.append(_ListItem(text=clean_text, indent=indent, checked=checked))
            blocks.append(_Block(kind="ul", items=items, list_items=rich_items))
            continue

        # Ordered list (with nesting)
        if _OL_ITEM.match(line):
            items = []
            rich_items = []
            while i < n and _OL_ITEM.match(lines[i]):
                m = _OL_ITEM.match(lines[i])
                indent = _indent_level(m.group(1))
                num = int(m.group(2))
                raw_text = m.group(3)
                i += 1
                while (
                    i < n
                    and lines[i].startswith("  ")
                    and not _UL_ITEM.match(lines[i])
                    and not _OL_ITEM.match(lines[i])
                ):
                    raw_text += " " + lines[i].strip()
                    i += 1
                items.append(raw_text)
                rich_items.append(_ListItem(text=raw_text, indent=indent, number=num))
            blocks.append(_Block(kind="ol", items=items, list_items=rich_items))
            continue

        # GFM-style table
        table = _table_start(lines, i)
        if table is not None:
            header, alignments = table
            i += 2
            rows: list[list[str]] = []
            while i < n and lines[i].strip():
                row = _split_table_row(lines[i])
                if row is None:
                    break
                normalized = (row + [""] * len(header))[:len(header)]
                rows.append(normalized)
                i += 1
            blocks.append(
                _Block(
                    kind="table",
                    table_header=header,
                    table_rows=rows,
                    table_alignments=alignments,
                )
            )
            continue

        # Blank line — paragraph terminator
        if not line.strip():
            i += 1
            continue

        # Default: paragraph — accumulate until blank line or new block
        buf = [line]
        i += 1
        while i < n:
            nxt = lines[i]
            if (
                not nxt.strip()
                or _FENCE.match(nxt)
                or _DETAILS_OPEN.match(nxt.strip())
                or _table_start(lines, i) is not None
                or _HEADING.match(nxt)
                or _RULE.match(nxt.strip())
                or _QUOTE.match(nxt)
                or _UL_ITEM.match(nxt)
                or _OL_ITEM.match(nxt)
            ):
                break
            buf.append(nxt)
            i += 1
        para_text = " ".join(s.strip() for s in buf)
        standalone_images = extract_standalone_images("\n".join(buf))
        if standalone_images is not None:
            blocks.append(
                _Block(
                    kind="gallery",
                    text=para_text,
                    rich=ImageGalleryBlock(items=standalone_images),
                )
            )
        else:
            blocks.append(_Block(kind="para", text=para_text))

    return blocks


# --- Block renderers -------------------------------------------------------


def _selectable_text(label: Gtk.Label, markup: str, *, cwd: str = "") -> None:
    """Selectable by pointer, but a tab stop only when it holds a link."""
    if WINDOWS and label.get_use_markup():  # where <tt> is Courier New
        label.set_label(label.get_label().replace("<tt>", f'<span face="{CODE_FONT}">').replace("</tt>", "</span>"))
    label.set_selectable(True)
    has_link = '<a href="' in markup
    label.set_focusable(has_link)
    label.set_can_focus(has_link)
    if has_link:
        label.connect("activate-link", _activate_link, cwd)


def _activate_link(label: Gtk.Label, target: str, cwd: str = "") -> bool:
    # Existing local directories open directly in the system file browser.
    directory = resolve_directory(target, cwd)
    if directory is not None:
        label.activate_action("win.open-file-manager", GLib.Variant.new_string(directory))
        return True
    # All previewable files and web URLs use the Helios browser/media action.
    if is_preview_link(target):
        label.activate_action("win.open-media", GLib.Variant.new_string(target))
        return True
    return not target.lower().startswith("mailto:")


def _render_block(block: _Block, *, cwd: str = "", depth: int = 0) -> Gtk.Widget | None:
    def _nested_body(body_text: str) -> Gtk.Widget:
        if depth >= _MAX_NESTED_DEPTH:
            lbl = Gtk.Label(label=body_text, xalign=0)
            lbl.set_wrap(True)
            lbl.set_wrap_mode(2)
            _selectable_text(lbl, escape(body_text), cwd=cwd)
            return lbl
        return render_markdown(body_text, cwd=cwd, _depth=depth + 1)

    if block.kind == "code":
        lang, title = parse_fence_info(block.lang)
        rich = classify_rich_fence(lang, title, block.text, cwd=cwd)
        if rich is not None:
            widget = _render_rich_block(rich, _nested_body, cwd=cwd)
            if widget is not None:
                return widget
        return CodeBlock(block.text, lang)

    if block.kind == "callout" and isinstance(block.rich, CalloutBlock):
        return CalloutCard(block.rich, _nested_body)

    if block.kind == "details" and isinstance(block.rich, DetailsBlock):
        return DisclosureCard(block.rich, _nested_body)

    if block.kind == "gallery" and isinstance(block.rich, ImageGalleryBlock):
        return build_image_gallery_widget(block.rich, cwd=cwd)

    if block.kind == "rule":
        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_margin_top(4)
        sep.set_margin_bottom(4)
        return sep

    if block.kind == "heading":
        markup = _inline_markup(block.text)
        lbl = Gtk.Label(label=markup, xalign=0)
        lbl.set_use_markup(True)
        lbl.set_wrap(True)
        lbl.set_wrap_mode(2)
        _selectable_text(lbl, markup, cwd=cwd)
        css_class = {
            1: "title-2",
            2: "title-3",
            3: "title-4",
            4: "heading",
            5: "heading",
            6: "heading",
        }.get(block.level, "heading")
        lbl.add_css_class(css_class)
        lbl.set_margin_top(4)
        return lbl

    if block.kind == "para":
        markup = _inline_markup(block.text)
        lbl = Gtk.Label(label=markup, xalign=0)
        lbl.set_use_markup(True)
        lbl.set_wrap(True)
        lbl.set_wrap_mode(2)  # PANGO_WRAP_WORD_CHAR
        _selectable_text(lbl, markup, cwd=cwd)
        lbl.set_xalign(0)
        lbl.set_hexpand(True)
        return lbl

    if block.kind == "quote":
        markup = _inline_markup(block.text)
        lbl = Gtk.Label(label=markup, xalign=0)
        lbl.set_use_markup(True)
        lbl.set_wrap(True)
        lbl.set_wrap_mode(2)
        _selectable_text(lbl, markup, cwd=cwd)
        lbl.add_css_class("helios-blockquote")
        return lbl

    if block.kind in ("ul", "ol"):
        return _render_list(block, cwd=cwd)

    if block.kind == "table":
        return _render_table(block, cwd=cwd)

    return None


def _render_rich_block(rich: object, render_body, *, cwd: str = "") -> Gtk.Widget | None:
    if isinstance(rich, SvgBlock):
        return SvgIllustrationCard(rich)
    if isinstance(rich, MermaidDiagram):
        return MermaidDiagramCard(rich)
    if isinstance(rich, ChartBlock):
        return ChartCard(rich)
    if isinstance(rich, BrowserPromptBlock):
        return BrowserPromptCard(rich, cwd=cwd)
    if isinstance(rich, FilesBlock):
        return FilesCard(rich, cwd=cwd)
    if isinstance(rich, ImageGalleryBlock):
        return build_image_gallery_widget(rich, cwd=cwd)
    if isinstance(rich, MetricsBlock):
        return MetricsCard(rich)
    if isinstance(rich, StepsBlock):
        return StepsCard(rich, render_body)
    if isinstance(rich, TabsBlock):
        return TabsCard(rich, render_body)
    if isinstance(rich, ActionsBlock):
        return ActionsCard(rich, render_body)
    if isinstance(rich, CalloutBlock):
        return CalloutCard(rich, render_body)
    if isinstance(rich, HtmlPreviewBlock):
        return HtmlPreviewCard(rich)
    if isinstance(rich, RichCardBlock):
        return GenericRichCard(rich, render_body, cwd=cwd)
    return None


_NESTED_BULLETS = ("•", "◦", "▪", "‣")


def _render_list(block: _Block, *, cwd: str = "") -> Gtk.Widget:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
    entries = block.list_items
    if entries is None:
        entries = [_ListItem(text=it, number=i + 1) for i, it in enumerate(block.items or [])]
    for idx, entry in enumerate(entries):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if entry.indent > 0:
            row.set_margin_start(entry.indent * 18)

        if entry.checked is not None:
            check = Gtk.Box()
            check.add_css_class("helios-task-box")
            check.add_css_class("helios-task-done" if entry.checked else "helios-task-open")
            check.set_valign(Gtk.Align.START)
            check.set_margin_top(2)
            if entry.checked:
                ic = Gtk.Image.new_from_icon_name("object-select-symbolic")
                ic.set_pixel_size(11)
                check.append(ic)
            row.append(check)
        elif block.kind == "ul":
            glyph = _NESTED_BULLETS[min(entry.indent, len(_NESTED_BULLETS) - 1)]
            bullet = Gtk.Label(label=glyph, xalign=0)
            bullet.add_css_class("helios-bullet")
            bullet.set_valign(Gtk.Align.START)
            bullet.set_margin_top(0)
            row.append(bullet)
        else:
            num = entry.number or (idx + 1)
            bullet = Gtk.Label(label=f"{num}.", xalign=0)
            bullet.add_css_class("helios-bullet")
            bullet.set_valign(Gtk.Align.START)
            bullet.set_margin_top(0)
            row.append(bullet)

        markup = _inline_markup(entry.text)
        text_lbl = Gtk.Label(label=markup, xalign=0)
        text_lbl.set_use_markup(True)
        text_lbl.set_wrap(True)
        text_lbl.set_wrap_mode(2)
        _selectable_text(text_lbl, markup, cwd=cwd)
        text_lbl.set_hexpand(True)
        text_lbl.set_xalign(0)
        if entry.checked is True:
            text_lbl.add_css_class("helios-task-done-text")
        row.append(text_lbl)

        box.append(row)
    return box


class _TableScroller(Gtk.ScrolledWindow):
    """Shows all of a wide table. GTK would reserve the height of cells that do
    not wrap, and cut off the last rows when they do."""

    def do_get_request_mode(self) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation: Gtk.Orientation, size: int) -> tuple[int, int, int, int]:
        if orientation == Gtk.Orientation.HORIZONTAL or size < 0:
            return Gtk.ScrolledWindow.do_measure(self, orientation, size)
        table = self.get_child()
        width = max(size, table.measure(Gtk.Orientation.HORIZONTAL, -1).minimum)
        height = table.measure(orientation, width).natural
        return height, height, -1, -1


def _render_table(block: _Block, *, cwd: str = "") -> Gtk.Widget:
    """Render a pipe table as semantic rows rather than raw Markdown text."""
    table = Gtk.ListBox(accessible_role=Gtk.AccessibleRole.TABLE)
    table.set_selection_mode(Gtk.SelectionMode.NONE)
    table.set_hexpand(True)
    table.add_css_class("boxed-list")
    table.add_css_class("helios-markdown-table")

    header = block.table_header or []
    alignments = block.table_alignments or []
    _append_table_row(table, header, alignments, header=True, cwd=cwd)
    for cells in block.table_rows or []:
        _append_table_row(table, cells, alignments, header=False, cwd=cwd)
    if len(header) >= 5:
        scroller = _TableScroller()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_child(table)
        return scroller
    return table


def _append_table_row(
    table: Gtk.ListBox,
    cells: list[str],
    alignments: list[str],
    *,
    header: bool,
    cwd: str = "",
) -> None:
    row = Gtk.ListBoxRow(accessible_role=Gtk.AccessibleRole.ROW)
    row.set_activatable(False)
    row.set_selectable(False)
    if header:
        row.add_css_class("helios-table-header")

    columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    columns.set_homogeneous(True)
    for index, text in enumerate(cells):
        role = Gtk.AccessibleRole.COLUMN_HEADER if header else Gtk.AccessibleRole.CELL
        label = Gtk.Label(xalign=0, accessible_role=role)
        markup = _inline_markup(text)
        label.set_markup(f"<b>{markup}</b>" if header else markup)
        label.set_wrap(True)
        label.set_wrap_mode(2)  # PANGO_WRAP_WORD_CHAR
        _selectable_text(label, markup, cwd=cwd)
        label.set_hexpand(True)
        label.set_halign(Gtk.Align.FILL)
        label.set_valign(Gtk.Align.START)
        label.set_width_chars(8 if len(cells) >= 5 else 1)  # a wide table scrolls instead
        label.set_max_width_chars(48)
        label.set_margin_start(6)
        label.set_margin_end(6)
        label.set_margin_top(4)
        label.set_margin_bottom(4)
        alignment = alignments[index] if index < len(alignments) else "left"
        label.set_xalign({"left": 0.0, "center": 0.5, "right": 1.0}[alignment])
        columns.append(label)

    row.set_child(columns)
    table.append(row)


# --- Inline markup ---------------------------------------------------------


_LINK_ADDRESS = r"(?:https?://|file://|helios-file://|(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1\]):\d+)"
_INLINE_TOKEN = re.compile(
    r"(?P<code>`[^`]+`)"
    r"|(?P<kbd><kbd>[^<\n]{1,32}</kbd>)"
    r"|(?P<image>!)?\[(?P<label>[^\[\]\n]*)\]\("
    r"(?P<destination><[^<>\n]+>|(?:[^()\n]|\([^()\n]*\))+)\)"
    rf"|<(?P<autolink>{_LINK_ADDRESS}[^<>\s]*)>"
    rf"|(?<![\w/])(?P<bare>{_LINK_ADDRESS}[^\s<>`]*)",
    re.IGNORECASE,
)
_LINK_TITLE = re.compile(r"""\s+(?:"[^"]*"|'[^']*')$""")


def _emphasis(safe: str) -> str:
    # Strikethrough (~~...~~)
    safe = re.sub(r"~~([^~\n]+?)~~", r"<s>\1</s>", safe)

    # Bold (**...** or __...__) — non-greedy, no line break
    safe = re.sub(r"\*\*([^*]+?)\*\*", r"<b>\1</b>", safe)
    safe = re.sub(r"__([^_]+?)__", r"<b>\1</b>", safe)

    # Italic (*...* or _..._) — careful not to match remaining stars
    safe = re.sub(r"(?<![*\w])\*([^*\n]+?)\*(?!\w)", r"<i>\1</i>", safe)
    return re.sub(r"(?<![_\w])_([^_\n]+?)_(?!\w)", r"<i>\1</i>", safe)


def _inline_markup(text: str) -> str:
    # Insert our own markup for complete code/kbd/link tokens before applying
    # emphasis, so markup in a URL never changes the actual destination.
    tokens: list[str] = []

    def stash(markup: str) -> str:
        tokens.append(markup)
        return f"\x01{len(tokens) - 1}\x01"

    def inline(match: re.Match[str]) -> str:
        if code := match["code"]:
            return stash(f"<tt>{escape(code[1:-1], quote=False)}</tt>")
        if kbd := match["kbd"]:
            inner = kbd[5:-6].strip()
            return stash(f"<tt><b>{escape(inner, quote=False)}</b></tt>")
        trailing = ""
        if bare := match["bare"]:
            if bare.lower().startswith(("http://", "https://")):
                bare = bare.rstrip(".,;:!?\"'")
            while bare.endswith(")") and bare.count(")") > bare.count("("):
                bare = bare[:-1]
            trailing = match["bare"][len(bare):]
            target = bare
        else:
            target = match["autolink"] or match["destination"].strip()
            if match["destination"]:
                target = _LINK_TITLE.sub("", target)
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1]
        name = match["label"]
        label = escape(name or ("Open image" if match["image"] else target), quote=False)
        if name:
            label = _emphasis(label)
        if is_preview_link(target) or target.lower().startswith("mailto:"):
            label = f'<a href="{escape(target)}">{label}</a>'
        return stash(label) + trailing

    text = text.replace("\x00", "").replace("\x01", "")
    parts: list[str] = []
    cursor = 0
    for match in _INLINE_TOKEN.finditer(text):
        parts.append(escape(text[cursor:match.start()], quote=False))
        parts.append(inline(match))
        cursor = match.end()
    parts.append(escape(text[cursor:], quote=False))
    return re.sub(r"\x01(\d+)\x01", lambda m: tokens[int(m[1])], _emphasis("".join(parts)))
