"""GTK-free parser, schema normalizer and safety layer for rich chat blocks.

Every model in Helios (Claude, Codex/GPT, Gemini/Antigravity, Muse, Kimi and
OpenRouter) outputs Markdown text.  This module turns both natural Markdown
constructs (standalone images, SVG illustrations, Mermaid diagrams, GitHub-style
callouts, ``<details>`` disclosures, task lists) and explicit ``helios-*``
fenced blocks (browser open prompt windows, file browser cards, charts,
metrics, steps, tabs, interactive action cards, HTML previews, generic cards)
into typed, validated, GTK-free dataclasses that ``widgets/markdown.py`` and
the ``widgets/rich_*.py`` modules render natively in GTK4/libadwaita.

This module MUST NOT import ``gi`` so every parser, schema, security and
Mermaid/SVG test runs in the headless Python CI lane.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from helios.backend import browser_target, playtest

# --- Constants & Limits -----------------------------------------------------

MAX_SVG_BYTES = 512 * 1024
MAX_HTML_BYTES = 256 * 1024
MAX_IMAGE_FILE_BYTES = 32 * 1024 * 1024
MAX_RICH_ITEMS = 48

IMAGE_SUFFIXES = frozenset({
    "png", "jpg", "jpeg", "webp", "gif", "bmp", "avif", "ico", "tif", "tiff", "svg",
})
RASTER_IMAGE_SUFFIXES = IMAGE_SUFFIXES - {"svg"}

CALLOUT_KINDS: dict[str, tuple[str, str]] = {
    "note": ("Note", "dialog-information-symbolic"),
    "info": ("Note", "dialog-information-symbolic"),
    "tip": ("Tip", "starred-symbolic"),
    "important": ("Important", "emblem-important-symbolic"),
    "warning": ("Warning", "dialog-warning-symbolic"),
    "caution": ("Caution", "dialog-error-symbolic"),
    "error": ("Error", "dialog-error-symbolic"),
    "success": ("Success", "object-select-symbolic"),
}

_FENCE_ALIASES: dict[str, str] = {
    "helios": "helios",
    "helios-card": "card",
    "helios-browser": "browser",
    "browser": "browser",
    "open-browser": "browser",
    "helios-file": "files",
    "helios-files": "files",
    "files": "files",
    "file-links": "files",
    "helios-image": "gallery",
    "helios-gallery": "gallery",
    "gallery": "gallery",
    "helios-chart": "chart",
    "chart": "chart",
    "helios-metrics": "metrics",
    "helios-stats": "metrics",
    "metrics": "metrics",
    "stats": "metrics",
    "helios-steps": "steps",
    "helios-timeline": "steps",
    "steps": "steps",
    "timeline": "steps",
    "helios-tabs": "tabs",
    "helios-compare": "tabs",
    "tabs": "tabs",
    "compare": "tabs",
    "helios-actions": "actions",
    "helios-prompt": "actions",
    "actions": "actions",
    "helios-callout": "callout",
    "callout": "callout",
    "helios-html": "html",
    "helios-preview": "html",
    "helios-playtest": "playtest",
    "playtest": "playtest",
}

_CALLOUT_HEADER_RE = re.compile(
    r"^\[!(NOTE|INFO|TIP|IMPORTANT|WARNING|CAUTION|ERROR|SUCCESS)\](?:\s+(.*))?$",
    re.IGNORECASE,
)
_TASK_ITEM_RE = re.compile(r"^\[([ xX])\]\s+(.*)$")
_STANDALONE_IMAGE_RE = re.compile(
    r"!\[(?P<alt>[^\[\]\n]*)\]\("
    r"(?P<dest><[^<>\n]+>|(?:[^()\n]|\([^()\n]*\))+)\)"
)
_LINK_TITLE_RE = re.compile(r"""\s+(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)')$""")
_SVG_TAG_RE = re.compile(r"<svg\b[^>]*>", re.IGNORECASE | re.DOTALL)
_SVG_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_SVG_VIEWBOX_RE = re.compile(
    r"""viewBox\s*=\s*["']\s*([+-]?[\d.]+)[,\s]+([+-]?[\d.]+)[,\s]+([+-]?[\d.]+)[,\s]+([+-]?[\d.]+)\s*["']""",
    re.IGNORECASE,
)
_SVG_ATTR_NUM_RE = re.compile(
    r"""\b(width|height)\s*=\s*["']\s*([\d.]+)(?:px)?\s*["']""",
    re.IGNORECASE,
)
_SVG_DANGEROUS_RE = re.compile(
    r"<\s*script\b|javascript\s*:|on[a-z]+\s*=",
    re.IGNORECASE,
)


# --- Dataclasses ------------------------------------------------------------


@dataclass(slots=True)
class CalloutBlock:
    kind: str  # note | tip | important | warning | caution | error | success
    title: str
    body: str


@dataclass(slots=True)
class DetailsBlock:
    summary: str
    body: str
    open_default: bool = False


@dataclass(slots=True)
class ImageItem:
    src: str
    alt: str = ""
    caption: str = ""


@dataclass(slots=True)
class ImageGalleryBlock:
    items: list[ImageItem]
    title: str = ""


@dataclass(slots=True)
class SvgBlock:
    svg: str
    title: str = ""
    width: int = 0
    height: int = 0


@dataclass(slots=True)
class ChartItem:
    label: str
    value: float
    color: str = ""
    subtitle: str = ""


@dataclass(slots=True)
class ChartBlock:
    chart_type: str  # bar | hbar | line | progress
    title: str = ""
    subtitle: str = ""
    unit: str = ""
    items: list[ChartItem] = field(default_factory=list)
    max_value: float | None = None


@dataclass(slots=True)
class MermaidNode:
    id: str
    label: str
    shape: str = "rect"  # rect | rounded | stadium | diamond | cylinder | circle


@dataclass(slots=True)
class MermaidEdge:
    src: str
    dst: str
    label: str = ""
    style: str = "solid"  # solid | dotted | thick | line


@dataclass(slots=True)
class MermaidMessage:
    src: str
    dst: str
    label: str = ""
    style: str = "solid"  # solid | dotted | note


@dataclass(slots=True)
class MermaidDiagram:
    kind: str  # flowchart | sequence
    direction: str = "TD"  # TD | TB | LR | RL | BT
    title: str = ""
    nodes: list[MermaidNode] = field(default_factory=list)
    edges: list[MermaidEdge] = field(default_factory=list)
    participants: list[tuple[str, str]] = field(default_factory=list)
    messages: list[MermaidMessage] = field(default_factory=list)
    raw: str = ""


@dataclass(slots=True)
class BrowserPromptBlock:
    url: str
    title: str = ""
    description: str = ""
    scope_kind: str = "web"  # local | localhost | web | invalid
    display_url: str = ""
    preview_image: str = ""
    inline_preview: bool = False
    open_label: str = "Open in Helios Browser"
    external_label: str = "Open in External Browser"


