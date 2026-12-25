"""Unified session list — the primary navigation surface.

One merged, newest-first list of every session on this machine plus the
other hosts' sessions from the shared session pool. The old per-cwd "project"
level is gone as navigation (it collapsed: ~70% of sessions live in the
/home/<user> catch-all, and throwaway `_tmp_*` clone dirs made the
rest noise) — a session's project dir is now just metadata:

  * host chip — pool sessions show their origin host (read-only)
  * the local cwd is not shown on the row by design; it stays available
    via the per-cwd filter choices and the row's right-click "Copy folder path"

A filter dropdown (All / This machine / per-cwd labels / per-host /
Temporary / Agent-launched) replaces project selection. Throwaway cwds
(/tmp/*, _tmp_*) are hidden from All and live behind the Temporary filter.
Headless Claude runs Helios did not start (scripts, cron, other agents'
`claude -p`) are hidden the same way behind Agent-launched; see
backend/session_origin.py.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, GObject, Gtk, Pango  # noqa: E402

from dataclasses import dataclass
from pathlib import Path

from helios.backend import session_archiver, session_providers, work_store
from helios.backend.execution_activity import ViewsReader
from helios.backend.project_names import store as name_store
from helios.backend.projects import (
    REMOVED_BY_ARCHIVE,
    REMOVED_BY_DELETE,
    Session,
    delete_session_files,
    discover_local_sessions,
    discover_pool_sessions,
    drop_empty_sessions,
    ensure_local_project,
    is_throwaway_cwd,
    purge_removed_sessions,
)
from helios.backend.session_origin import (
    agent_launched_ids,
    helios_owned_session_ids,
)
from helios.backend.session_state import (
    STATE_AWAITING,
    STATE_ERRORED,
    STATE_IDLE,
    STATE_READY,
    STATE_WORKING,
    SessionStatus,
    discover_active_session_ids,
    status_for,
)
from helios.backend.process.title_generator import TitleGenerator, store as title_store
from helios.backend.ui_state import store as ui_state_store
from helios.desktop import short_path
from helios.log import get_logger
from helios.widgets._motion import BASE_MS
from helios.widgets._pulse import pulse, still
from helios.widgets._signals import weak_callback

_log = get_logger("sessions")


# Sort priority — lowest sorts to the top. Mirrors what most wants attention:
#   working  -- claude is actually doing something right now
#   awaiting -- you typed and never got a reply; act now
#   errored  -- last action returned an error
#   ready    -- a process is alive but idle, waiting for input
#   idle     -- nothing pending, no process
_STATE_SORT_RANK = {
    STATE_WORKING: 0,
    STATE_AWAITING: 1,
    STATE_ERRORED: 2,
    STATE_READY: 3,
    STATE_IDLE: 4,
}

FILTER_ALL = "all"
FILTER_LOCAL = "local"
FILTER_TEMP = "temp"
FILTER_AGENT = "agent"
# plus dynamic "host:<origin>" and "cwd:<path>" values.

# Reserved id for the one staged fresh chat (New Chat clicked, nothing sent
# yet). It is not a provider session id: the row is a pure sidebar
# placeholder, never emitted as a selection and never touched on disk. A
# just-started session replaces it under its real provider id — see
# show_pending_session.
PENDING_STAGED_ID = "__helios_pending_new_chat__"


def _pending_title(text: str) -> str:
    """One-line sidebar title for a pending row, from its first message."""
    title = " ".join((text or "").split())
    if len(title) > 80:
        title = title[:77] + "..."
    return title


@dataclass(slots=True)
class _CoalescedWorkInfo:
    work_id: str
    member_session_ids: tuple[str, ...]
    member_sessions: tuple[Session, ...]
    model_count: int
    tooltip: str


def _archive_location() -> str:
    """The archive folder as shown to people; HELIOS_STATE_DIR can move it."""
    root = session_archiver.ARCHIVE_ROOT
    try:
        return os.path.join("~", root.relative_to(Path.home()))
    except ValueError:
        return str(root)


def _driver_status(
    sid: str, status: SessionStatus, group: _CoalescedWorkInfo | None,
    live: set[str], working: set[str] | None,
) -> SessionStatus:
    """Use the driver's current state in both directions for owned rows."""
    if working is None or status.external:
        return status
    ids = group.member_session_ids if group else (sid,)
    if not working.isdisjoint(ids):
        if status.state != STATE_WORKING:
            return SessionStatus(STATE_WORKING, status.last_response_at)
    elif sid in live and status.state == STATE_WORKING:
        # A final tool call or a missing transcript may look busy indefinitely
        # after a native terminal receipt has already ended this turn.
        return SessionStatus(STATE_READY, status.last_response_at)
    return status


