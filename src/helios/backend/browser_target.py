"""GTK-free rules for what the browser pane may load and what needs consent.

Agents and the URL bar both hand the pane loose text — ``report.html``,
``localhost:5173``, ``https://…`` — so one resolver turns that into a URL and
refuses anything that is not a web page or a local file.

Files inside a chat's folder are not loaded as
``file://``: a ``file://`` page can embed any other file in a frame, and a
symlink can point anywhere. They are rewritten to ``helios-file://<root>/…``,
whose handler (in the pane) opens each request and checks the opened file is
still inside that root. :func:`consent_scope` then matches the Claude desktop
browser: those files and loopback servers are the agent's own work; any other
site, file or page asks the person first.
"""

from __future__ import annotations

import ipaddress
import os
import re
import secrets
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from urllib.request import url2pathname

from helios.desktop import WINDOWS, on_network

SCHEME = "helios-file"
# "C:" starts a Windows path, so a scheme has two letters or more there.
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]%s:" % ("+" if WINDOWS else "*"), re.IGNORECASE)
_LOOPBACK_HOST = re.compile(
    r"^(localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1\])(:\d+)?(?:[/?#]|$)", re.IGNORECASE
)
_FILE_SUFFIXES = frozenset(
    "html htm xhtml pdf svg png jpg jpeg gif webp txt json xml csv js css".split()
)
# Python and WebKit disagree about backslashes and control characters in URLs
# (``http://evil.com\\@localhost`` is localhost to urlsplit, evil.com to WebKit).
_AMBIGUOUS = re.compile(r"[\\\x00-\x1f\x7f]")
# These have document handlers on the desktop. Other local files can be
# shown as text in the pane, but should not be handed to the OS as launchers.
_EXTERNAL_FILES = _FILE_SUFFIXES | {"avif", "bmp", "ico", "md", "tif", "tiff"}

#: root key -> real path. Keys are random per run so a page cannot guess one.
_roots: dict[str, str] = {}


class TargetError(ValueError):
    """The text names nothing the pane will load."""


def _plain(text: str) -> str:
    """A Windows path with the slashes that addresses use. Windows takes both."""
    if WINDOWS and (text[:5].lower() == "file:" or not _SCHEME.match(text)):
        # Agents write file://C:/x as often as file:///C:/x.
        return re.sub(r"^file://(?=[a-z]:)", "file:///", text.replace("\\", "/"), flags=re.IGNORECASE)
    return text


def local_path(url_path: str) -> str:
    """The file that the path of a ``file://`` address names."""
    return url2pathname(url_path).replace("\\", "/") if WINDOWS else unquote(url_path)


def is_preview_link(text: str) -> bool:
    """Whether a chat link names a possible page or file, without touching disk."""
    text = _plain(text or "")
    return bool(text and not text.startswith(("#", "//")) and not _AMBIGUOUS.search(text)
                and (text.lower().startswith(("http://", "https://", "file://", f"{SCHEME}://"))
                     or _LOOPBACK_HOST.match(text) or not _SCHEME.match(text)))


def external_uri(url: str) -> str | None:
    """A document or web page that can be handed to the default desktop app."""
    uri = delocalize(url)
    parts = urlsplit(uri)
    if parts.scheme in {"http", "https"} and parts.hostname:
        return uri
    if parts.scheme == "file":
        path = Path(unquote(parts.path))
        if path.suffix[1:].lower() in _EXTERNAL_FILES:
            return uri
    return None


def resolve(target: str, cwd: str = "") -> str:
    """Turn agent or URL-bar text into a loadable URL, or raise TargetError."""
    try:
        return _resolve(target, cwd)
    except ValueError as exc:  # urlsplit on e.g. "file://[::1/x"
        if isinstance(exc, TargetError):
            raise
        raise TargetError(f"Not a usable address: {exc}") from None


def preview_url(target: str, cwd: str = "") -> str:
    """Resolve a target and give workspace files their isolated origin."""
    return localize(resolve(target, cwd), cwd)