@dataclass(slots=True)
class FileItem:
    path: str
    label: str = ""
    description: str = ""


@dataclass(slots=True)
class FilesBlock:
    title: str = ""
    description: str = ""
    items: list[FileItem] = field(default_factory=list)


@dataclass(slots=True)
class FileInfo:
    raw: str
    label: str
    resolved_path: str
    display_path: str
    exists: bool
    is_dir: bool
    size_bytes: int
    meta_label: str
    icon_name: str
    previewable: bool
    external_openable: bool
    description: str = ""


@dataclass(slots=True)
class MetricItem:
    label: str
    value: str
    delta: str = ""
    tone: str = "neutral"  # neutral | accent | success | warning | error
    detail: str = ""


@dataclass(slots=True)
class MetricsBlock:
    title: str = ""
    items: list[MetricItem] = field(default_factory=list)


@dataclass(slots=True)
class StepItem:
    title: str
    detail: str = ""
    status: str = "pending"  # done | active | pending | warning | error
    meta: str = ""


@dataclass(slots=True)
class StepsBlock:
    title: str = ""
    items: list[StepItem] = field(default_factory=list)


@dataclass(slots=True)
class TabItem:
    label: str
    body: str
    icon: str = ""


@dataclass(slots=True)
class TabsBlock:
    title: str = ""
    tabs: list[TabItem] = field(default_factory=list)


@dataclass(slots=True)
class ActionItem:
    label: str
    kind: str  # browser | external | files | copy | composer
    target: str
    style: str = "secondary"  # primary | secondary | destructive
    icon: str = ""


@dataclass(slots=True)
class ActionsBlock:
    title: str = ""
    description: str = ""
    body: str = ""
    actions: list[ActionItem] = field(default_factory=list)


@dataclass(slots=True)
class HtmlPreviewBlock:
    html: str
    title: str = "Interactive preview"
    description: str = ""
    height: int = 340
    auto_expand: bool = False


@dataclass(slots=True)
class PlaytestBlock:
    slot: str
    revision: str = ""
    target: str = ""
    compare: str = ""
    title: str = ""
    summary: str = ""
    image: str = ""
    video: str = ""
    controls_hint: str = ""


@dataclass(slots=True)
class RichCardBlock:
    title: str = ""
    subtitle: str = ""
    badge: str = ""
    tone: str = "neutral"  # neutral | accent | success | warning | error
    icon: str = ""
    image: str = ""
    body: str = ""
    fields: list[tuple[str, str]] = field(default_factory=list)
    actions: list[ActionItem] = field(default_factory=list)


RichBlockData = (
    CalloutBlock
    | DetailsBlock
    | ImageGalleryBlock
    | SvgBlock
    | ChartBlock
    | MermaidDiagram
    | BrowserPromptBlock
    | FilesBlock
    | MetricsBlock
    | StepsBlock
    | TabsBlock
    | ActionsBlock
    | HtmlPreviewBlock
    | PlaytestBlock
    | RichCardBlock
)


# --- Local Path & Media Resolution ------------------------------------------


def format_byte_size(num_bytes: int) -> str:
    """Human-readable compact file size."""
    if num_bytes < 0:
        return ""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


def file_icon_name(path: Path, *, is_dir: bool = False) -> str:
    """Choose a GNOME symbolic icon name matching a file or directory."""
    if is_dir:
        return "folder-symbolic"
    suffix = path.suffix[1:].lower()
    if suffix in IMAGE_SUFFIXES:
        return "image-x-generic-symbolic"
    if suffix in {"html", "htm", "xhtml"}:
        return "text-html-symbolic"
    if suffix == "pdf":
        return "x-office-document-symbolic"
    if suffix in {"mp4", "mkv", "webm", "mov", "avi", "ogv"}:
        return "video-x-generic-symbolic"
    if suffix in {"mp3", "wav", "flac", "ogg", "m4a", "opus"}:
        return "audio-x-generic-symbolic"
    if suffix in {"zip", "tar", "gz", "xz", "bz2", "zst", "7z", "deb", "rpm"}:
        return "package-x-generic-symbolic"
    if suffix in {
        "py", "js", "ts", "tsx", "jsx", "rs", "go", "c", "h", "cpp", "hpp",
        "java", "kt", "swift", "rb", "sh", "bash", "zsh", "css", "scss",
        "json", "yaml", "yml", "toml", "xml", "sql", "vala", "dart",
    }:
        return "text-x-script-symbolic"
    if suffix in {"md", "txt", "rst", "log", "csv"}:
        return "text-x-generic-symbolic"
    return "text-x-generic-symbolic"


def _file_kind_label(path: Path) -> str:
    suffix = path.suffix[1:].upper()
    if not suffix:
        return "File"
    if suffix in {"PNG", "JPG", "JPEG", "WEBP", "GIF", "BMP", "AVIF", "SVG"}:
        return f"{suffix} image"
    return suffix


def resolve_local_path(target: str, cwd: str = "") -> Path | None:
    """Resolve a path or ``file://``/``helios-file://`` URI to an existing Path."""
    res = browser_target.resolve_local_file_or_dir(target, cwd)
    if res is None:
        return None
    return Path(res[0])


def resolve_local_image(target: str, cwd: str = "") -> Path | None:
    """Return an existing local image Path if safe and within size limits."""
    path = resolve_local_path(target, cwd)
    if path is None or not path.is_file():
        return None
    if path.suffix[1:].lower() not in IMAGE_SUFFIXES:
        return None
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= 0 or size > MAX_IMAGE_FILE_BYTES:
        return None
    return path