class SessionList(Gtk.Box):
    __gsignals__ = {
        "execution-views": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "session-selected": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # Emitted just before files are removed, so live drivers stop first and
        # cannot write the transcript back as an untitled ghost row.
        "sessions-deleting": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # Emitted after a delete completes; carries a list[str] of session ids.
        "sessions-deleted": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # Emitted after a row's inline Archive moved transcripts into
        # ~/.helios/session-archive; carries a list[str] of session ids. Not a
        # delete: the transcript survives, so observers keep its settings.
        "sessions-archived": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        # Emitted from a row's right-click "Stop session"; carries session_id.
        "session-stop-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    # Cap how many uncached titles we eagerly LLM-generate per render. The top
    # N most-recent rows get auto-generation; older rows fall back to the
    # first-message title until the user actually clicks one, at which point
    # _on_row_selected queues that row's title individually.
    _TITLE_GEN_TOP_N = 30

    _STATUS_REFRESH_MS = 2000
    _STATUS_BACKOFF_MS = 30000

    # Frames to keep re-asserting the restored scroll offset for. One is not
    # enough: see _restore_scroll.
    _SCROLL_RESTORE_FRAMES = 3

    def __init__(self, *, work_store=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("helios-session-list")

        self._work_store = work_store
        self._ui_state = ui_state_store()

        # Header — title + subtitle on the left, select-mode toggle on the right.
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.set_margin_top(12)
        header.set_margin_bottom(4)
        header.set_margin_start(16)
        header.set_margin_end(10)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_col.set_hexpand(True)
        self._title = Gtk.Label(label="Sessions", xalign=0)
        self._title.add_css_class("title-4")
        self._title.set_ellipsize(3)
        self._subtitle = Gtk.Label(xalign=0)
        self._subtitle.add_css_class("dim-label")
        self._subtitle.add_css_class("caption")
        text_col.append(self._title)
        text_col.append(self._subtitle)
        header.append(text_col)

        self._select_btn = Gtk.ToggleButton()
        self._select_btn.set_icon_name("object-select-symbolic")
        self._select_btn.add_css_class("flat")
        self._select_btn.set_tooltip_text("Select multiple sessions to delete")
        self._select_btn.set_valign(Gtk.Align.CENTER)
        self._select_btn.connect("toggled", self._on_select_mode_toggled)
        header.append(self._select_btn)

        self.append(header)

        # Filter dropdown — replaces the old projects panel. Choices rebuilt
        # on every reload from what's actually on disk.
        self._filter: str = str(self._ui_state.get("session_filter", FILTER_ALL))
        self._filter_ids: list[str] = [FILTER_ALL]
        self._filter_updating = False
        self._filter_dd = Gtk.DropDown.new_from_strings(["All sessions"])
        self._filter_dd.add_css_class("helios-session-filter")
        self._filter_dd.set_margin_start(12)
        self._filter_dd.set_margin_end(12)
        self._filter_dd.set_margin_bottom(8)
        self._filter_dd.connect("notify::selected", self._on_filter_changed)
        self.append(self._filter_dd)

        # List.
        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.add_css_class("navigation-sidebar")
        self._row_selected_handler = self._listbox.connect(
            "row-selected", self._on_row_selected
        )
        # selected-rows-changed fires in MULTIPLE mode, used to update the
        # "Delete N" counter in the action bar.
        self._listbox.connect("selected-rows-changed", self._on_selected_rows_changed)

        self._scroller = Gtk.ScrolledWindow()
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_vexpand(True)
        self.append(self._scroller)
        # A press anywhere in the list outside the open Archive/Delete pair
        # folds it back — the "tap elsewhere" of a swipe-to-delete row.
        # Capture phase so the press still reaches the row it lands on.
        dismiss = Gtk.GestureClick()
        dismiss.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        dismiss.connect("pressed", self._on_list_pressed)
        self._scroller.add_controller(dismiss)
        # Scroll offset to put back after a rebuild, and how many more frames
        # to keep asserting it for. Non-None also means "a restore tick is in
        # flight", which is what keeps a second render from stacking another.
        self._pending_scroll: float | None = None
        self._scroll_frames = 0
        # Handle for the in-flight restore tick. Held so a cancel can actually
        # unregister it: clearing _pending_scroll alone leaves the callback
        # registered, and a later preserving render would then register a
        # SECOND one. Both decrement the shared _scroll_frames, so the 3-frame
        # budget burns in ~2 frames — below the 2-frame minimum measured on
        # GTK 4.22, i.e. a restore that lands at the wrong offset.
        self._scroll_tick: int | None = None

        # Action bar — revealed only in select mode.
        self._action_revealer = Gtk.Revealer()
        self._action_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self._action_revealer.set_transition_duration(BASE_MS)
        self._action_revealer.set_reveal_child(False)

        # Two rows: all four buttons side by side, with counts, are wider than
        # the narrowest sidebar and would push it out.
        action_bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        action_bar.add_css_class("helios-action-bar")
        action_bar.set_margin_start(12)
        action_bar.set_margin_end(12)
        action_bar.set_margin_top(8)
        action_bar.set_margin_bottom(12)

        self._select_all_btn = Gtk.Button.new_with_label("Select all")
        self._select_all_btn.add_css_class("flat")
        self._select_all_btn.connect("clicked", lambda *_: self._select_all())
        selection_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        selection_row.append(self._select_all_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        selection_row.append(spacer)

        cancel_btn = Gtk.Button.new_with_label("Cancel")
        cancel_btn.add_css_class("flat")
        cancel_btn.connect("clicked", lambda *_: self._set_select_mode(False))
        selection_row.append(cancel_btn)
        action_bar.append(selection_row)

        # Same order as a row's inline pair: Archive, then Delete.
        remove_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        remove_row.set_homogeneous(True)
        action_bar.append(remove_row)

        self._archive_btn = Gtk.Button.new_with_label("Archive")
        self._archive_btn.set_tooltip_text(
            f"Move the selected transcripts to {_archive_location()}"
        )
        self._archive_btn.set_hexpand(True)
        self._archive_btn.set_sensitive(False)
        self._archive_btn.connect("clicked", lambda *_: self._confirm_archive())
        remove_row.append(self._archive_btn)

        self._delete_btn = Gtk.Button.new_with_label("Delete")
        self._delete_btn.add_css_class("destructive-action")
        self._delete_btn.set_sensitive(False)
        self._delete_btn.connect("clicked", lambda *_: self._confirm_delete())
        remove_row.append(self._delete_btn)
        # A wide font shortens these labels instead of pushing the sidebar out.
        for button in (self._select_all_btn, cancel_btn, self._archive_btn, self._delete_btn):
            button.get_child().set_ellipsize(Pango.EllipsizeMode.END)

        self._action_revealer.set_child(action_bar)
        self.append(self._action_revealer)

        # Empty state placeholder.
        self._empty = Gtk.Label(label="No sessions yet — start a new chat.")
        self._empty.add_css_class("dim-label")
        self._empty.set_vexpand(True)
        self._empty.set_valign(Gtk.Align.CENTER)
        self._scroller.set_child(self._empty)

        # Merged session caches. Local is rescanned cheaply on every reload;
        # the pool lives on a soft CIFS mount and is rescanned off-thread
        # only when asked (manual reload / startup).
        self._local_sessions: list[Session] = []
        self._pool_sessions: list[Session] = []
        # Local headless sessions Helios did not launch (recomputed per
        # reload); hidden from every filter except Agent-launched.
        self._agent_session_ids: set[str] = set()
        # Bumped per reload; in-flight pool scans / title workers check it
        # and abandon work that belongs to a list we've since rebuilt.
        self._reload_gen = 0

        self._select_mode = False

        # The one row showing its inline Archive/Delete pair, by session id so
        # a list rebuild can reopen it rather than snap it shut mid-decision.
        self._confirming_id = ""

        # Session ids that MainWindow knows are live (e.g. its own driver
        # whose id was just emitted in `system/init`). The /proc scan can't
        # see these because they aren't in the subprocess's argv until
        # after `--resume <id>` would have been passed (which it wasn't for
        # fresh chats). MainWindow pushes updates via set_live_session_ids.
        self._live_session_ids: set[str] = set()

        # Ids the user deleted or archived this run, mapped to how. A stopped
        # claude process can rewrite its transcript after removal (its exit
        # trailer), so reload() re-applies the removal instead of showing a
        # dead "Session <id>" row. See projects.purge_removed_sessions.
        self._removed_sessions: dict[str, str] = {}
        self._removed_recheck_id = 0

        # Optimistic sidebar rows whose transcript file has not landed yet:
        # the staged fresh chat (PENDING_STAGED_ID) and just-started live
        # sessions under their real provider id. Kept apart from the
        # disk-discovered caches so a reload can neither drop them (the file
        # is not there to discover) nor duplicate them (discovery supersedes
        # a pending entry the moment its file exists). Without this, a new
        # session was invisible until its provider wrote the transcript —
        # seconds to minutes — so several sessions could not be launched in
        # quick succession and told apart.
        self._pending_sessions: dict[str, Session] = {}

        # LLM-backed title cache + async generator.
        self._title_store = title_store()
        self._title_gen = TitleGenerator()
        self._title_gen_handler_id = self._title_gen.connect(
            "title-generated", self._on_title_generated
        )
        # session_id -> row, for live updates when a title arrives.
        self._rows_by_id: dict[str, _SessionRow] = {}
        self._coalesced_by_rep_id: dict[str, _CoalescedWorkInfo] = {}
        # session_id -> "Reading foo.py"; survives a re-render.
        self._live_activity: dict[str, str] = {}
        # Sessions with a background question waiting on the user (a "needs you"
        # dot), driven by MainWindow. Survives row rebuilds (re-applied on render).
        self._pending_q_ids: set[str] = set()

        # Periodic status refresh — re-derives every visible LOCAL row's
        # status on a background thread and recolors changed dots in place.
        # Pool rows are skipped: they're archive copies on a slow mount and
        # always idle.
        self._status_cursor = 0
        self._status_tick_running = False
        self._refresh_mode = "active"
        self._views_reader = ViewsReader()
        # Pool rows whose provider chips have been resolved in the current
        # reload generation (session_id -> ProviderResolution). Cleared on
        # reload() so pool transcripts keep their once-per-reload stat cadence
        # while newly revealed pool rows resolve immediately per row.
        self._pool_resolved_providers: dict[
            str, session_providers.ProviderResolution
        ] = {}
        self._status_timer_id = GLib.timeout_add(
            self._STATUS_REFRESH_MS, self._tick_status
        )
        # Set on shutdown() so the status timer and any in-flight idle_add from
        # the pool/title/status daemon threads bail out instead of touching a
        # finalizing widget tree.
        self._destroyed = False

    # ── Public API ───────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Stop the status timer and ignore in-flight background callbacks.

        Called by the window on close so a daemon thread that resolves a title
        or status right as the widgets finalize can't crash on idle_add."""
        self._destroyed = True
        # A title subprocess/local-LLM request can finish long after the list
        # has been torn down. Disconnect the producer as well as guarding the
        # callback below: the guard covers an emission already dispatched,
        # while disconnect prevents future emissions from retaining this list.
        if self._title_gen_handler_id:
            try:
                self._title_gen.disconnect(self._title_gen_handler_id)
            except Exception:
                pass
            self._title_gen_handler_id = 0
        if self._status_timer_id:
            try:
                GLib.source_remove(self._status_timer_id)
            except Exception:
                pass
            self._status_timer_id = 0
        self._views_reader.close()

    def set_refresh_mode(self, mode: str) -> None:
        """Adjust background status polling cadence for focus, visibility, and lock state.

        ``active`` polls at ``_STATUS_REFRESH_MS``; ``backoff`` slows polling to
        ``_STATUS_BACKOFF_MS`` while unfocused but visible; ``paused`` cancels the
        timer completely while hidden/unmapped or behind a locked/blanked desktop.
        Returning to ``active`` queues an immediate refresh.
        """
        if mode not in ("active", "backoff", "paused"):
            raise ValueError(f"unknown refresh mode: {mode!r}")
        if self._destroyed or mode == self._refresh_mode:
            return
        self._refresh_mode = mode
        if self._status_timer_id:
            try:
                GLib.source_remove(self._status_timer_id)
            except Exception:
                pass
            self._status_timer_id = 0
        if mode == "paused":
            return
        interval = (
            self._STATUS_REFRESH_MS if mode == "active" else self._STATUS_BACKOFF_MS
        )
        self._status_timer_id = GLib.timeout_add(interval, self._tick_status)
        if mode == "active":
            GLib.idle_add(self._kick_status_tick)

    def reload(
        self, *, preserve_selection: bool = False, rescan_pool: bool = True
    ) -> None:
        """Re-discover sessions and rebuild the list.

        Local discovery is synchronous (cheap). When `rescan_pool` is set the
        pool is re-scanned on a daemon thread and merged in when ready —
        otherwise the previously-scanned pool sessions are reused (callers on
        hot paths like turn-end pass rescan_pool=False so a CIFS walk isn't
        triggered every turn).

        Pool sessions are opt-in (`show_pool_sessions`, default off): the
        read-only rows from other hosts can't be resumed here and mostly add
        noise. When the setting is off, previously merged pool rows are
        dropped too, so flipping the toggle takes effect on the next reload."""
        self._reload_gen += 1
        self._pool_resolved_providers.clear()
        gen = self._reload_gen
        # Hide sidecar-only ghost rows (CLI-written ai-title/last-prompt stubs
        # with no conversation). Always keep: sessions Helios is actively driving
        # (live_ids), the currently-selected row (so a reload never yanks the
        # user out of the chat they're viewing, even in the content-less edge
        # case), and ones just created. See projects.drop_empty_sessions.
        keep_ids = set(self._live_session_ids)
        sel_row = self._listbox.get_selected_row()
        if sel_row is not None and getattr(sel_row, "session", None) is not None:
            keep_ids.add(sel_row.session.session_id)
        local = purge_removed_sessions(
            discover_local_sessions(),
            self._removed_sessions,
            archive=session_archiver.archive_session,
        )
        self._local_sessions = drop_empty_sessions(
            local,
            live_ids=keep_ids,
            now=time.time(),
        )
        self._agent_session_ids = agent_launched_ids(
            self._local_sessions,
            owned_ids=helios_owned_session_ids(),
            keep_ids=keep_ids,
        )
        if not ui_state_store().get("show_pool_sessions", False):
            self._pool_sessions = []
            rescan_pool = False
        self._rebuild_filter_choices()
        self._render(preserve_selection=preserve_selection)

        if not rescan_pool:
            return

        def _scan_pool() -> None:
            try:
                # Discovery also proves/removes descendant-only transcripts
                # while this worker owns the slow pool I/O. The GTK callback
                # below only assigns the already-filtered result.
                remote = discover_pool_sessions()
            except Exception:
                remote = []
            GLib.idle_add(self._apply_pool_sessions, remote, gen)

        threading.Thread(
            target=_scan_pool, name="helios-pool-discover", daemon=True
        ).start()

    def has_rows(self) -> bool:
        """Any session rows currently rendered? (Used by startup to decide
        between selecting a session and showing the fresh-chat UI.)"""
        return bool(self._rows_by_id)

    # ── Optimistic (pending) rows ────────────────────────────────────
    #
    # A new session used to reach the sidebar only when reload() discovered
    # its transcript file, and MainWindow polled for that file for up to
    # ~30s after session-started because some providers write it only once
    # the first turn is accepted. The rows below close both gaps: the
    # staged fresh chat appears the moment New Chat is clicked, and the
    # just-started session appears the moment its provider id is known —
    # in the same main-loop turn, with no file wait at all.

    def pending_session_ids(self) -> set[str]:
        """Ids of the optimistic rows currently held (test/debug aid)."""
        return set(self._pending_sessions)

    def _pending_project(self, project, cwd: str):
        if project is not None and getattr(project, "path", None) is not None:
            return project
        if cwd:
            try:
                return ensure_local_project(cwd)
            except OSError:
                return None
        return None

    def show_staged_session(self, project=None, *, cwd: str = "", title: str = "") -> bool:
        """Show the staged fresh chat (New Chat, nothing sent yet) at once.

        One staged row exists at a time: staging another fresh chat replaces
        it, and selecting a real session clears it (MainWindow) — including
        the just-started session's own row, which show_pending_session adds
        alongside it under the real provider id. Returns True when the
        rendered list changed."""
        if self._destroyed:
            return False
        project = self._pending_project(project, cwd)
        if project is None:
            return False
        label = _pending_title(title) or "New chat"
        existing = self._pending_sessions.get(PENDING_STAGED_ID)
        if (
            existing is not None
            and existing.project.cwd == project.cwd
            and existing.title == label
        ):
            return False
        self._pending_sessions[PENDING_STAGED_ID] = Session(
            project=project,
            session_id=PENDING_STAGED_ID,
            path=project.path / f"{PENDING_STAGED_ID}.jsonl",
            mtime=time.time(),
            size=0,
            title=label,
            first_message_loaded=True,
            pending=True,
        )
        self._render(preserve_selection=True)
        return True

    def show_pending_session(
        self,
        session_id: str,
        *,
        cwd: str = "",
        project=None,
        title: str = "",
    ) -> bool:
        """Show a just-started session now, before its transcript lands.

        Called from MainWindow's session-started handling, in the same turn
        the provider id becomes known — no 400ms delay and no polling for
        ``<session_id>.jsonl``. Discovery supersedes the placeholder on the
        first reload that finds the real file; if the driver leaves the live
        set first, set_live_session_ids prunes it. Returns True when a
        placeholder is (now) held."""
        if self._destroyed:
            return False
        session_id = str(session_id or "").strip()
        if not session_id or session_id == PENDING_STAGED_ID:
            return False
        discovered = {s.session_id for s in self._local_sessions + self._pool_sessions}
        if session_id in discovered:
            self._pending_sessions.pop(session_id, None)
            return False
        project = self._pending_project(project, cwd)
        if project is None:
            return False
        label = _pending_title(title)
        if not label:
            staged = self._pending_sessions.get(PENDING_STAGED_ID)
            if staged is not None and staged.title != "New chat":
                label = staged.title
        existing = self._pending_sessions.get(session_id)
        if existing is not None:
            if label and label != existing.title:
                existing.title = label
                existing.mtime = time.time()
                self._render(preserve_selection=True)
            return True
        # The staged row is NOT dropped here: it may belong to a newer fresh
        # chat the user staged while this (background) session was starting.
        # When this session is the visible one, MainWindow selects its row
        # right after this call and that selection clears the staged row.
        self._pending_sessions[session_id] = Session(
            project=project,
            session_id=session_id,
            path=project.path / f"{session_id}.jsonl",
            mtime=time.time(),
            size=0,
            title=label or "New chat",
            first_message_loaded=True,
            pending=True,
        )
        self._render(preserve_selection=True)
        return True

    def clear_staged_session(self) -> bool:
        """Drop the staged fresh-chat row (a real session took the view)."""
        if self._pending_sessions.pop(PENDING_STAGED_ID, None) is None:
            return False
        if not self._destroyed:
            self._render(preserve_selection=True)
        return True

    def set_live_session_ids(self, ids: set[str]) -> None:
        """Tell the list which session ids belong to drivers Helios itself is
        currently running, so dots flip to "active" without waiting for /proc
        detection. Re-renders preserving selection — must NOT auto-select the
        first row (that would fire session-selected and yank the user out of
        the chat they just started)."""
        # driver_manager.register_started()/forget() emit live-id changes; a
        # driver registering or exiting during window close would otherwise
        # re-render the finalizing list. Refuse the projection after shutdown.
        if self._destroyed:
            return
        # A pending live row whose driver has left the live set without its
        # transcript ever landing is a session that failed to start — prune
        # it here, the one place live-set shrinkage is observed. The staged
        # row is exempt: no driver owns it yet.
        discovered = {s.session_id for s in self._local_sessions + self._pool_sessions}
        pruned = False
        for pending_id in list(self._pending_sessions):
            if pending_id == PENDING_STAGED_ID:
                continue
            if pending_id not in ids and pending_id not in discovered:
                del self._pending_sessions[pending_id]
                pruned = True
        if ids == self._live_session_ids and not pruned:
            return
        for sid in self._live_session_ids - ids:
            self._live_activity.pop(sid, None)
        self._live_session_ids = set(ids)
        if (
            self._local_sessions
            or self._pool_sessions
            or self._pending_sessions
            or pruned
        ):
            self._render(preserve_selection=True)

    def set_working_ids_provider(self, provider) -> None:
        """Helios's own drivers know exactly which sessions are mid-turn or
        waiting on background work; the transcript tail cannot (a turn's
        text, thinking and tool records land one at a time, so mid-turn the
        tail often ends on text and read as ready: a green dot under a
        "working" caption)."""
        self._working_ids_provider = provider

    def set_live_activity(self, session_id: str, text: str) -> None:
        """Push one session's current activity onto its row, if it has one.

        Deliberately does NOT re-render: this arrives on every stream delta of
        every running session, and a full list rebuild at that rate would make
        the sidebar unusable. Held in a dict as well as on the widget so a
        re-render for some unrelated reason does not blank a live row.
        """

        if self._destroyed or not session_id:
            return
        text = (text or "").strip()
        if text:
            self._live_activity[session_id] = text
        else:
            self._live_activity.pop(session_id, None)
        row = self._rows_by_id.get(session_id)
        if row is not None:
            row.set_live_activity(text)

    def clear_selection(self) -> None:
        """Deselect without emitting session-selected. A fresh chat must not
        leave the previous row selected: the next re-render would re-fire it,
        adopting that row's provider and silently replacing the model the
        user just picked (Muse Full → Claude, 2026-10-22)."""
        self._listbox.handler_block(self._row_selected_handler)
        try:
            self._listbox.unselect_all()
        finally:
            self._listbox.handler_unblock(self._row_selected_handler)

    def select_session(self, session_id: str) -> bool:
        """Select the row for `session_id` if it's currently visible.

        Returns True if a matching row was found and selected. Safe to call
        for the live session: MainWindow's session-selected handler early-
        returns when the id matches the running driver."""
        row = self._rows_by_id.get(session_id)
        if row is None:
            return False
        if self._listbox.get_selected_row() is row:
            # Programmatic provider switching may need to reopen the already-
            # selected native row after a temporary blank/new sibling view.
            # Gtk emits no row-selected change for selecting the same row.
            self._on_row_selected(self._listbox, row)
        else:
            self._listbox.select_row(row)
        return True

    def reveal_session(self, session_id: str) -> bool:
        """Like select_session, but if the row is filtered out, switch to a
        filter that can contain it and try again. ALL holds every non-throwaway
        session (incl. pool rows); TEMP holds the throwaway (`_tmp_`/`/tmp`)
        ones; AGENT holds headless runs Helios did not launch — so a background
        session anywhere can always be surfaced."""
        if self.select_session(session_id):
            return True
        original = self._filter
        for candidate in (FILTER_ALL, FILTER_TEMP, FILTER_AGENT):
            if candidate != self._filter and candidate in self._filter_ids:
                self._set_filter(candidate)
                if self.select_session(session_id):
                    return True
        # Not found anywhere — don't strand the user on a wrong filter.
        if self._filter != original and original in self._filter_ids:
            self._set_filter(original)
        return False

    def session_path(self, session_id: str) -> str:
        """Return the discovered transcript file path for session_id, if known."""
        if not session_id:
            return ""
        row = self._rows_by_id.get(session_id)
        if row is not None:
            sess = getattr(row, "session", None)
            path = getattr(sess, "path", None)
            if path:
                return str(path)
        for sess in getattr(self, "_all_sessions", ()) or ():
            if getattr(sess, "session_id", "") == session_id and getattr(sess, "path", None):
                return str(sess.path)
        pending = getattr(self, "_pending_sessions", {}).get(session_id)
        if pending is not None and getattr(pending, "path", None):
            return str(pending.path)
        return ""

    # ── Filter ───────────────────────────────────────────────────────

    def _rebuild_filter_choices(self) -> None:
        """Derive the dropdown's choices from what's actually on disk:
        All · This machine · one entry per distinct local cwd (custom label
        if renamed) · one entry per pool host · Temporary and Agent-launched
        (each only if any)."""
        names = name_store()
        labels: list[str] = ["All sessions", "This machine"]
        ids: list[str] = [FILTER_ALL, FILTER_LOCAL]

        cwds: dict[str, float] = {}
        has_temp = False
        has_agent = False
        agent_ids = getattr(self, "_agent_session_ids", set())
        for s in self._local_sessions:
            cwd = s.project.cwd
            if is_throwaway_cwd(cwd):
                has_temp = True
                continue
            if s.session_id in agent_ids:
                # Don't mint a cwd choice that would only ever list
                # agent runs (e.g. a batch job's private work dir).
                has_agent = True
                continue
            cwds[cwd] = max(cwds.get(cwd, 0.0), s.mtime)
        for cwd in sorted(cwds, key=lambda c: -cwds[c]):
            label = names.get(cwd) or short_path(cwd)
            labels.append(label)
            ids.append(f"cwd:{cwd}")

        hosts = sorted({s.project.origin for s in self._pool_sessions})
        for host in hosts:
            labels.append(host)
            ids.append(f"host:{host}")

        if has_temp:
            labels.append("Temporary")
            ids.append(FILTER_TEMP)
        if has_agent:
            labels.append("Agent-launched")
            ids.append(FILTER_AGENT)

        if self._filter not in ids:
            self._filter = FILTER_ALL

        self._filter_ids = ids
        self._filter_updating = True
        try:
            self._filter_dd.set_model(Gtk.StringList.new(labels))
            self._filter_dd.set_selected(ids.index(self._filter))
        finally:
            self._filter_updating = False

    def _on_filter_changed(self, dd: Gtk.DropDown, _pspec) -> None:
        if self._filter_updating:
            return
        idx = dd.get_selected()
        if idx < 0 or idx >= len(self._filter_ids):
            return
        new = self._filter_ids[idx]
        if new == self._filter:
            return
        self._filter = new
        self._ui_state.set("session_filter", new)
        # Never auto-select here: selecting a row re-points the chat and its
        # provider/model, which a filter click must not do behind the user.
        self._render(preserve_selection=True)

    def _set_filter(self, filter_id: str) -> None:
        """Programmatic filter change (reveal_session probing). Renders with
        preserve_selection=True so it never auto-selects row 0 — that would
        fire a spurious session-selected (and, via _pump_questions, could
        present the WRONG session's question). reveal_session selects the
        target explicitly afterward."""
        self._filter = filter_id
        self._ui_state.set("session_filter", filter_id)
        if filter_id in self._filter_ids:
            self._filter_updating = True
            try:
                self._filter_dd.set_selected(self._filter_ids.index(filter_id))
            finally:
                self._filter_updating = False
        self._render(preserve_selection=True)

    def _matches_filter(self, s: Session) -> bool:
        f = self._filter
        ro = s.project.read_only
        temp = not ro and is_throwaway_cwd(s.project.cwd)
        # Temporary wins: a throwaway-cwd agent run stays where it always was.
        agent = (
            not ro
            and not temp
            and s.session_id in getattr(self, "_agent_session_ids", ())
        )
        if f == FILTER_ALL:
            return not temp and not agent
        if f == FILTER_LOCAL:
            return not ro and not temp and not agent
        if f == FILTER_TEMP:
            return temp
        if f == FILTER_AGENT:
            return agent
        if f.startswith("host:"):
            return ro and s.project.origin == f[5:]
        if f.startswith("cwd:"):
            return not ro and not agent and s.project.cwd == f[4:]
        return True

    # ── Rendering ────────────────────────────────────────────────────

    def _apply_pool_sessions(self, remote: list[Session], gen: int) -> bool:
        # Drop results from a scan a newer reload has superseded.
        if self._destroyed or gen != self._reload_gen:
            return False
        self._pool_sessions = remote
        self._rebuild_filter_choices()
        self._render(preserve_selection=True)
        return False

    def _render(self, *, preserve_selection: bool) -> None:
        # Remember which session id was selected before the rebuild so we
        # can restore it when re-rendering only to update metadata.
        prior_selected_id = ""
        if preserve_selection:
            sel = self._listbox.get_selected_row()
            if sel is not None and isinstance(sel, _SessionRow):
                prior_selected_id = sel.session.session_id

        # Emptying the listbox destroys whichever row had focus, and GTK
        # answers that by moving focus to the top of the list and letting the
        # viewport's scroll-to-focus animate the sidebar up there — so the
        # list snapped to the top on every completed turn. Read the offset
        # before the rebuild; _restore_scroll puts it back.
        #
        # `is None` does double duty: it keeps the FIRST, pre-rebuild reading
        # and it means at most one restore tick is ever in flight. Note the
        # window is the whole restore, not just one frame -- a second
        # preserve_selection render landing during those ~3 frames is skipped,
        # so a user who scrolls inside that window gets yanked back to the
        # pre-first-render offset. Narrow (~50ms) and preferable to the
        # alternative, which is re-capturing a mid-animation offset.
        #
        # Only under preserve_selection: a preserve_selection=False render
        # deliberately selects row 0, and the top is the right place to be.
        offset = 0.0
        if preserve_selection and self._pending_scroll is None:
            offset = self._scroller.get_vadjustment().get_value()

        # When preserving selection, block the row-selected handler for the
        # ENTIRE rebuild — removing the currently-selected row from a
        # Gtk.ListBox automatically fires row-selected(None), which would
        # otherwise route through MainWindow → welcome page mid-chat.
        if preserve_selection:
            self._listbox.handler_block(self._row_selected_handler)
        try:
            self._render_inner(prior_selected_id, preserve_selection)
        finally:
            if preserve_selection:
                self._listbox.handler_unblock(self._row_selected_handler)

        if offset > 0:
            self._pending_scroll = offset
            self._scroll_frames = self._SCROLL_RESTORE_FRAMES
            # Unreachable today and kept anyway: the `_pending_scroll is None`
            # capture gate above already means a second preserving render
            # inside the window computes offset 0 and never gets here, so
            # removing this guard breaks no test. It states the invariant at
            # the line that would violate it — two ticks would share
            # `_scroll_frames` and halve the window — rather than leaving it
            # implied by a condition 20 lines up.
            if self._scroll_tick is None:
                self._scroll_tick = self.add_tick_callback(self._restore_scroll)
        elif not preserve_selection:
            # A non-preserving render means "land at the top", and it can arrive
            # while a previous restore is still in flight. Leaving the old
            # offset armed lets those remaining frames drag the sidebar back to
            # where it was before a render that deliberately selected row 0 —
            # the restore would silently overrule the newer intent. Clearing is
            # enough to stop it: the already-registered tick reads None on its
            # next frame and removes itself.
            self._cancel_scroll_restore()

    def _cancel_scroll_restore(self) -> None:
        """Drop a pending restore and unregister its tick.

        Both halves matter. Clearing the offset stops the value being
        reapplied; removing the callback stops a later render registering a
        second one alongside it, which would share `_scroll_frames` and halve
        the effective restore window.
        """
        self._pending_scroll = None
        self._scroll_frames = 0
        if self._scroll_tick is not None:
            self.remove_tick_callback(self._scroll_tick)
            self._scroll_tick = None

    def _load_continuity_groups(self) -> dict[str, tuple[object, tuple]]:
        injected = getattr(self, "_work_store", None)
        if injected is not None:
            try:
                return injected.continuity_work_groups()
            except Exception:
                return {}
        db_path = work_store.default_work_db_path()
        if db_path is None or not db_path.exists():
            return {}
        store = None
        try:
            store = work_store.WorkStore(db_path)
            return store.continuity_work_groups()
        except Exception:
            return {}
        finally:
            if store is not None:
                try:
                    store.close()
                except Exception:
                    pass

    def _coalesce_continuity_sessions(
        self,
        sessions: list[Session],
    ) -> tuple[list[Session], dict[str, _CoalescedWorkInfo]]:
        """Group multi-leg continuity Works into one unified sidebar row."""
        groups = self._load_continuity_groups()
        if not groups:
            return sessions, {}

        sid_to_work: dict[str, str] = {}
        for wid, (_work, legs) in groups.items():
            if len(legs) < 2:
                continue
            for leg in legs:
                if leg.native_session_id:
                    sid_to_work[leg.native_session_id] = wid

        if not sid_to_work:
            return sessions, {}

        members_by_work: dict[str, list[Session]] = {}
        passthrough: list[Session] = []
        for s in sessions:
            wid = "" if s.project.read_only else sid_to_work.get(s.session_id, "")
            if wid:
                members_by_work.setdefault(wid, []).append(s)
            else:
                passthrough.append(s)

        coalesced_meta: dict[str, _CoalescedWorkInfo] = {}
        for wid, members in members_by_work.items():
            _work, legs = groups[wid]
            leg_order = {
                leg.native_session_id: leg.leg_seq
                for leg in legs
                if leg.native_session_id
            }
            ordered_members = sorted(
                members,
                key=lambda item: (leg_order.get(item.session_id, 9999), item.mtime),
            )
            lead_src = ordered_members[0]
            tail_src = ordered_members[-1]
            # Prefer a custom/cached title on any leg, falling back to the initial leg's title.
            chosen_title = ""
            for cand in ordered_members:
                cached = self._title_store.get(cand.session_id)
                if cached:
                    chosen_title = cached
                    break
            if not chosen_title:
                chosen_title = lead_src.title or lead_src.ensure_title()
            rep = Session(
                project=tail_src.project,
                session_id=tail_src.session_id,
                path=tail_src.path,
                mtime=max(m.mtime for m in ordered_members),
                size=sum(m.size for m in ordered_members),
                title=chosen_title,
                first_message_loaded=bool(chosen_title),
                pending=all(getattr(m, "pending", False) for m in ordered_members),
            )
            distinct_models = list(
                dict.fromkeys(
                    (leg.provider, leg.model or leg.provider)
                    for leg in legs
                    if leg.provider
                )
            )
            model_count = max(len(distinct_models), 2 if len(legs) > 1 else 1)
            chain = " → ".join(
                (leg.model or leg.provider) for leg in legs if (leg.model or leg.provider)
            )
            member_sids = tuple(
                dict.fromkeys(
                    [m.session_id for m in ordered_members]
                    + [leg.native_session_id for leg in legs if leg.native_session_id]
                )
            )
            coalesced_meta[rep.session_id] = _CoalescedWorkInfo(
                work_id=wid,
                member_session_ids=member_sids,
                member_sessions=tuple(ordered_members),
                model_count=model_count,
                tooltip=f"Unified multi-model conversation: {chain}" if chain else "Unified multi-model conversation",
            )
            passthrough.append(rep)

        return passthrough, coalesced_meta

    def _render_inner(self, prior_selected_id: str, preserve_selection: bool) -> None:
        # A one-render PAINT HINT, not a cache: it is written only into a
        # freshly built row's initial chip, never consulted for routing, and
        # the next _apply_status_updates overwrites it unconditionally. A
        # session appearing for the first time correctly gets None ("…").
        prior_status = {sid: row.status for sid, row in self._rows_by_id.items()}
        prior_providers = dict(self._pool_resolved_providers)
        for sid, row in self._rows_by_id.items():
            if row.provider_resolution is not None or sid not in prior_providers:
                prior_providers[sid] = row.provider_resolution
        # Only unchanged rows can keep their GTK subtree. Use the displayed
        # identity, never the Work's additional lookup aliases.
        reusable = {}
        if preserve_selection and not self._select_mode:
            for row in self._rows_by_id.values():
                if not row._removing and not getattr(row.session, "pending", False):
                    reusable[row._render_key] = row

        # Discovery supersedes a pending row the moment its transcript
        # exists; hand the pending title (the first message, captured at
        # send time) to the real row so it never flashes "Session …".
        discovered_by_id = {
            s.session_id: s for s in self._local_sessions + self._pool_sessions
        }
        for pending_id, pending in list(self._pending_sessions.items()):
            real = discovered_by_id.get(pending_id)
            if real is None:
                continue
            if pending.title and pending.title != "New chat" and not real.title:
                real.title = pending.title
                real.first_message_loaded = True
            del self._pending_sessions[pending_id]

        sessions = [
            s
            for s in self._local_sessions + self._pool_sessions
            if self._matches_filter(s)
        ]
        sessions.extend(
            pending
            for pending_id, pending in self._pending_sessions.items()
            if pending_id not in discovered_by_id and self._matches_filter(pending)
        )

        sessions, coalesced_meta = self._coalesce_continuity_sessions(sessions)
        self._coalesced_by_rep_id = coalesced_meta

        if not sessions:
            while (row := self._listbox.get_first_child()) is not None:
                self._listbox.remove(row)
            self._rows_by_id.clear()
            self._subtitle.set_label("no sessions")
            self._scroller.set_child(self._empty)
            return

        if self._listbox.get_parent() is None:
            self._scroller.set_child(self._listbox)

        # Reuse the last status while the worker reads fresh evidence. Leave
        # an unknown response time at zero so sorting uses the current mtime.
        provider = getattr(self, "_working_ids_provider", None)
        working = provider() if provider is not None else None
        statuses: dict[str, SessionStatus] = {}
        for s in sessions:
            if getattr(s, "pending", False):
                # No file to tail yet. Working sorts the row to the top,
                # where the session the user just launched belongs.
                statuses[s.session_id] = SessionStatus(
                    state=STATE_WORKING, last_response_at=s.mtime
                )
            elif s.project.read_only:
                statuses[s.session_id] = SessionStatus(
                    state=STATE_IDLE, last_response_at=0.0
                )
            else:
                st = prior_status.get(s.session_id, SessionStatus(STATE_IDLE, 0.0))
                cinfo = coalesced_meta.get(s.session_id)
                statuses[s.session_id] = _driver_status(
                    s.session_id, st, cinfo, self._live_session_ids, working
                )

        # Sort by (state-priority, last_response_at desc) — see _STATE_SORT_RANK.
        sessions.sort(
            key=lambda s: (
                _STATE_SORT_RANK.get(statuses[s.session_id].state, 99),
                -(statuses[s.session_id].last_response_at or s.mtime),
            ),
        )

        n_remote = sum(1 for s in sessions if s.project.read_only)
        label = _pluralize(len(sessions), "session", "sessions")
        if n_remote:
            label += f" · {n_remote} remote"
        self._subtitle.set_label(label)

        # Insert rows; titles come from (1) the LLM cache if present, (2) the
        # first-user-message fallback resolved lazily, (3) live generation
        # via TitleGenerator filling in cache misses in the background.
        self._rows_by_id.clear()
        # The host chip is redundant when the filter already pins that host.
        ordered = []
        show_host_chips = not self._filter.startswith("host:")
        for s in sessions:
            cached = self._title_store.get(s.session_id)
            if cached:
                s.title = cached
                s.first_message_loaded = True
            cinfo = coalesced_meta.get(s.session_id)
            count = cinfo.model_count if cinfo else 0
            tooltip = cinfo.tooltip if cinfo else ""
            key = (s.session_id, s.path, s.mtime, s.size, s.project.cwd, s.project.origin,
                   s.project.read_only, getattr(s, "pending", False), show_host_chips,
                   count, tooltip)
            row = reusable.pop(key, None)
            status = statuses[s.session_id]
            if row is None:
                row = _SessionRow(
                    s, status,
                    on_delete=self._row_delete_one,
                    on_archive=self._row_archive_one,
                    on_confirm_changed=self._on_row_confirm_changed,
                    on_stop=lambda sess: self.emit("session-stop-requested", sess.session_id),
                    show_host_chip=show_host_chips,
                    provider=prior_providers.get(s.session_id),
                    continuity_model_count=count,
                    continuity_tooltip=tooltip,
                )
                row._render_key = key
            else:
                row.rebind(s, status)
            live = self._live_activity.get(s.session_id)
            if not live and cinfo is not None:
                for msid in cinfo.member_session_ids:
                    if msid in self._live_activity:
                        live = self._live_activity[msid]
                        break
            if statuses[s.session_id].external:
                live = statuses[s.session_id].external.caption(compact=True)
            row.set_live_activity(live or "")  # a row that is used again may still say something
            self._rows_by_id[s.session_id] = row
            if cinfo is not None:
                for msid in cinfo.member_session_ids:
                    self._rows_by_id.setdefault(msid, row)
            ordered.append(row)
            if s.session_id == self._confirming_id:
                row.reveal_confirm(animate=False)

        retained = set(ordered)
        child = self._listbox.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            if child not in retained:
                self._listbox.remove(child)
            child = following
        for index, row in enumerate(ordered):
            if self._listbox.get_row_at_index(index) == row:
                continue
            if row.get_parent() == self._listbox:
                self._listbox.remove(row)
            self._listbox.insert(row, index)

        # Resolve the chips (and statuses) now rather than up to
        # _STATUS_REFRESH_MS later. Queued as an idle so it lands after
        # _render has armed the scroll restore.
        GLib.idle_add(self._kick_status_tick)

        # Re-assert pending-question dots onto the freshly built rows.
        for sid in self._pending_q_ids:
            row = self._rows_by_id.get(sid)
            if row is not None:
                row.set_pending_question(True)

        # Selection logic. When preserve_selection is on, the outer caller
        # has already blocked row-selected — these selects are silent.
        if preserve_selection and prior_selected_id:
            target_row = self._rows_by_id.get(prior_selected_id)
            if target_row is not None:
                self._listbox.select_row(target_row)
        elif not preserve_selection and self._listbox.get_row_at_index(0):
            self._listbox.select_row(self._listbox.get_row_at_index(0))

        # Kick off the fallback-title pass + LLM generation in parallel.
        # LLM titles are a *bonus* over the first-message fallback. Skip them
        # for read-only pooled (remote) sessions: the fallback already titles
        # them, and titling-via-claude would (a) re-read the jsonl over the
        # slow CIFS mount and (b) spend tokens on another machine's history.
        # Pending rows have no file to read and must never queue an LLM
        # title call (that spawns a process against a nonexistent
        # transcript and can leave a sidecar ghost behind).
        self._resolve_titles_async(
            [s for s in sessions if not getattr(s, "pending", False)]
        )
        local_recent = [
            s
            for s in sessions
            if not s.project.read_only and not getattr(s, "pending", False)
        ]
        for s in local_recent[: self._TITLE_GEN_TOP_N]:
            if not self._title_store.get(s.session_id):
                self._title_gen.request(s)

    def _restore_scroll(self, _widget: Gtk.Widget, _clock: object) -> bool:
        """Put the sidebar back where it was, for the first few frames after a rebuild.

        A frame-clock callback rather than GLib.idle_add, and repeated rather
        than one-shot, because what moves the offset is an *animation*, not a
        single assignment: the focus lost with the old rows makes the viewport
        smooth-scroll to the top over ~20 frames. A restore that fires once
        either lands before that animation starts (and is overwritten) or
        after (and fights it), which is why a single idle only held in about
        half of the runs measured. Re-asserting the value on consecutive
        frames cancels the animation instead of racing it.

        Measured on GTK 4.22, 14 interleaved runs per arm of a rebuild that
        drops the focused row: no restore 0/14, single idle ~3/6, this 14/14.

        Getting the timing wrong lands at the wrong offset; it cannot crash.
        """
        value = self._pending_scroll
        if value is None or self._destroyed:
            self._pending_scroll = None
            self._scroll_tick = None
            return GLib.SOURCE_REMOVE

        # No manual clamp: Gtk.Adjustment.set_value already pins to
        # [lower, upper - page-size], so a rebuild that produced a shorter
        # list lands at its own bottom rather than refusing to move.
        self._scroller.get_vadjustment().set_value(value)

        self._scroll_frames -= 1
        if self._scroll_frames > 0:
            return GLib.SOURCE_CONTINUE
        self._pending_scroll = None
        # Release the handle on the way out. GTK unregisters a callback that
        # returns SOURCE_REMOVE, so _cancel_scroll_restore must never call
        # remove_tick_callback on this id afterwards — dropping it here is what
        # guarantees that, and it lets the next render register cleanly.
        self._scroll_tick = None
        return GLib.SOURCE_REMOVE

    def _resolve_titles_async(self, sessions: list[Session]) -> None:
        """Pre-LLM fallback: pull each session's first-user-message text out of
        the JSONL so rows show *something* before/instead of LLM titles.

        Runs on a BACKGROUND THREAD: pooled sessions usually live on a
        network mount where each open can take a second or more. Row label
        updates are marshalled back to the main thread via idle_add."""
        for s in sessions:  # opening a chat at the start reads its title before the row can show it
            row = self._rows_by_id.get(s.session_id)
            if row is not None and s.first_message_loaded and row._title.get_label() != row.session.display_title:
                row.refresh_title()
        pending = [s for s in sessions if not s.first_message_loaded and not self._title_store.get(s.session_id)]
        if not pending:
            return
        gen = self._reload_gen

        def worker() -> None:
            for s in pending:
                if gen != self._reload_gen:
                    return  # list rebuilt — abandon stale work
                try:
                    s.ensure_title()
                except Exception:
                    continue
                GLib.idle_add(self._apply_resolved_title, s.session_id, gen)

        threading.Thread(target=worker, name="helios-title-resolve", daemon=True).start()

    def _apply_resolved_title(self, session_id: str, gen: int) -> bool:
        if self._destroyed or gen != self._reload_gen:
            return False  # belongs to a list we've since rebuilt
        row = self._rows_by_id.get(session_id)
        if row is not None:
            row.refresh_title()
        return False

    def _on_title_generated(self, _gen, session_id: str, title: str) -> None:
        if self._destroyed:
            return
        row = self._rows_by_id.get(session_id)
        if row is None:
            return
        row.session.title = title
        row.session.first_message_loaded = True
        row.refresh_title()

    def set_pending_questions(self, session_ids) -> None:
        """Reconcile which rows show a 'needs you' pending-question dot.

        MainWindow passes the full set each time (derived from its question
        queue); we diff against the last set and repaint only what changed."""
        ids = {sid for sid in session_ids if sid}
        if ids == self._pending_q_ids:
            return
        changed = ids ^ self._pending_q_ids
        self._pending_q_ids = ids
        for sid in changed:
            row = self._rows_by_id.get(sid)
            if row is not None:
                row.set_pending_question(sid in ids)

    # ── Live status refresh ──────────────────────────────────────────

    def _tick_status(self) -> bool:
        if self._destroyed:
            return False  # drop the timer
        if self._refresh_mode == "paused":
            self._status_timer_id = 0
            return False
        # Also refresh ownership of the open conversation if a filter hides it.
        # Don't stack workers if the previous tick is still scanning.
        if self._status_tick_running:
            return True

        gen = self._reload_gen
        live = set(self._live_session_ids)
        # Provider evidence is re-derived here for every row on every tick and
        # is never memoized on the row: it is a fail-closed safety check, not a
        # one-shot answer to cache. session_providers remembers what a chat file
        # said and reads only what was added to it.
        #
        # Statuses stay LOCAL-only: pool rows are static archives on a slow
        # CIFS mount. Pool CHIPS keep a once-per-reload cadence tracked per row
        # (not globally per generation) — resolve_provider always stats the
        # transcript, so already-resolved pool rows are skipped until the next
        # reload(), while pool rows exposed later by a filter change or delayed
        # pool scan still resolve on the next tick.
        provider_rows = [
            (sid, row.session)
            for sid, row in self._rows_by_id.items()
            if sid != PENDING_STAGED_ID
            and sid == row.session.session_id
            and (
                not row.session.project.read_only
                or sid not in self._pool_resolved_providers
            )
        ]
        # Bound file reads even with thousands of chats. Always include
        # previous activity so completion clears on the very next tick.
        count = len(provider_rows)
        start = self._status_cursor % max(1, count)
        self._status_cursor = (start + 128) % max(1, count)
        batch = dict(provider_rows[start:start + 128])
        if start and len(batch) < 128:
            batch.update(provider_rows[:128 - len(batch)])
        local = {sid: sess for sid, sess in provider_rows if not sess.project.read_only}
        groups = dict(self._coalesced_by_rep_id)
        selected = self._listbox.get_selected_row()
        for sid, sess in local.items():
            row = self._rows_by_id[sid]
            if row is selected or row.status.external or sid in live:
                batch[sid] = sess
        db_path = getattr(self._work_store, "path", None)
        self._status_tick_running = True

        def worker() -> None:
            updates, providers, external = {}, {}, {}
            try:
                active = discover_active_session_ids(
                    extra=live,
                    db_path=db_path,
                    session_ids=tuple(sid for sid in batch if sid in local),
                    views_reader=self._views_reader,
                )
                for view in active.views.values():
                    if view.finished or view.pid == os.getpid():
                        continue
                    external[view.work_id] = view
                    if view.native_id in local:
                        batch[view.native_id] = local[view.native_id]
                for sid, group in groups.items():
                    if group.work_id in external and sid in local:
                        batch[sid] = local[sid]
                for sid, sess in batch.items():
                    try:
                        resolution = session_providers.resolve_provider(sid, sess.path)
                    except Exception:
                        resolution = session_providers.ProviderResolution()
                    providers[sid] = resolution
                    if sid not in local:
                        continue
                    status = status_for(sess, active, resolution=resolution)
                    group = groups.get(sid)
                    view = external.get(group.work_id) if group else None
                    if view and view.state == STATE_WORKING and view.native_id != sid:
                        member = next((m for m in group.member_sessions if m.session_id == view.native_id), None)
                        if member and not member.project.read_only:
                            owner = session_providers.resolve_provider(view.native_id, member.path)
                            if owner.known and owner.provider == view.provider:
                                status = SessionStatus(STATE_WORKING, status.last_response_at, view)
                    updates[sid] = status
                session_providers.save_evidence()
            except Exception as exc:
                _log.warning("Session status refresh failed: %s", exc)
            GLib.idle_add(self._apply_status_updates, gen, updates, providers, external)

        threading.Thread(
            target=worker, name="helios-status-tick", daemon=True
        ).start()
        return True  # keep the timer alive

    def _kick_status_tick(self) -> bool:
        """Resolve statuses + chips right after a rebuild instead of waiting
        out the timer. One-shot: _tick_status's own return value drives the
        repeating timer, not this idle."""
        if not self._destroyed and self._refresh_mode != "paused":
            self._tick_status()
        return False

    def _apply_status_updates(self, gen: int, updates: dict, providers: dict, external=None) -> bool:
        self._status_tick_running = False
        # List rebuilt while the worker ran → its statuses are stale.
        if self._destroyed or gen != self._reload_gen:
            return False
        provider = getattr(self, "_working_ids_provider", None)
        working = provider() if provider is not None else None
        groups = getattr(self, "_coalesced_by_rep_id", {})
        live = getattr(self, "_live_session_ids", set())
        if external is not None:
            self.emit("execution-views", external)
        for sid, status in updates.items():
            row = self._rows_by_id.get(sid)
            if row is None:
                continue
            status = _driver_status(sid, status, groups.get(sid), live, working)
            previous = row.status.external
            if row.status.state != status.state or status.external != previous:
                row.update_status(status)
            else:
                row.update_age(status)
            if status.external:
                row.set_live_activity(status.external.caption(compact=True))
            elif previous:
                row.set_live_activity(self._live_activity.get(sid, "") if status.state == STATE_WORKING else "")
        for sid, resolution in providers.items():
            row = self._rows_by_id.get(sid)
            if row is not None:
                if row.session.project.read_only:
                    self._pool_resolved_providers[sid] = resolution
                row.update_provider(resolution)
        return False  # one-shot idle callback

    def _on_row_selected(self, _box: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        # Suppressed entirely while in select mode — we use multi-select
        # there and don't want to switch the transcript view on each click.
        if self._select_mode:
            return
        if row is None:
            self.emit("session-selected", None)
            return
        s = getattr(row, "session", None)
        # The staged row is a placeholder for the fresh chat already on
        # screen, not a session: never emit it (MainWindow would try to
        # resume a provider id that does not exist).
        if s is not None and s.session_id == PENDING_STAGED_ID:
            return
        # Lazy title generation: when the user actually focuses an older
        # row, queue its title if uncached.
        if (
            s is not None
            and not s.project.read_only
            and not getattr(s, "pending", False)
            and not self._title_store.get(s.session_id)
        ):
            self._title_gen.request(s)
        if s is not None:
            self.emit("session-selected", s)

    # ── Select / delete mode ─────────────────────────────────────────

    def _on_select_mode_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._set_select_mode(btn.get_active())

    def _set_select_mode(self, on: bool) -> None:
        if on == self._select_mode:
            if self._select_btn.get_active() != on:
                self._select_btn.set_active(on)
            return
        self._select_mode = on
        self._select_btn.handler_block_by_func(self._on_select_mode_toggled)
        self._select_btn.set_active(on)
        self._select_btn.handler_unblock_by_func(self._on_select_mode_toggled)

        if on:
            self._listbox.unselect_all()
            self._listbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        else:
            self._listbox.unselect_all()
            self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            first = self._listbox.get_row_at_index(0)
            if first is not None:
                self._listbox.select_row(first)

        self._action_revealer.set_reveal_child(on)
        self._update_action_labels()

    def _select_all(self) -> None:
        if not self._select_mode:
            return
        i = 0
        while True:
            row = self._listbox.get_row_at_index(i)
            if row is None:
                break
            # Pool sessions are another machine's archive — never bulk-select
            # them for deletion from here. Pending rows have no file yet.
            s = getattr(row, "session", None)
            if (
                s is not None
                and not s.project.read_only
                and not getattr(s, "pending", False)
            ):
                self._listbox.select_row(row)
            i += 1

    def _on_selected_rows_changed(self, *_args) -> None:
        if not self._select_mode:
            return
        self._update_action_labels()

    def _deletable_selected_sessions(self) -> list[Session]:
        rows = self._listbox.get_selected_rows()
        sessions = [getattr(r, "session", None) for r in rows]
        return [
            s
            for s in sessions
            if s is not None
            and not s.project.read_only
            and not getattr(s, "pending", False)
        ]

    def _update_action_labels(self) -> None:
        n = len(self._deletable_selected_sessions()) if self._select_mode else 0
        for button, verb in ((self._archive_btn, "Archive"), (self._delete_btn, "Delete")):
            button.set_label(f"{verb} {n}" if n else verb)
            # set_label() turns this off again each time.
            button.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            button.set_sensitive(n > 0)

    def _confirm_archive(self) -> None:
        sessions = self._deletable_selected_sessions()
        if sessions:
            self._show_archive_dialog(sessions)

    def _confirm_delete(self) -> None:
        sessions = self._deletable_selected_sessions()
        if sessions:
            self._show_delete_dialog(sessions)

    def _row_delete_one(self, session: Session) -> None:
        """A row's inline Delete — already confirmed in place, so no dialog."""
        if session.project.read_only or getattr(session, "pending", False):
            return
        self._confirming_id = ""
        self._on_delete_response(None, "delete", [session])

    def _row_archive_one(self, session: Session) -> None:
        """A row's inline Archive: move the transcript out, never unlink it."""
        if session.project.read_only or getattr(session, "pending", False):
            return
        self._confirming_id = ""
        self._on_delete_response(None, "archive", [session])

    def _on_row_confirm_changed(self, row: "_SessionRow", shown: bool) -> None:
        sid = row.session.session_id
        # A row retired by a rebuild can still report (its leave timer); only
        # the row currently listed under that id owns the confirmation.
        if self._rows_by_id.get(sid) is not row:
            return
        if not shown:
            if self._confirming_id == sid:
                self._confirming_id = ""
            return
        previous = self._rows_by_id.get(self._confirming_id)
        self._confirming_id = sid
        if previous is not None and previous is not row:
            previous.collapse_confirm()

    def _on_list_pressed(self, _gesture, _n_press: int, x: float, y: float) -> None:
        row = self._rows_by_id.get(self._confirming_id)
        if row is None:
            return
        target = self._scroller.pick(x, y, Gtk.PickFlags.DEFAULT)
        if not row.owns_remove_control(target):
            row.collapse_confirm()

    def _show_delete_dialog(self, sessions: list[Session]) -> None:
        n = len(sessions)
        if n == 1:
            heading = "Delete this session?"
            title = sessions[0].display_title
            body = f"“{title[:80]}” will be moved to the trash."
            delete_label = "Delete"
        else:
            heading = f"Delete {n} sessions?"
            body = f"The files of {n} sessions will be moved to the trash."
            delete_label = f"Delete {n}"
        body += (
            "\n\nClaude's own app uses the same files, so Claude chats lose "
            "their history there too."
        )

        dlg = Adw.AlertDialog.new(heading, body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", delete_label)
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", self._on_delete_response, sessions)

        root = self.get_root()
        if root is None:
            return
        dlg.present(root)

    def _working_here(self, sessions: list[Session]) -> int:
        """How many of ``sessions`` are mid-turn in this window. Asks the
        drivers: a row's painted state can trail them by a status poll."""
        provider = getattr(self, "_working_ids_provider", None)
        working = provider() if provider is not None else set()
        count = 0
        for session in sessions:
            group = self._coalesced_by_rep_id.get(session.session_id)
            ids = group.member_session_ids if group else (session.session_id,)
            count += not working.isdisjoint(ids)
        return count

    def _show_archive_dialog(self, sessions: list[Session]) -> None:
        """Archive deletes nothing, but Helios has no unarchive action and
        Select all also picks up chats that are mid-turn, so it still asks."""
        n = len(sessions)
        where = _archive_location()
        if n == 1:
            heading = "Archive this session?"
            body = (
                f"“{sessions[0].display_title[:80]}” will leave the sidebar. Its "
                f"transcript is kept in {where}."
            )
        else:
            heading = f"Archive {n} sessions?"
            body = (
                "They will leave the sidebar. Their transcripts are kept in "
                f"{where}."
            )
        working = self._working_here(sessions)
        if working:
            subject = "It is" if n == 1 else f"{working} {'is' if working == 1 else 'are'}"
            body += f"\n\n{subject} still working and will be stopped."

        dlg = Adw.AlertDialog.new(heading, body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("archive", "Archive" if n == 1 else f"Archive {n}")
        dlg.set_response_appearance("archive", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("cancel" if working else "archive")
        dlg.set_close_response("cancel")
        dlg.connect("response", self._on_delete_response, sessions)

        root = self.get_root()
        if root is None:
            return
        dlg.present(root)

    # The driver's SIGTERM/SIGKILL stop escalation finishes 1.6 s after the
    # removal; recheck once it is certainly over.
    _REMOVED_RECHECK_MS = 3000

    def _schedule_removed_recheck(self) -> None:
        """Once the stopped process has surely exited, clear any transcript it
        rewrote after removal — from disk too, not only the list — so no
        other reload has to be the one that notices."""
        if self._removed_recheck_id:
            GLib.source_remove(self._removed_recheck_id)
        self._removed_recheck_id = GLib.timeout_add(
            self._REMOVED_RECHECK_MS, self._recheck_removed_sessions
        )

    def _recheck_removed_sessions(self) -> bool:
        self._removed_recheck_id = 0
        if self._destroyed:
            return False
        if any(
            s.session_id in self._removed_sessions and s.path.exists()
            for s in discover_local_sessions()
        ):
            self.reload(preserve_selection=True, rescan_pool=False)
        # From here on a file that returns was put back by the user.
        self._removed_sessions.clear()
        return False

    def _on_delete_response(self, _dlg, response: str, sessions: list[Session]) -> None:
        """Remove ``sessions``: response "delete" moves the transcripts to
        the trash, "archive" into the session archive; anything else is a
        cancel."""
        if response not in ("delete", "archive"):
            return
        archive = response == "archive"
        # A `claude` process Helios does not own (Claude's app, a terminal) keeps
        # appending to its transcript, so removing it only resurrects the row
        # as "Session <id>" on the next write. Refuse those; Helios-owned
        # drivers are stopped through sessions-deleting first.
        coalesced_map = getattr(self, "_coalesced_by_rep_id", None)
        if isinstance(coalesced_map, dict) and coalesced_map:
            expanded: list[Session] = []
            seen_sids: set[str] = set()
            local_by_id = {
                ls.session_id: ls for ls in getattr(self, "_local_sessions", ())
            }
            for item in sessions:
                cinfo = coalesced_map.get(item.session_id)
                if cinfo is None:
                    if item.session_id not in seen_sids:
                        seen_sids.add(item.session_id)
                        expanded.append(item)
                    continue
                exclusive_ids: set[str] | None = None
                store = getattr(self, "_work_store", None)
                close_after = False
                if store is None:
                    db_path = work_store.default_work_db_path()
                    if db_path is not None and db_path.exists():
                        try:
                            store = work_store.WorkStore(db_path)
                            close_after = True
                        except Exception:
                            store = None
                if store is not None:
                    try:
                        exclusive_ids = {
                            nid
                            for _prov, nid in store.exclusive_native_sessions_for_work(
                                cinfo.work_id
                            )
                        }
                    except Exception:
                        exclusive_ids = None
                    finally:
                        if close_after:
                            try:
                                store.close()
                            except Exception:
                                pass
                for msid in cinfo.member_session_ids:
                    if exclusive_ids is not None and msid not in exclusive_ids:
                        continue
                    cand = local_by_id.get(msid)
                    if cand is None:
                        for ms in cinfo.member_sessions:
                            if ms.session_id == msid:
                                cand = ms
                                break
                    if cand is not None and cand.session_id not in seen_sids:
                        seen_sids.add(cand.session_id)
                        expanded.append(cand)
            sessions = expanded
        selected = self._listbox.get_selected_row()
        viewed_id = getattr(getattr(selected, "session", None), "session_id", "")
        observed = discover_active_session_ids()
        external = observed - self._live_session_ids
        external.update(v.native_id for v in getattr(observed, "views", {}).values()
                        if not v.finished and v.pid != os.getpid())
        held = [s for s in sessions if s.session_id in external]
        sessions = [s for s in sessions if s.session_id not in external]
        self.emit("sessions-deleting", [s.session_id for s in sessions])
        deleted_ids: list[str] = []
        failed = ""
        for s in sessions:
            if archive:
                # Moves the auxiliary directory along with the transcript.
                try:
                    session_archiver.archive_session(s)
                    deleted_ids.append(s.session_id)
                except OSError as e:
                    failed = str(e)
                    _log.warning("failed to archive %s: %s", s.path, e)
                continue
            try:
                delete_session_files(s)
                deleted_ids.append(s.session_id)
            except OSError as e:
                failed = str(e)
                _log.warning("failed to delete %s: %s", s.path, e)
        how = REMOVED_BY_ARCHIVE if archive else REMOVED_BY_DELETE
        for session_id in deleted_ids:
            self._removed_sessions[session_id] = how
        if deleted_ids:
            self._schedule_removed_recheck()
        if archive:
            # archive_session already forgot each provider mapping.
            self.emit("sessions-archived", deleted_ids)
        else:
            self.emit("sessions-deleted", deleted_ids)
            # MainWindow's synchronous handler still needs the provider mapping
            # to remove the matching conversation-scoped execution record.
            # Forget it only after observers have handled the deletion.
            for session_id in deleted_ids:
                session_providers.forget(session_id)
        self._set_select_mode(False)
        # Re-discover from disk (cheap, local only). discover_local_sessions
        # builds fresh Project objects, so no stale per-Project caches survive.
        # Only move to the newest row when the viewed chat itself was deleted;
        # otherwise auto-selecting re-points the open chat and its model.
        self.reload(
            preserve_selection=viewed_id not in deleted_ids,
            rescan_pool=False,
        )
        root = self.get_root()
        notices = []
        if held:
            n = len(held)
            notices.append((
                "Still open in another app",
                f"{n} session{'s are' if n != 1 else ' is'} open in another app, "
                "such as Claude or a terminal, and "
                f"{'were' if n != 1 else 'was'} left alone. Close "
                f"{'them' if n != 1 else 'it'} there first.",
            ))
        if failed:
            n = len(sessions) - len(deleted_ids)
            notices.append((
                f"Could not {'archive' if archive else 'delete'} "
                f"{n} session{'s' if n != 1 else ''}",
                f"{'They stay' if n != 1 else 'It stays'} in the list. {failed}",
            ))
        for heading, body in notices if root is not None else ():
            dlg = Adw.AlertDialog.new(heading, body)
            dlg.add_response("ok", "OK")
            dlg.present(root)


_DOT_STATE_CLASS = {
    STATE_WORKING: "helios-status-working",
    STATE_READY: "helios-status-ready",
    STATE_AWAITING: "helios-status-awaiting",
    STATE_ERRORED: "helios-status-errored",
    STATE_IDLE: "helios-status-idle",
}

# A background session that asked YOU a question — surfaced as a distinct dot
# instead of a surprise modal. Overrides the disk-derived state while pending.
_QUESTION_DOT_CLASS = "helios-status-question"

# What is in motion or wants you pulses: how many seconds, and how far it fades. The ring
# of a question stays easier to see, because only its shape tells it from "awaiting".
_DOT_PULSE = {
    "helios-status-working": (1.8, 0.45),
    "helios-status-awaiting": (2.2, 0.45),
    "helios-status-errored": (2.2, 0.45),
    _QUESTION_DOT_CLASS: (2.2, 0.6),
}

# Every state class a dot can carry — used to clear stale classes before
# applying the current one on a live update.
_ALL_DOT_CLASSES = tuple(_DOT_STATE_CLASS.values()) + (_QUESTION_DOT_CLASS, "helios-status-waiting")

# Worded to match the dot colours: green says "complete" for BOTH ready and
# idle, which differ only in whether a process is still loaded behind it.
_DOT_TOOLTIP = {
    STATE_WORKING: "Working — this session is running a turn right now",
    STATE_READY: "Complete — the last turn finished; the session is still open and waiting for your next message",
    STATE_AWAITING: "Stuck — the last message has no reply and nothing is running",
    STATE_ERRORED: "Errored — the last action returned an error",
    STATE_IDLE: "Complete — the last turn finished cleanly (nothing running)",
}


class _SessionRow(Gtk.ListBoxRow):
    # A pointer that wanders off an open Archive/Delete pair folds it back
    # after this long; coming back inside cancels the fold.
    _CONFIRM_LEAVE_MS = 1500

    def __init__(
        self,
        session: Session,
        status,
        on_delete,
        on_stop=None,
        *,
        on_archive=None,
        on_confirm_changed=None,
        show_host_chip: bool = True,
        provider=None,
        continuity_model_count: int = 0,
        continuity_tooltip: str = "",
    ) -> None:
        super().__init__()
        self.session = session
        self.status = status
        self.provider_resolution = provider
        self._pending_question = False  # a queued question is waiting on the user
        self._on_delete = on_delete  # callback (session: Session) -> None, confirmed
        self._on_archive = on_archive  # callback (session: Session) -> None, confirmed
        self._on_confirm_changed = on_confirm_changed  # (row, shown: bool) -> None
        self._on_stop = on_stop      # callback (session: Session) -> None
        self._remove_box: Gtk.Box | None = None
        self._confirming = False
        self._removing = False
        self._leave_source = 0
        self.add_css_class("helios-session-row")
        ro = session.project.read_only
        if ro:
            self.add_css_class("helios-session-row-remote")

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.set_margin_top(8)
        outer.set_margin_bottom(8)
        outer.set_margin_start(12)
        outer.set_margin_end(12)

        # Status dot on the left. Kept as an attribute so the periodic
        # refresh can recolor it in place without rebuilding the row.
        dot = Gtk.Box()
        dot.set_size_request(8, 8)
        dot.add_css_class("helios-status-dot")
        dot.set_valign(Gtk.Align.CENTER)
        dot.set_halign(Gtk.Align.CENTER)
        self._dot = dot
        self._apply_dot()
        outer.append(dot)

        # Text column.
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_hexpand(True)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._title = Gtk.Label(label=session.display_title, xalign=0)
        self._title.set_ellipsize(3)
        self._title.add_css_class("body")
        self._title.set_hexpand(True)
        title_row.append(self._title)

        # Provider chip: which backend produced this session (GPT vs Claude).
        # Resolved off the GTK thread by SessionList._tick_status; None here
        # renders as "…" rather than asserting an unestablished owner.
        if continuity_model_count > 1:
            legs_chip = _chip(
                f"{continuity_model_count} models",
                tooltip=continuity_tooltip or "Multi-model conversation",
            )
            legs_chip.add_css_class("helios-session-legs-chip")
            title_row.append(legs_chip)
        self._provider_lbl = _provider_chip(provider)
        title_row.append(self._provider_lbl)

        # Host chip for pool rows (another machine's archive, read-only) — which
        # host it came from. The local-cwd/worktree chip is intentionally not
        # shown by design: the full cwd is on the row tooltip + the filter.
        if ro and show_host_chip:
            title_row.append(_chip(session.project.origin, icon="network-server-symbolic",
                                   tooltip=f"Session from {session.project.origin} (shared pool) — view only"))
        box.append(title_row)

        sub = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        when_ts = status.last_response_at or session.mtime
        when = Gtk.Label(label=_humanize_age(when_ts), xalign=0)
        when.add_css_class("caption")
        when.add_css_class("dim-label")
        when.set_hexpand(True)
        when.set_halign(Gtk.Align.START)
        self._when = when
        sub.append(when)

        # What this session is doing RIGHT NOW. Empty (and invisible) unless a
        # driver pushes activity for it — which, for the visible session, the
        # activity strip above the composer already covers. Its whole reason
        # for existing is the background case: before this, a session
        # running in another chat rendered as one 8px dot, and there was no
        # way to tell a busy one from a wedged one without switching to it.
        activity = Gtk.Label(label="", xalign=0)
        activity.add_css_class("caption")
        activity.add_css_class("dim-label")
        activity.set_ellipsize(3)
        activity.set_visible(False)
        activity.set_halign(Gtk.Align.START)
        self._activity = activity
        sub.append(activity)

        size = Gtk.Label(label=_humanize_size(session.size), xalign=0)
        size.add_css_class("caption")
        size.add_css_class("dim-label")
        size.add_css_class("helios-size-label")
        size.set_halign(Gtk.Align.END)
        sub.append(size)

        box.append(sub)
        outer.append(box)

        # No inline stop control: the composer's Stop button is the one place a
        # turn is stopped. Background sessions keep the capability on the
        # row's right-click menu, where it costs no visual weight.

        # Inline delete button — dim by default, brightens on row hover (CSS).
        # Hidden for pool rows: deleting would silently unlink another
        # machine's archive copy over CIFS. Hidden for pending rows too:
        # there is no transcript file to delete yet.
        if not ro and not getattr(session, "pending", False):
            outer.append(self._build_remove_controls())

        # The whole row folds up once a removal is confirmed, so it leaves the
        # list smoothly instead of vanishing on the next rebuild.
        self._body = Gtk.Revealer()
        self._body.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self._body.set_transition_duration(BASE_MS)
        self._body.set_reveal_child(True)
        self._body.set_child(outer)
        self.set_child(self._body)
        self._refresh_identity_tooltip()

        # Right-click also offers delete — via a plain popover button (direct
        # callback), NOT a Gio.Menu model, for routing reliability.
        if not ro and not getattr(session, "pending", False):
            right_click = Gtk.GestureClick()
            right_click.set_button(3)  # BUTTON_SECONDARY
            right_click.connect("pressed", weak_callback(self, _SessionRow._on_right_click))
            self.add_controller(right_click)

    # ── Inline Archive / Delete confirmation ─────────────────────────
    #
    # No modal: the trash icon morphs, in place, into a red Delete button
    # while Archive slides in from the right beside it — swipe-to-delete,
    # driven by a click. Escape, a press elsewhere in the list, or the pointer
    # leaving the row folds it back.

    def _build_remove_controls(self) -> Gtk.Box:
        trash = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        trash.add_css_class("flat")
        trash.add_css_class("helios-row-delete")
        trash.set_valign(Gtk.Align.CENTER)
        trash.set_tooltip_text("Delete or archive session")
        trash.connect("clicked", weak_callback(self, lambda row, *_: row.reveal_confirm()))

        delete = Gtk.Button.new_with_label("Delete")
        delete.add_css_class("destructive-action")
        delete.add_css_class("helios-row-confirm")
        delete.set_valign(Gtk.Align.CENTER)
        delete.set_tooltip_text("Move this transcript to the trash")
        delete.connect("clicked", weak_callback(self, lambda row, *_: row._confirm_removal(row._on_delete)))

        archive = Gtk.Button.new_with_label("Archive")
        archive.add_css_class("helios-row-confirm")
        archive.add_css_class("helios-row-archive")
        archive.set_valign(Gtk.Align.CENTER)
        archive.set_margin_end(6)
        archive.set_tooltip_text("Move the transcript to ~/.helios/session-archive")
        archive.connect("clicked", weak_callback(self, lambda row, *_: row._confirm_removal(row._on_archive)))
        self._archive_btn = archive

        # Archive grows in from zero width; the stack interpolates its width
        # as the icon crossfades into the wider Delete button, so the row's
        # text column shrinks smoothly rather than jumping.
        self._archive_revealer = Gtk.Revealer()
        self._archive_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_LEFT)
        self._archive_revealer.set_child(archive)

        self._remove_stack = Gtk.Stack()
        self._remove_stack.set_hhomogeneous(False)
        self._remove_stack.set_interpolate_size(True)
        self._remove_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._remove_stack.add_named(trash, "trash")
        self._remove_stack.add_named(delete, "confirm")
        self._remove_stack.set_visible_child_name("trash")
        self._set_confirm_duration(BASE_MS)

        # One child of the row's spaced box, so the collapsed revealer adds no
        # gap beside the trash icon at rest.
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        box.set_valign(Gtk.Align.CENTER)
        box.append(self._archive_revealer)
        box.append(self._remove_stack)
        self._remove_box = box

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", weak_callback(self, _SessionRow._on_confirm_key))
        self.add_controller(keys)
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", weak_callback(self, lambda row, *_: row._cancel_leave_fold()))
        motion.connect("leave", weak_callback(self, lambda row, *_: row._arm_leave_fold()))
        self.add_controller(motion)
        return box

    def _set_confirm_duration(self, ms: int) -> None:
        self._archive_revealer.set_transition_duration(ms)
        self._remove_stack.set_transition_duration(ms)

    @property
    def confirming(self) -> bool:
        return self._confirming

    def owns_remove_control(self, widget) -> bool:
        box = self._remove_box
        return box is not None and widget is not None and (
            widget is box or widget.is_ancestor(box)
        )

    def _focus_in_remove_controls(self) -> bool:
        root = self.get_root()
        return root is not None and self.owns_remove_control(root.get_focus())

    def reveal_confirm(self, *, animate: bool = True) -> None:
        if self._remove_box is None or self._confirming or self._removing:
            return
        # The trash button is about to leave the stack; if it held focus, GTK
        # would otherwise hand focus to the list top and scroll there.
        refocus = self._focus_in_remove_controls()
        self._confirming = True
        self.add_css_class("helios-row-confirming")
        self._set_confirm_duration(BASE_MS if animate else 0)
        self._remove_stack.set_visible_child_name("confirm")
        self._archive_revealer.set_reveal_child(True)
        self._set_confirm_duration(BASE_MS)
        if refocus:
            # Archive, not Delete: Enter on a fresh reveal is the reversible one.
            self._archive_btn.grab_focus()
        if self._on_confirm_changed is not None:
            self._on_confirm_changed(self, True)

    def collapse_confirm(self) -> None:
        if not self._confirming or self._removing:
            return
        self._cancel_leave_fold()
        refocus = self._focus_in_remove_controls()
        self._confirming = False
        self.remove_css_class("helios-row-confirming")
        self._remove_stack.set_visible_child_name("trash")
        self._archive_revealer.set_reveal_child(False)
        if refocus:
            self.grab_focus()
        if self._on_confirm_changed is not None:
            self._on_confirm_changed(self, False)

    def _on_confirm_key(self, _ctl, keyval: int, _keycode: int, _state) -> bool:
        if keyval == Gdk.KEY_Escape and self._confirming:
            self.collapse_confirm()
            return True
        return False

    def _arm_leave_fold(self) -> None:
        if not self._confirming or self._leave_source:
            return
        self._leave_source = GLib.timeout_add(self._CONFIRM_LEAVE_MS, self._leave_fold)

    def _cancel_leave_fold(self) -> None:
        if self._leave_source:
            GLib.source_remove(self._leave_source)
            self._leave_source = 0

    def _leave_fold(self) -> bool:
        self._leave_source = 0
        if self.get_parent() is not None:  # a rebuild may have retired this row
            self.collapse_confirm()
        return False

    def _confirm_removal(self, action) -> None:
        """Fold the row away, then run the confirmed ``action`` exactly once."""
        if action is None or self._removing:
            return
        self._removing = True
        self._cancel_leave_fold()
        self.set_can_target(False)  # no second click while it folds
        self.add_css_class("helios-row-removing")
        fired = False
        session = self.session

        def _run(*_args) -> bool:
            nonlocal fired
            if not fired:
                fired = True
                action(session)
            return False

        def _on_revealed(revealer, _pspec) -> None:
            if not revealer.get_child_revealed():
                _run()

        self._body.connect("notify::child-revealed", _on_revealed)
        self._body.set_reveal_child(False)
        # Backstop: an unmapped row, or animations off, may never notify.
        GLib.timeout_add(BASE_MS + 200, _run)

    def set_live_activity(self, text: str) -> None:
        """Show (or clear) the one-line "doing X now" caption on this row."""

        text = text.strip()
        if text == self._activity.get_text():
            return
        self._activity.set_text(text)
        self._activity.set_visible(bool(text))
        # The age caption expands to fill the row; hand that job to the
        # activity line while it is showing so both stay on one line.
        self._when.set_hexpand(not text)
        self._activity.set_hexpand(bool(text))

    def _on_right_click(self, gesture: Gtk.GestureClick, _n_press: int, x: float, y: float) -> None:
        # Select this row so it's clear which session the menu acts on.
        listbox = self.get_parent()
        if isinstance(listbox, Gtk.ListBox):
            if listbox.get_selection_mode() == Gtk.SelectionMode.SINGLE:
                listbox.select_row(self)

        popover = Gtk.Popover()
        popover.set_parent(self)
        popover.set_has_arrow(False)
        # Unparent on close so repeated right-clicks don't leak detached popovers.
        popover.connect("closed", lambda p: p.unparent())
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)

        def _item(label: str, handler, *css: str) -> Gtk.Button:
            b = Gtk.Button.new_with_label(label)
            b.add_css_class("flat")
            for c in css:
                b.add_css_class(c)
            child = b.get_child()
            if isinstance(child, Gtk.Label):
                child.set_xalign(0.0)

            def _run(*_a):
                popover.popdown()
                handler()

            b.connect("clicked", _run)
            return b

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        # Only offered while the session actually has a live process. This menu
        # is rebuilt on every right-click, so `self.status` is whatever
        # `update_status()` last wrote — the item cannot go stale.
        #
        # The read-only term is redundant today: the right-click gesture is only
        # installed for `not ro` rows, so a pool row never opens this popover at
        # all. It is repeated here on purpose. Read-only enforcement for pooled
        # rows is a real boundary (they are another machine's archives), and the
        # guard that enforces it should be visible at the site that needs it
        # rather than inferred from a controller installed 30 lines away.
        if (
            self._on_stop is not None
            and not self.session.project.read_only
            and not self.status.external
            and self.status.state in (STATE_WORKING, STATE_READY)
        ):
            box.append(_item("Stop session", lambda: self._on_stop(self.session)))
            box.append(Gtk.Separator())
        box.append(_item("Rename…", self._show_rename_dialog))
        box.append(_item("Copy title", lambda: self._copy(self.session.display_title)))
        box.append(_item("Copy folder path", lambda: self._copy(self.session.project.cwd)))
        box.append(_item("Copy session ID", lambda: self._copy(self.session.session_id)))
        box.append(Gtk.Separator())
        box.append(_item("Delete session…", self.reveal_confirm, "destructive-action"))
        popover.set_child(box)
        popover.popup()

    def _copy(self, value: str) -> None:
        # Never clobber the clipboard with an empty string.
        if value:
            self.get_clipboard().set(value)

    def _show_rename_dialog(self) -> None:
        root = self.get_root()
        if root is None:
            return
        dlg = Adw.AlertDialog.new(
            "Rename session", "Give this conversation a custom title."
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("save", "Save")
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")
        dlg.set_close_response("cancel")
        entry = Gtk.Entry()
        entry.set_text(self.session.display_title)
        entry.set_activates_default(True)
        dlg.set_extra_child(entry)
        dlg.connect("response", self._on_rename_response, entry)
        dlg.present(root)

    def _on_rename_response(self, _dlg, response: str, entry: Gtk.Entry) -> None:
        if response != "save":
            return
        new_title = entry.get_text().strip()
        if not new_title:
            return
        # Persisting to the TitleStore also pins it: TitleGenerator.request()
        # early-returns when a title is already set, so it survives regeneration.
        title_store().set(self.session.session_id, new_title)
        self.session.title = new_title
        self.refresh_title()

    def rebind(self, session: Session, status: SessionStatus) -> None:
        """Reuse presentation only. Callbacks and provider checks use the fresh session."""
        if not session.title and self.session.first_message_loaded:
            session.title = self.session.title
            session.first_message_loaded = True
        self.session = session
        if self._title.get_label() != session.display_title:
            self.refresh_title()
        self.set_pending_question(False)
        if self.status.state == status.state and self.status.external == status.external:
            self.update_age(status)
        else:
            self.update_status(status)

    def refresh_title(self) -> None:
        self._title.set_label(self.session.display_title)
        self._refresh_identity_tooltip()

    def _refresh_identity_tooltip(self) -> None:
        """Keep both hidden identity cues available after ellipsizing/rename."""
        title = self.session.display_title.strip()
        cwd = self.session.project.cwd.strip()
        self.set_tooltip_text("\n".join(part for part in (title, cwd) if part))

    def _apply_dot(self) -> None:
        """Paint the status dot. A pending question overrides the disk-derived
        state, since 'this session needs your answer' outranks working/idle."""
        for cls in _ALL_DOT_CLASSES:
            self._dot.remove_css_class(cls)
        view = self.status.external
        if self._pending_question or (view and view.question):
            self._dot.add_css_class(_QUESTION_DOT_CLASS)
            self._dot.set_tooltip_text(
                "Waiting for your answer — this session asked you a question"
            )
        elif view and view.waiting:
            self._dot.add_css_class("helios-status-waiting")
            self._dot.set_tooltip_text("Waiting for progress · the turn is still open")
        else:
            self._dot.add_css_class(
                _DOT_STATE_CLASS.get(self.status.state, "helios-status-idle")
            )
            self._dot.set_tooltip_text(
                _DOT_TOOLTIP.get(self.status.state, self.status.state)
            )
        if how := next((how for cls, how in _DOT_PULSE.items() if self._dot.has_css_class(cls)), None):
            pulse(self._dot, *how)
        else:
            still(self._dot)

    def set_pending_question(self, on: bool) -> None:
        if self._pending_question == on:
            return
        self._pending_question = on
        self._apply_dot()

    def update_status(self, status) -> None:
        """Recolor the status dot + refresh the age label in place, without
        rebuilding the row (so selection, scroll position, and focus are
        untouched). Called by the periodic refresh tick."""
        self.status = status
        self._apply_dot()
        self.update_age(status)

    def update_provider(self, resolution) -> None:
        """Repaint the backend chip from a FRESH resolution.

        Never memoized on the row: re-deriving evidence every tick is the
        safety property. A transcript that gains a conflicting sessionId must
        be able to flip this chip from Claude back to Conflict, and a row that
        kept its first answer could not.
        """
        if self.provider_resolution != resolution:
            self.provider_resolution = resolution
            _style_provider_chip(self._provider_lbl, resolution)

    def update_age(self, status) -> None:
        """Store the latest status and refresh just the age label — used when
        the state is unchanged but we still want "2 minutes ago" to advance."""
        self.status = status
        when_ts = status.last_response_at or self.session.mtime
        age = _humanize_age(when_ts)
        if age != self._when.get_label():
            self._when.set_label(age)


def _chip(text: str, *, icon: str = "", tooltip: str = "") -> Gtk.Widget:
    """Small metadata pill rendered after a row title."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
    box.add_css_class("helios-chip")
    box.set_valign(Gtk.Align.CENTER)
    if icon:
        img = Gtk.Image.new_from_icon_name(icon)
        img.set_pixel_size(10)
        box.append(img)
    lbl = Gtk.Label(label=text)
    lbl.add_css_class("caption")
    lbl.set_ellipsize(3)
    lbl.set_max_width_chars(22)
    box.append(lbl)
    if tooltip:
        box.set_tooltip_text(tooltip)
    return box


_PROVIDER_CSS = (
    "helios-provider-gpt",
    "helios-provider-openrouter",
    "helios-provider-claude",
    "helios-provider-conflict",
    "helios-provider-unknown",
)


def _style_provider_chip(lbl: Gtk.Label, resolution) -> None:
    label, css_class, tooltip = session_providers.chip_style(resolution)
    for cls in _PROVIDER_CSS:
        lbl.remove_css_class(cls)
    lbl.set_label(label)
    lbl.add_css_class(css_class)
    lbl.set_tooltip_text(tooltip)


def _provider_chip(resolution) -> Gtk.Label:
    """Compact backend badge. The resolution is supplied by the caller — this
    function performs no I/O; see SessionList._tick_status."""
    lbl = Gtk.Label()
    lbl.add_css_class("caption")
    lbl.add_css_class("helios-provider-chip")
    lbl.set_valign(Gtk.Align.CENTER)
    _style_provider_chip(lbl, resolution)
    return lbl


def _humanize_age(ts: float) -> str:
    if not ts:
        return ""
    now = datetime.now(timezone.utc).timestamp()
    delta = now - ts
    if delta < 60:
        return "just now"
    if delta < 3600:
        m = int(delta / 60)
        return f"{m} minute{'s' if m != 1 else ''} ago"
    if delta < 86400:
        h = int(delta / 3600)
        return f"{h} hour{'s' if h != 1 else ''} ago"
    if delta < 86400 * 30:
        d = int(delta / 86400)
        return f"{d} day{'s' if d != 1 else ''} ago"
    date = datetime.fromtimestamp(ts)
    return f"{date:%b} {date.day}, {date:%Y}"


def _humanize_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.1f} GB"


def _pluralize(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"