def _resolve(target: str, cwd: str) -> str:
    text = _plain((target or "").strip())
    if not text:
        raise TargetError("Nothing to open.")
    if _AMBIGUOUS.search(text):
        raise TargetError("Addresses may not contain backslashes or control characters.")
    lowered = text.lower()
    if lowered.startswith(f"{SCHEME}://"):
        # Older tool results or bookmarks can carry the address of the
        # private renderer. Resolve through the original file again.
        original = delocalize(text)
        if original == text:
            raise TargetError("This preview address expired. Open the original file path.")
        return _resolve(original, cwd)
    if lowered == "about:blank":
        return lowered
    if lowered.startswith(("http://", "https://")):
        if " " in text:
            raise TargetError("A web address may not contain spaces.")
        parts = urlsplit(text)
        if not parts.hostname:
            raise TargetError("A web address must include a host.")
        _ = parts.port  # Validate a port, if given.
        return text
    if lowered.startswith("file://"):
        parts = urlsplit(text)
        if parts.netloc.lower() not in ("", "localhost"):
            raise TargetError("A file URL must name a file on this computer.")
        return _file_uri(local_path(parts.path), "", parts.query, parts.fragment)
    if _LOOPBACK_HOST.match(text) and " " not in text:
        return _resolve(f"http://{text}", cwd)
    if _SCHEME.match(text) and not re.match(r"^[^/:]+:\d", text):
        raise TargetError(f"Unsupported address: {text.split(':', 1)[0]}: pages only.")
    try:
        # A literal filename takes priority over Markdown URL escaping.
        return _file_uri(text, cwd)
    except TargetError as missing:
        # A relative Markdown destination may be percent-encoded or have a
        # fragment, even when the file itself is on disk.
        name, _, fragment = text.partition("#")
        name, _, query = name.partition("?")
        decoded = unquote(name)
        if decoded != text:
            try:
                return _file_uri(decoded, cwd, query, fragment)
            except TargetError:
                pass
        host = text.split("/", 1)[0]
        suffix = host.rsplit(".", 1)[-1].split(":", 1)[0].lower() if "." in host else ""
        # "report.html" is a missing file, not a website; a domain has a real TLD.
        if suffix.isalpha() and suffix not in _FILE_SUFFIXES and " " not in text \
                and not text.startswith((".", "/", "~")):
            return _resolve(f"https://{text}", cwd)
        raise missing from None


def _file_uri(text: str, cwd: str, query: str = "", fragment: str = "") -> str:
    if not text or _AMBIGUOUS.search(text):
        raise TargetError("A preview needs a valid file path.")
    if on_network(text):
        raise TargetError("Files on another computer cannot be previewed.")
    try:
        path = Path(text).expanduser()
    except RuntimeError as exc:
        raise TargetError(str(exc)) from None
    if not path.is_absolute():
        if not cwd:
            raise TargetError(f"Open a project first or use an absolute path for {text}.")
        path = Path(cwd) / path
    try:
        if not path.is_file():
            if path.is_dir():
                raise TargetError(f"Choose a file to preview inside {path}.")
            raise TargetError(f"No such file: {path}")
    except OSError as exc:
        raise TargetError(f"Cannot open {path}: {exc.strerror}") from None
    real = urlsplit(Path(os.path.realpath(path)).as_uri()).path
    return urlunsplit(("file", "", real, query, fragment))