def inspect_file_item(item: FileItem, cwd: str = "") -> FileInfo:
    """Collect live disk metadata and available actions for one FileItem."""
    raw = (item.path or "").strip()
    resolved = resolve_local_path(raw, cwd)
    if resolved is not None:
        is_dir = resolved.is_dir()
        label = item.label.strip() or resolved.name or str(resolved)
        display_path = _compact_display_path(resolved, cwd)
        if is_dir:
            count = _bounded_dir_count(resolved)
            if count is None:
                meta = "Folder"
            elif count > 999:
                meta = "Folder · 999+ items"
            else:
                noun = "item" if count == 1 else "items"
                meta = f"Folder · {count} {noun}"
            return FileInfo(
                raw=raw,
                label=label,
                resolved_path=str(resolved),
                display_path=display_path,
                exists=True,
                is_dir=True,
                size_bytes=0,
                meta_label=meta,
                icon_name=file_icon_name(resolved, is_dir=True),
                previewable=False,
                external_openable=False,
                description=item.description.strip(),
            )
        try:
            size = resolved.stat().st_size
        except OSError:
            size = 0
        kind = _file_kind_label(resolved)
        meta = f"{format_byte_size(size)} · {kind}" if size > 0 else kind
        ext_uri = browser_target.external_uri(resolved.as_uri())
        return FileInfo(
            raw=raw,
            label=label,
            resolved_path=str(resolved),
            display_path=display_path,
            exists=True,
            is_dir=False,
            size_bytes=size,
            meta_label=meta,
            icon_name=file_icon_name(resolved, is_dir=False),
            previewable=True,
            external_openable=ext_uri is not None,
            description=item.description.strip(),
        )

    fallback_name = Path(unquote(urlsplit(raw).path) if raw.lower().startswith("file://") else raw).name
    return FileInfo(
        raw=raw,
        label=item.label.strip() or fallback_name or raw or "Unknown path",
        resolved_path="",
        display_path=raw,
        exists=False,
        is_dir=False,
        size_bytes=0,
        meta_label="Not found on disk",
        icon_name="dialog-question-symbolic",
        previewable=False,
        external_openable=False,
        description=item.description.strip(),
    )


def _compact_display_path(path: Path, cwd: str) -> str:
    if cwd:
        try:
            rel = path.relative_to(Path(os.path.realpath(cwd)))
            return "." if str(rel) == "." else str(rel)
        except ValueError:
            pass
    try:
        home = Path(os.path.realpath(os.path.expanduser("~")))
        rel = path.relative_to(home)
        return f"~/{rel}" if str(rel) != "." else "~"
    except ValueError:
        return str(path)


def _bounded_dir_count(path: Path, limit: int = 1000) -> int | None:
    try:
        count = 0
        with os.scandir(path) as entries:
            for _ in entries:
                count += 1
                if count >= limit:
                    return count
        return count
    except OSError:
        return None


# --- Markdown Construct Parsers ---------------------------------------------


def parse_callout(quote_lines: list[str]) -> CalloutBlock | None:
    """Parse GitHub-style ``> [!NOTE]`` / ``> [!WARNING]`` callout blocks."""
    if not quote_lines:
        return None
    first = quote_lines[0].strip()
    match = _CALLOUT_HEADER_RE.match(first)
    if not match:
        return None
    raw_kind = match.group(1).lower()
    kind = "note" if raw_kind == "info" else raw_kind
    default_title, _icon = CALLOUT_KINDS.get(kind, ("Note", "dialog-information-symbolic"))
    custom_title = (match.group(2) or "").strip()
    body = "\n".join(quote_lines[1:]).strip()
    return CalloutBlock(kind=kind, title=custom_title or default_title, body=body)


def parse_task_item(text: str) -> tuple[bool | None, str]:
    """Return ``(checked, remainder)`` for ``[x] text`` / ``[ ] text`` else ``(None, text)``."""
    match = _TASK_ITEM_RE.match(text)
    if not match:
        return None, text
    return match.group(1).lower() == "x", match.group(2)


def extract_standalone_images(text: str) -> list[ImageItem] | None:
    """Return image items when *text* consists exclusively of ``![alt](dest)`` tokens."""
    stripped = text.strip()
    if not stripped or "![" not in stripped:
        return None
    items: list[ImageItem] = []
    cursor = 0
    for match in _STANDALONE_IMAGE_RE.finditer(stripped):
        between = stripped[cursor:match.start()]
        if between.strip():
            return None
        dest = match.group("dest").strip()
        caption = ""
        title_match = _LINK_TITLE_RE.search(dest)
        if title_match:
            caption = (title_match.group("dq") or title_match.group("sq") or "").strip()
            dest = dest[:title_match.start()].strip()
        if dest.startswith("<") and dest.endswith(">"):
            dest = dest[1:-1].strip()
        if not dest or not browser_target.is_preview_link(dest):
            return None
        alt = match.group("alt").strip()
        items.append(ImageItem(src=dest, alt=alt, caption=caption or alt))
        cursor = match.end()
    if not items or stripped[cursor:].strip():
        return None
    return items[:MAX_RICH_ITEMS]


def parse_fence_info(info: str) -> tuple[str, str]:
    """Split a fence info string like ``svg System Flow`` into ``(lang, title)``."""
    cleaned = (info or "").strip()
    if not cleaned:
        return "", ""
    parts = cleaned.split(None, 1)
    lang = parts[0].strip().lower()
    title = parts[1].strip() if len(parts) > 1 else ""
    if len(title) >= 2 and title[0] == title[-1] and title[0] in {'"', "'"}:
        title = title[1:-1].strip()
    return lang, title


def parse_svg_block(text: str, title: str = "") -> SvgBlock | None:
    """Validate and extract metadata from an inline `````svg````` block."""
    raw = (text or "").strip()
    if not raw or len(raw.encode("utf-8", errors="ignore")) > MAX_SVG_BYTES:
        return None
    tag_match = _SVG_TAG_RE.search(raw)
    if not tag_match:
        return None
    if _SVG_DANGEROUS_RE.search(raw):
        return None
    tag = tag_match.group(0)
    # Ensure xmlns so GdkPixbuf/librsvg parses fragments cleanly.
    svg = raw
    if "xmlns=" not in tag.lower():
        svg = raw[:tag_match.start()] + tag[:-1] + ' xmlns="http://www.w3.org/2000/svg">' + raw[tag_match.end():]
    width = 0
    height = 0
    vb = _SVG_VIEWBOX_RE.search(tag)
    if vb:
        try:
            width = max(1, round(float(vb.group(3))))
            height = max(1, round(float(vb.group(4))))
        except ValueError:
            pass
    for attr_match in _SVG_ATTR_NUM_RE.finditer(tag):
        try:
            val = max(1, round(float(attr_match.group(2))))
        except ValueError:
            continue
        if attr_match.group(1).lower() == "width" and not width:
            width = val
        elif attr_match.group(1).lower() == "height" and not height:
            height = val
    extracted_title = title.strip()
    if not extracted_title:
        tm = _SVG_TITLE_RE.search(raw)
        if tm:
            extracted_title = " ".join(tm.group(1).split())[:80]
    return SvgBlock(svg=svg, title=extracted_title or "Illustration", width=width, height=height)


# --- Mermaid Flowchart & Sequence Parser ------------------------------------


_MERMAID_HEADER_FLOW_RE = re.compile(
    r"^(?:flowchart|graph)\s+(TD|TB|LR|RL|BT)\b", re.IGNORECASE
)
_MERMAID_EDGE_RE = re.compile(
    r"""
    \s*
    (?:
        --(?P<l_solid>[^-\n>|]+?)-->
        |-\.(?P<l_dot>[^.\n>|]+?)\.->
        |==(?P<l_thick>[^=\n>|]+?)==>
        |(?P<op>-->|==>|-\.->|---)(?:\s*\|(?P<pipe>[^|\n]+)\|)?
    )
    \s*
    """,
    re.VERBOSE,
)
_MERMAID_NODE_SHAPES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\(\[(.*?)\]\)$"), "stadium"),
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\[\((.*?)\)\]$"), "cylinder"),
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\(\((.*?)\)\)$"), "circle"),
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\[\[(.*?)\]\]$"), "rect"),
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\[(.*?)\]$"), "rect"),
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\((.*?)\)$"), "rounded"),
    (re.compile(r"^([A-Za-z0-9_.-]+)\s*\{(.*?)\}$"), "diamond"),
    (re.compile(r"^([A-Za-z0-9_.-]+)$"), "rect"),
)
_MERMAID_SEQ_PARTICIPANT_RE = re.compile(
    r"^(?:participant|actor)\s+([A-Za-z0-9_.-]+)(?:\s+as\s+(.+))?$",
    re.IGNORECASE,
)
_MERMAID_SEQ_MSG_RE = re.compile(
    r"^([A-Za-z0-9_.-]+?)\s*(-->>|->>|-->|->|--x|-x)\s*([A-Za-z0-9_.-]+)\s*:\s*(.*)$"
)
_MERMAID_SEQ_NOTE_RE = re.compile(
    r"^Note\s+(?:over|left of|right of)\s+([A-Za-z0-9_.,\s-]+)\s*:\s*(.*)$",
    re.IGNORECASE,
)


def _strip_quotes(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in {'"', "'"}:
        return s[1:-1].strip()
    return s


def _parse_mermaid_node(token: str) -> MermaidNode | None:
    cleaned = token.strip().rstrip(";").strip()
    if not cleaned:
        return None
    for pat, shape in _MERMAID_NODE_SHAPES:
        m = pat.match(cleaned)
        if m:
            nid = m.group(1).strip()
            label = _strip_quotes(m.group(2)) if m.lastindex and m.lastindex >= 2 else nid
            label = label.replace("<br/>", "\n").replace("<br>", "\n").replace("\\n", "\n")
            return MermaidNode(id=nid, label=label or nid, shape=shape)
    return None


def parse_mermaid(source: str, title: str = "") -> MermaidDiagram | None:
    """Parse a Mermaid flowchart/graph or sequenceDiagram into a renderable model."""
    lines = [
        ln.strip()
        for ln in (source or "").splitlines()
        if ln.strip() and not ln.strip().startswith("%%")
    ]
    if not lines:
        return None
    header = lines[0]
    diagram_title = title.strip()

    # Optional YAML frontmatter-less `title:` or `accTitle:` line
    body_lines = lines[1:]
    if header.lower().startswith("sequencediagram"):
        participants: dict[str, str] = {}
        order: list[str] = []
        messages: list[MermaidMessage] = []

        def ensure_part(pid: str, label: str = "") -> None:
            if pid not in participants:
                participants[pid] = label or pid
                order.append(pid)
            elif label and participants[pid] == pid:
                participants[pid] = label

        for ln in body_lines:
            low = ln.lower()
            if low.startswith(("autonumber", "activate ", "deactivate ", "end", "loop ", "alt ", "else", "opt ", "rect ", "par ", "and ")):
                continue
            pm = _MERMAID_SEQ_PARTICIPANT_RE.match(ln)
            if pm:
                ensure_part(pm.group(1), _strip_quotes(pm.group(2) or ""))
                continue
            nm = _MERMAID_SEQ_NOTE_RE.match(ln)
            if nm:
                targets = [t.strip() for t in nm.group(1).split(",") if t.strip()]
                if targets:
                    for t in targets:
                        ensure_part(t)
                    messages.append(
                        MermaidMessage(
                            src=targets[0],
                            dst=targets[-1],
                            label=nm.group(2).strip(),
                            style="note",
                        )
                    )
                continue
            mm = _MERMAID_SEQ_MSG_RE.match(ln)
            if mm:
                src, arrow, dst, msg = mm.group(1), mm.group(2), mm.group(3), mm.group(4).strip()
                ensure_part(src)
                ensure_part(dst)
                style = "dotted" if arrow.startswith("--") else "solid"
                messages.append(MermaidMessage(src=src, dst=dst, label=msg, style=style))
        if not order or not messages:
            return None
        return MermaidDiagram(
            kind="sequence",
            direction="LR",
            title=diagram_title or "Sequence diagram",
            participants=[(pid, participants[pid]) for pid in order[:12]],
            messages=messages[:40],
            raw=source,
        )

    fm = _MERMAID_HEADER_FLOW_RE.match(header)
    if not fm:
        return None
    direction = fm.group(1).upper()
    if direction == "TB":
        direction = "TD"

    nodes_map: dict[str, MermaidNode] = {}
    node_order: list[str] = []
    edges: list[MermaidEdge] = []

    def upsert_node(node: MermaidNode) -> None:
        if node.id not in nodes_map:
            nodes_map[node.id] = node
            node_order.append(node.id)
        else:
            existing = nodes_map[node.id]
            # Upgrade bare id placeholder with explicit label/shape.
            if existing.label == existing.id and node.label != node.id:
                existing.label = node.label
            if existing.shape == "rect" and node.shape != "rect":
                existing.shape = node.shape

    for raw_line in body_lines:
        # Split semicolon-separated statements cleanly unless inside quotes.
        for stmt in raw_line.split(";"):
            ln = stmt.strip()
            if not ln:
                continue
            low = ln.lower()
            if low.startswith(("subgraph ", "end", "classdef ", "class ", "style ", "linkstyle ", "click ")):
                continue
            matches = list(_MERMAID_EDGE_RE.finditer(ln))
            if not matches:
                single = _parse_mermaid_node(ln)
                if single is not None:
                    upsert_node(single)
                continue
            # Split chained edges: A --> B --> C
            segments: list[str] = []
            edge_specs: list[tuple[str, str]] = []
            cursor = 0
            for m in matches:
                segments.append(ln[cursor:m.start()].strip())
                if m.group("l_solid") is not None:
                    edge_specs.append((m.group("l_solid").strip(), "solid"))
                elif m.group("l_dot") is not None:
                    edge_specs.append((m.group("l_dot").strip(), "dotted"))
                elif m.group("l_thick") is not None:
                    edge_specs.append((m.group("l_thick").strip(), "thick"))
                else:
                    op = m.group("op") or "-->"
                    label = (m.group("pipe") or "").strip()
                    style = {
                        "-->": "solid",
                        "-.->": "dotted",
                        "==>": "thick",
                        "---": "line",
                    }.get(op, "solid")
                    edge_specs.append((label, style))
                cursor = m.end()
            segments.append(ln[cursor:].strip())

            parsed_groups: list[list[MermaidNode]] = []
            for seg in segments:
                group: list[MermaidNode] = []
                for piece in seg.split("&"):
                    node = _parse_mermaid_node(piece)
                    if node is not None:
                        upsert_node(node)
                        group.append(node)
                parsed_groups.append(group)
            for idx, (label, style) in enumerate(edge_specs):
                if idx + 1 >= len(parsed_groups):
                    break
                for src_n in parsed_groups[idx]:
                    for dst_n in parsed_groups[idx + 1]:
                        edges.append(
                            MermaidEdge(
                                src=src_n.id,
                                dst=dst_n.id,
                                label=_strip_quotes(label),
                                style=style,
                            )
                        )

    if not node_order:
        return None
    return MermaidDiagram(
        kind="flowchart",
        direction=direction,
        title=diagram_title or "Flow diagram",
        nodes=[nodes_map[nid] for nid in node_order[:36]],
        edges=edges[:72],
        raw=source,
    )


# --- Structured Payload Parsing (JSON or Forgiving KV/Lines) ----------------


_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def parse_structured_payload(text: str) -> Any:
    """Parse JSON (tolerating trailing commas) or simple ``key: value`` / bullet lines."""
    raw = (text or "").strip()
    if not raw:
        return {}
    if raw[0] in "{[":
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            cleaned = _TRAILING_COMMA_RE.sub(r"\1", raw)
            try:
                return json.loads(cleaned)
            except json.JSONDecodeError:
                return None

    # Lightweight key: value / list parser so models don't have to quote JSON.
    data: dict[str, Any] = {}
    items: list[str] = []
    current_list_key: str | None = None
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(("- ", "* ")):
            item_val = stripped[2:].strip()
            if current_list_key is not None:
                data.setdefault(current_list_key, []).append(item_val)
            else:
                items.append(item_val)
            continue
        if ":" in stripped and not stripped.startswith(("http://", "https://", "file://", "/", "~")):
            key, _, val = stripped.partition(":")
            key_clean = key.strip().lower().replace("-", "_").replace(" ", "_")
            if re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key_clean):
                val_clean = val.strip()
                if not val_clean:
                    data[key_clean] = []
                    current_list_key = key_clean
                else:
                    current_list_key = None
                    data[key_clean] = _coerce_scalar(val_clean)
                continue
        items.append(stripped)

    if items:
        if data:
            data.setdefault("items", items)
        else:
            return items
    return data