def resolve_local_file_or_dir(target: str, cwd: str = "") -> tuple[str, bool] | None:
    """Resolve a local path, ``file://``, or ``helios-file://`` URI to ``(real_path, is_dir)``.

    Returns ``None`` for remote URLs, ambiguous strings, or nonexistent paths.
    Unlike :func:`resolve`, directories are accepted so file-browser links and
    folder cards can open them in the system file manager.
    """
    text = _plain((target or "").strip())
    if not text or _AMBIGUOUS.search(text):
        return None
    lowered = text.lower()
    if lowered.startswith(f"{SCHEME}://"):
        original = delocalize(text)
        if original == text:
            return None
        text = original
        lowered = text.lower()
    if lowered.startswith(("http://", "https://", "mailto:", "about:")):
        return None
    candidates: list[str] = []
    if lowered.startswith("file://"):
        parts = urlsplit(text)
        if parts.netloc.lower() not in ("", "localhost"):
            return None
        candidates.append(local_path(parts.path))
    elif _SCHEME.match(text):
        return None
    else:
        candidates.append(text)
        name, _, _ = text.partition("#")
        name, _, _ = name.partition("?")
        decoded = unquote(name)
        if decoded != text:
            candidates.append(decoded)

    for raw in candidates:
        if not raw or _AMBIGUOUS.search(raw) or on_network(raw):
            continue
        try:
            path = Path(raw).expanduser()
        except RuntimeError:
            continue
        if not path.is_absolute():
            if not cwd:
                continue
            path = Path(cwd) / path
        try:
            if path.is_dir():
                return os.path.realpath(path), True
            if path.is_file():
                return os.path.realpath(path), False
        except OSError:
            continue
    return None


def resolve_directory(target: str, cwd: str = "") -> str | None:
    """Return the real path when *target* points at an existing local directory."""
    resolved = resolve_local_file_or_dir(target, cwd)
    if resolved is not None and resolved[1]:
        return resolved[0]
    return None


def localize(url: str, cwd: str) -> str:
    """Serve a ``file://`` URL inside a free root through ``helios-file``."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "file":
        return url
    path = os.path.realpath(local_path(parts.path))
    roots = [r for r in free_roots(cwd) if within(path, r)]
    if not roots:
        return url
    root = max(roots, key=len)
    key = next((k for k, r in _roots.items() if r == root), None)
    if key is None:
        key = secrets.token_hex(8)
        _roots[key] = root
    return urlunsplit((SCHEME, key, "/" + quote(Path(os.path.relpath(path, root)).as_posix()), parts.query, parts.fragment))


def delocalize(url: str) -> str:
    """The ``file://`` URL a ``helios-file`` page stands for (for other apps)."""
    parts = urlsplit(url)
    root = _roots.get(parts.hostname or "") if parts.scheme == SCHEME else None
    if root is None:
        return url
    path = os.path.normpath(os.path.join(root, unquote(parts.path).lstrip("/")))
    if not within(path, root):
        return url
    return urlunsplit(("file", "", urlsplit(Path(path).as_uri()).path, parts.query, parts.fragment))


def root_for(key: str) -> str | None:
    return _roots.get(key)


def consent_scope(url: str, cwd: str = "") -> str:
    """``""`` when an agent may use this page freely, else what to ask about.

    The answer is a host for web pages, a path for files, and the URL itself
    for anything else (an ``about:blank`` popup inherits its opener's origin,
    so it is never free). Fails closed: anything unparsable needs consent.
    """
    try:
        parts = urlsplit(url or "")
        scheme = parts.scheme.lower()
        if scheme == SCHEME:
            root = _roots.get(parts.hostname or "")
            # Another chat's project is not this agent's work.
            return "" if root and root in free_roots(cwd) else (root or url)
        if scheme == "file":
            # Never free: a file:// page can frame any file on the machine.
            return os.path.realpath(local_path(parts.path))
        if scheme in {"http", "https"}:
            host = (parts.hostname or "").lower()
            return "" if _is_loopback(host) else host or url
    except ValueError:
        pass
    return url or "about:blank"


def is_web_scope(scope: str) -> bool:
    """A host, which the person may allow permanently; paths and URLs are one-off."""
    return bool(scope) and not any(mark in scope for mark in "/\\:")


def free_roots(cwd: str) -> list[str]:
    """The chat's own folder, unless it contains the home folder.

    Not the temp directory: it is shared by every program, including other
    agents' transcripts.
    """
    if not cwd:
        return []
    real = os.path.realpath(cwd)
    # "/", "/home" or the home folder itself would free the person's files.
    return [] if within(os.path.realpath(os.path.expanduser("~")), real) else [real]


def within(path: str, root: str) -> bool:
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    # Dev servers print 0.0.0.0; connecting to it reaches this machine.
    return address.is_loopback or address.is_unspecified