def _coerce_scalar(val: str) -> Any:
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        return val[1:-1]
    return val


# --- Rich Block Dispatcher --------------------------------------------------


def classify_rich_fence(lang: str, title: str, text: str, cwd: str = "") -> RichBlockData | None:
    """Turn a recognized rich fenced block into a typed block, or ``None`` for CodeBlock."""
    norm = (lang or "").strip().lower()
    if norm == "svg":
        return parse_svg_block(text, title=title)
    if norm == "mermaid":
        return parse_mermaid(text, title=title)
    if norm == "html" and title.lower() in {"preview", "render", "live", "card"}:
        return _build_html_block(text, title="Interactive preview")

    kind = _FENCE_ALIASES.get(norm)
    if kind is None:
        return None
    if kind == "html":
        return _build_html_block(text, title=title or "Interactive preview")

    payload = parse_structured_payload(text)
    if payload is None:
        return None

    if kind == "helios":
        if not isinstance(payload, dict):
            return None
        declared = str(payload.get("type") or payload.get("kind") or "card").strip().lower()
        declared = _FENCE_ALIASES.get(declared, declared)
        if declared == "svg" and isinstance(payload.get("svg"), str):
            return parse_svg_block(payload["svg"], title=str(payload.get("title") or title))
        if declared == "mermaid" and isinstance(payload.get("code") or payload.get("source"), str):
            return parse_mermaid(
                str(payload.get("code") or payload.get("source")),
                title=str(payload.get("title") or title),
            )
        if declared == "html" and isinstance(payload.get("html"), str):
            return _build_html_block(
                payload["html"],
                title=str(payload.get("title") or title or "Interactive preview"),
                description=str(payload.get("description") or ""),
                height=payload.get("height", 340),
                auto_expand=bool(payload.get("open") or payload.get("expanded")),
            )
        kind = declared

    builders = {
        "browser": _build_browser_block,
        "files": _build_files_block,
        "gallery": _build_gallery_block,
        "image": _build_gallery_block,
        "chart": _build_chart_block,
        "metrics": _build_metrics_block,
        "steps": _build_steps_block,
        "tabs": _build_tabs_block,
        "actions": _build_actions_block,
        "callout": _build_callout_block,
        "playtest": _build_playtest_block,
        "card": _build_card_block,
    }
    builder = builders.get(kind, _build_card_block)
    return builder(payload, title=title, cwd=cwd)


def _as_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (int, float, bool)):
        return str(val)
    return default


def _build_browser_block(payload: Any, *, title: str = "", cwd: str = "") -> BrowserPromptBlock | None:
    if isinstance(payload, list) and payload:
        payload = {"url": str(payload[0])}
    if not isinstance(payload, dict):
        return None
    raw_url = _as_str(payload.get("url") or payload.get("href") or payload.get("target") or payload.get("path"))
    if not raw_url or not browser_target.is_preview_link(raw_url):
        return None
    scope_kind, display_url = _classify_browser_target(raw_url, cwd)
    block_title = _as_str(payload.get("title")) or title or _default_browser_title(raw_url, display_url)
    description = _as_str(payload.get("description") or payload.get("subtitle") or payload.get("summary") or payload.get("body"))
    preview_image = _as_str(payload.get("image") or payload.get("preview_image") or payload.get("thumbnail"))
    inline_preview = bool(payload.get("preview") or payload.get("inline") or payload.get("inline_preview"))
    open_label = _as_str(payload.get("open_label"), "Open in Helios Browser")
    external_label = _as_str(payload.get("external_label"), "Open in External Browser")
    return BrowserPromptBlock(
        url=raw_url,
        title=block_title,
        description=description,
        scope_kind=scope_kind,
        display_url=display_url,
        preview_image=preview_image,
        inline_preview=inline_preview,
        open_label=open_label,
        external_label=external_label,
    )


def _classify_browser_target(raw_url: str, cwd: str) -> tuple[str, str]:
    try:
        resolved = browser_target.resolve(raw_url, cwd)
    except browser_target.TargetError:
        low = raw_url.lower()
        if low.startswith(("http://", "https://")):
            return "web", raw_url
        if low.startswith("file://") or raw_url.startswith(("/", "~", "./", "../")):
            return "local", raw_url
        return "invalid", raw_url
    parts = urlsplit(resolved)
    if parts.scheme == "file":
        local_path = Path(unquote(parts.path))
        return "local", _compact_display_path(local_path, cwd)
    if parts.scheme in {"http", "https"}:
        host = (parts.hostname or "").lower()
        if browser_target.consent_scope(resolved, cwd) == "":
            return "localhost", resolved
        return "web", f"{host}{parts.path}" if parts.path and parts.path != "/" else (host or resolved)
    return "web", resolved


def _default_browser_title(raw_url: str, display_url: str) -> str:
    parts = urlsplit(raw_url)
    if parts.scheme in {"http", "https"} and parts.hostname:
        return parts.hostname
    name = Path(unquote(parts.path) if parts.scheme == "file" else raw_url).name
    return name or display_url or "Open in Browser"


def _parse_file_entry_obj(entry: Any) -> FileItem | None:
    if isinstance(entry, str):
        # Support `path | label | description` shorthand.
        parts = [p.strip() for p in entry.split("|")]
        if not parts[0]:
            return None
        return FileItem(
            path=parts[0],
            label=parts[1] if len(parts) > 1 else "",
            description=parts[2] if len(parts) > 2 else "",
        )
    if isinstance(entry, dict):
        path = _as_str(entry.get("path") or entry.get("file") or entry.get("folder") or entry.get("dir") or entry.get("url"))
        if not path:
            return None
        return FileItem(
            path=path,
            label=_as_str(entry.get("label") or entry.get("name") or entry.get("title")),
            description=_as_str(entry.get("description") or entry.get("note") or entry.get("subtitle")),
        )
    return None


def _build_files_block(payload: Any, *, title: str = "", cwd: str = "") -> FilesBlock | None:
    del cwd
    items: list[FileItem] = []
    block_title = title
    description = ""
    if isinstance(payload, list):
        for entry in payload[:MAX_RICH_ITEMS]:
            parsed = _parse_file_entry_obj(entry)
            if parsed is not None:
                items.append(parsed)
    elif isinstance(payload, dict):
        block_title = _as_str(payload.get("title")) or block_title
        description = _as_str(payload.get("description") or payload.get("subtitle"))
        raw_items = payload.get("files") or payload.get("items") or payload.get("paths")
        if isinstance(raw_items, list):
            for entry in raw_items[:MAX_RICH_ITEMS]:
                parsed = _parse_file_entry_obj(entry)
                if parsed is not None:
                    items.append(parsed)
        single = _parse_file_entry_obj(payload)
        if single is not None and not items:
            items.append(single)
    if not items:
        return None
    return FilesBlock(title=block_title, description=description, items=items)


def _build_gallery_block(payload: Any, *, title: str = "", cwd: str = "") -> ImageGalleryBlock | None:
    del cwd
    items: list[ImageItem] = []
    block_title = title

    def add_entry(entry: Any) -> None:
        if isinstance(entry, str):
            parts = [p.strip() for p in entry.split("|")]
            src = parts[0]
            if src and browser_target.is_preview_link(src):
                cap = parts[1] if len(parts) > 1 else ""
                items.append(ImageItem(src=src, alt=cap, caption=cap))
        elif isinstance(entry, dict):
            src = _as_str(entry.get("src") or entry.get("path") or entry.get("url") or entry.get("file"))
            if src and browser_target.is_preview_link(src):
                alt = _as_str(entry.get("alt") or entry.get("title"))
                cap = _as_str(entry.get("caption") or entry.get("description")) or alt
                items.append(ImageItem(src=src, alt=alt or cap, caption=cap))

    if isinstance(payload, list):
        for entry in payload[:MAX_RICH_ITEMS]:
            add_entry(entry)
    elif isinstance(payload, dict):
        block_title = _as_str(payload.get("title")) or block_title
        raw_items = payload.get("images") or payload.get("items")
        if isinstance(raw_items, list):
            for entry in raw_items[:MAX_RICH_ITEMS]:
                add_entry(entry)
        else:
            add_entry(payload)
    if not items:
        return None
    return ImageGalleryBlock(items=items, title=block_title)


def _build_chart_block(payload: Any, *, title: str = "", cwd: str = "") -> ChartBlock | None:
    del cwd
    if not isinstance(payload, dict):
        return None
    raw_kind = _as_str(payload.get("chart") or payload.get("chart_type") or payload.get("kind") or payload.get("style"), "hbar").lower()
    if raw_kind in {"horizontal", "horizontal_bar", "horizontal-bar", "hbar"}:
        chart_type = "hbar"
    elif raw_kind in {"bar", "bars", "column", "columns"}:
        chart_type = "bar"
    elif raw_kind in {"line", "area", "trend", "sparkline"}:
        chart_type = "line"
    elif raw_kind in {"progress", "meter", "breakdown", "percent"}:
        chart_type = "progress"
    else:
        chart_type = "hbar"

    raw_data = payload.get("data") or payload.get("items") or payload.get("series") or payload.get("values")
    items: list[ChartItem] = []
    if isinstance(raw_data, dict):
        for k, v in list(raw_data.items())[:MAX_RICH_ITEMS]:
            num = _to_float(v)
            if num is not None:
                items.append(ChartItem(label=str(k), value=num))
    elif isinstance(raw_data, list):
        for entry in raw_data[:MAX_RICH_ITEMS]:
            if isinstance(entry, dict):
                label = _as_str(entry.get("label") or entry.get("name") or entry.get("x"))
                num = _to_float(entry.get("value") if "value" in entry else entry.get("y"))
                if label and num is not None:
                    items.append(
                        ChartItem(
                            label=label,
                            value=num,
                            color=_as_str(entry.get("color") or entry.get("tone")).lower(),
                            subtitle=_as_str(entry.get("subtitle") or entry.get("note")),
                        )
                    )
            elif isinstance(entry, str) and ":" in entry:
                lbl, _, val = entry.partition(":")
                num = _to_float(val.strip())
                if lbl.strip() and num is not None:
                    items.append(ChartItem(label=lbl.strip(), value=num))
    if not items:
        return None
    max_val = _to_float(payload.get("max") if "max" in payload else payload.get("max_value"))
    return ChartBlock(
        chart_type=chart_type,
        title=_as_str(payload.get("title")) or title or "Chart",
        subtitle=_as_str(payload.get("subtitle") or payload.get("description")),
        unit=_as_str(payload.get("unit") or payload.get("suffix")),
        items=items,
        max_value=max_val,
    )


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        cleaned = val.strip().rstrip("%")
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _build_metrics_block(payload: Any, *, title: str = "", cwd: str = "") -> MetricsBlock | None:
    del cwd
    items: list[MetricItem] = []
    block_title = title

    def add_metric(entry: Any) -> None:
        if isinstance(entry, dict):
            label = _as_str(entry.get("label") or entry.get("name") or entry.get("title"))
            value = _as_str(entry.get("value"))
            if label and value:
                tone = _normalize_tone(_as_str(entry.get("tone") or entry.get("status")))
                items.append(
                    MetricItem(
                        label=label,
                        value=value,
                        delta=_as_str(entry.get("delta") or entry.get("change") or entry.get("badge")),
                        tone=tone,
                        detail=_as_str(entry.get("detail") or entry.get("subtitle")),
                    )
                )
        elif isinstance(entry, str) and ":" in entry:
            lbl, _, rest = entry.partition(":")
            parts = [p.strip() for p in rest.split("|")]
            if lbl.strip() and parts[0]:
                items.append(
                    MetricItem(
                        label=lbl.strip(),
                        value=parts[0],
                        delta=parts[1] if len(parts) > 1 else "",
                    )
                )

    if isinstance(payload, list):
        for entry in payload[:MAX_RICH_ITEMS]:
            add_metric(entry)
    elif isinstance(payload, dict):
        block_title = _as_str(payload.get("title")) or block_title
        raw_items = payload.get("items") or payload.get("metrics") or payload.get("stats")
        if isinstance(raw_items, list):
            for entry in raw_items[:MAX_RICH_ITEMS]:
                add_metric(entry)
        else:
            for k, v in payload.items():
                if k in {"type", "kind", "title"}:
                    continue
                sval = _as_str(v)
                if sval:
                    items.append(MetricItem(label=k.replace("_", " ").title(), value=sval))
    if not items:
        return None
    return MetricsBlock(title=block_title, items=items)


def _build_steps_block(payload: Any, *, title: str = "", cwd: str = "") -> StepsBlock | None:
    del cwd
    items: list[StepItem] = []
    block_title = title

    def add_step(entry: Any) -> None:
        if isinstance(entry, dict):
            stitle = _as_str(entry.get("title") or entry.get("label") or entry.get("name"))
            if not stitle:
                return
            status = _as_str(entry.get("status") or entry.get("state"), "pending").lower()
            if status not in {"done", "active", "pending", "warning", "error"}:
                status = {
                    "complete": "done", "completed": "done", "ok": "done", "passed": "done",
                    "running": "active", "in_progress": "active", "in-progress": "active",
                    "warn": "warning", "blocked": "warning", "failed": "error", "fail": "error",
                }.get(status, "pending")
            items.append(
                StepItem(
                    title=stitle,
                    detail=_as_str(entry.get("detail") or entry.get("description") or entry.get("body")),
                    status=status,
                    meta=_as_str(entry.get("meta") or entry.get("time") or entry.get("duration")),
                )
            )
        elif isinstance(entry, str):
            checked, rest = parse_task_item(entry)
            status = "done" if checked is True else "pending"
            parts = [p.strip() for p in rest.split("|")]
            if parts[0]:
                items.append(
                    StepItem(
                        title=parts[0],
                        detail=parts[1] if len(parts) > 1 else "",
                        status=status,
                    )
                )

    if isinstance(payload, list):
        for entry in payload[:MAX_RICH_ITEMS]:
            add_step(entry)
    elif isinstance(payload, dict):
        block_title = _as_str(payload.get("title")) or block_title
        raw_items = payload.get("steps") or payload.get("items") or payload.get("events")
        if isinstance(raw_items, list):
            for entry in raw_items[:MAX_RICH_ITEMS]:
                add_step(entry)
    if not items:
        return None
    return StepsBlock(title=block_title, items=items)


def _build_tabs_block(payload: Any, *, title: str = "", cwd: str = "") -> TabsBlock | None:
    del cwd
    tabs: list[TabItem] = []
    block_title = title
    raw_tabs = payload if isinstance(payload, list) else (
        payload.get("tabs") or payload.get("panels") or payload.get("items")
        if isinstance(payload, dict) else None
    )
    if isinstance(payload, dict):
        block_title = _as_str(payload.get("title")) or block_title
    if isinstance(raw_tabs, list):
        for entry in raw_tabs[:12]:
            if isinstance(entry, dict):
                label = _as_str(entry.get("label") or entry.get("title") or entry.get("name"))
                body = str(entry.get("body") or entry.get("content") or entry.get("markdown") or "").strip()
                if label and body:
                    tabs.append(TabItem(label=label, body=body, icon=_as_str(entry.get("icon"))))
    if not tabs:
        return None
    return TabsBlock(title=block_title, tabs=tabs)


def _parse_actions_list(raw_actions: Any) -> list[ActionItem]:
    if not isinstance(raw_actions, list):
        return []
    actions: list[ActionItem] = []
    for entry in raw_actions[:12]:
        if not isinstance(entry, dict):
            continue
        label = _as_str(entry.get("label") or entry.get("title") or entry.get("text"))
        if not label:
            continue
        raw_kind = _as_str(entry.get("kind") or entry.get("action") or entry.get("type")).lower()
        target = _as_str(
            entry.get("target") or entry.get("url") or entry.get("path")
            or entry.get("prompt") or entry.get("text_to_copy") or entry.get("command")
        )
        if not raw_kind:
            if "url" in entry:
                raw_kind = "browser"
            elif "path" in entry or "folder" in entry or "file" in entry:
                raw_kind = "files"
                target = target or _as_str(entry.get("folder") or entry.get("file"))
            elif "prompt" in entry:
                raw_kind = "composer"
            elif "command" in entry or "text_to_copy" in entry:
                raw_kind = "copy"
        kind_map = {
            "browser": "browser",
            "open_browser": "browser",
            "preview": "browser",
            "external": "external",
            "open_external": "external",
            "files": "files",
            "file": "files",
            "reveal": "files",
            "folder": "files",
            "copy": "copy",
            "composer": "composer",
            "prompt": "composer",
            "reply": "composer",
        }
        kind = kind_map.get(raw_kind)
        if not kind or not target:
            continue
        if kind in {"browser", "external"} and not browser_target.is_preview_link(target):
            continue
        style = _as_str(entry.get("style") or entry.get("appearance"), "secondary").lower()
        if style not in {"primary", "secondary", "destructive"}:
            style = "primary" if style == "suggested" else "secondary"
        actions.append(
            ActionItem(
                label=label,
                kind=kind,
                target=target,
                style=style,
                icon=_as_str(entry.get("icon")),
            )
        )
    return actions


def _build_actions_block(payload: Any, *, title: str = "", cwd: str = "") -> ActionsBlock | None:
    del cwd
    if isinstance(payload, list):
        actions = _parse_actions_list(payload)
        return ActionsBlock(title=title, actions=actions) if actions else None
    if not isinstance(payload, dict):
        return None
    actions = _parse_actions_list(payload.get("actions") or payload.get("buttons") or payload.get("items"))
    if not actions:
        return None
    return ActionsBlock(
        title=_as_str(payload.get("title")) or title,
        description=_as_str(payload.get("description") or payload.get("subtitle")),
        body=str(payload.get("body") or payload.get("markdown") or "").strip(),
        actions=actions,
    )


def _build_callout_block(payload: Any, *, title: str = "", cwd: str = "") -> CalloutBlock | None:
    del cwd
    if not isinstance(payload, dict):
        return None
    raw_kind = _as_str(payload.get("tone") or payload.get("severity") or payload.get("level") or payload.get("variant"), "note").lower()
    kind = "note" if raw_kind == "info" else raw_kind
    if kind not in CALLOUT_KINDS:
        kind = "note"
    default_title, _ = CALLOUT_KINDS[kind]
    body = str(payload.get("body") or payload.get("text") or payload.get("message") or payload.get("description") or "").strip()
    ctitle = _as_str(payload.get("title")) or title or default_title
    if not body and not ctitle:
        return None
    return CalloutBlock(kind=kind, title=ctitle, body=body)


def _build_html_block(
    html: str,
    *,
    title: str = "Interactive preview",
    description: str = "",
    height: Any = 340,
    auto_expand: bool = False,
) -> HtmlPreviewBlock | None:
    raw = (html or "").strip()
    if not raw or len(raw.encode("utf-8", errors="ignore")) > MAX_HTML_BYTES:
        return None
    try:
        px = int(height)
    except (TypeError, ValueError):
        px = 340
    px = max(140, min(px, 640))
    return HtmlPreviewBlock(
        html=raw,
        title=title.strip() or "Interactive preview",
        description=description.strip(),
        height=px,
        auto_expand=auto_expand,
    )


def _build_playtest_block(payload: Any, *, title: str = "", cwd: str = "") -> PlaytestBlock | None:
    del cwd
    if not isinstance(payload, dict):
        return None
    slot = _as_str(payload.get("slot") or payload.get("id"))
    if not playtest.is_valid_slug(slot):
        return None
    revision = _as_str(payload.get("revision") or payload.get("rev") or payload.get("build"))
    if revision and not playtest.is_valid_slug(revision):
        revision = ""
    target = _as_str(payload.get("target") or payload.get("layout") or payload.get("map"))
    if target and not playtest.is_valid_slug(target):
        target = ""
    compare = _as_str(payload.get("compare") or payload.get("baseline"))
    if compare and not playtest.is_valid_slug(compare):
        compare = ""
    image = _as_str(payload.get("image") or payload.get("thumbnail") or payload.get("preview_image"))
    if image and not browser_target.is_preview_link(image):
        image = ""
    video = _as_str(payload.get("video") or payload.get("clip"))
    if video and not browser_target.is_preview_link(video):
        video = ""
    return PlaytestBlock(
        slot=slot,
        revision=revision,
        target=target,
        compare=compare,
        title=_as_str(payload.get("title")) or title,
        summary=_as_str(payload.get("summary") or payload.get("description") or payload.get("notes")),
        image=image,
        video=video,
        controls_hint=_as_str(payload.get("controls") or payload.get("controls_hint")),
    )


def _build_card_block(payload: Any, *, title: str = "", cwd: str = "") -> RichCardBlock | None:
    del cwd
    if not isinstance(payload, dict):
        return None
    card_title = _as_str(payload.get("title")) or title
    subtitle = _as_str(payload.get("subtitle") or payload.get("description"))
    badge = _as_str(payload.get("badge") or payload.get("status"))
    tone = _normalize_tone(_as_str(payload.get("tone") or payload.get("severity")))
    icon = _as_str(payload.get("icon"))
    image = _as_str(payload.get("image") or payload.get("thumbnail"))
    if image and not browser_target.is_preview_link(image):
        image = ""
    body = str(payload.get("body") or payload.get("markdown") or payload.get("text") or "").strip()
    fields: list[tuple[str, str]] = []
    raw_fields = payload.get("fields") or payload.get("kv") or payload.get("metadata")
    if isinstance(raw_fields, dict):
        for k, v in list(raw_fields.items())[:20]:
            sval = _as_str(v)
            if sval:
                fields.append((str(k), sval))
    elif isinstance(raw_fields, list):
        for entry in raw_fields[:20]:
            if isinstance(entry, dict):
                k = _as_str(entry.get("label") or entry.get("key") or entry.get("name"))
                v = _as_str(entry.get("value"))
                if k and v:
                    fields.append((k, v))
    actions = _parse_actions_list(payload.get("actions") or payload.get("buttons"))
    if not any((card_title, subtitle, body, fields, actions, image)):
        return None
    return RichCardBlock(
        title=card_title,
        subtitle=subtitle,
        badge=badge,
        tone=tone,
        icon=icon,
        image=image,
        body=body,
        fields=fields,
        actions=actions,
    )


def _normalize_tone(raw: str) -> str:
    low = (raw or "").strip().lower()
    if low in {"accent", "info", "primary", "blue"}:
        return "accent"
    if low in {"success", "ok", "good", "pass", "passed", "green", "positive"}:
        return "success"
    if low in {"warning", "warn", "caution", "amber", "yellow"}:
        return "warning"
    if low in {"error", "danger", "fail", "failed", "red", "negative"}:
        return "error"
    return "neutral"


# --- Sandboxed Inline HTML Document Wrapper ---------------------------------


_SANDBOX_CSP = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "connect-src 'none'; "
    "frame-src 'none';"
)


def build_sandboxed_html_document(html: str, *, dark: bool = True) -> str:
    """Wrap an inline HTML snippet with theme-matched defaults and a strict offline CSP."""
    bg = "#1e1e22" if dark else "#ffffff"
    fg = "#eeeeec" if dark else "#242428"
    scheme = "dark" if dark else "light"
    csp_meta = f'<meta http-equiv="Content-Security-Policy" content="{_SANDBOX_CSP}">'
    base_style = (
        f"<style>:root{{color-scheme:{scheme};}}"
        f"html,body{{margin:0;padding:12px;background:{bg};color:{fg};"
        f"font-family:system-ui,-apple-system,Cantarell,'Ubuntu Sans',sans-serif;"
        f"line-height:1.45;box-sizing:border-box;}}</style>"
    )
    stripped = (html or "").strip()
    lower = stripped.lower()
    if "<html" in lower or "<!doctype" in lower:
        head_match = re.search(r"<head\b[^>]*>", stripped, re.IGNORECASE)
        if head_match:
            idx = head_match.end()
            return stripped[:idx] + csp_meta + stripped[idx:]
        return f"<!DOCTYPE html><html><head>{csp_meta}</head><body>{stripped}</body></html>"
    return (
        f"<!DOCTYPE html><html><head><meta charset=\"utf-8\">{csp_meta}{base_style}"
        f"</head><body>{stripped}</body></html>"
    )
