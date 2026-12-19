"""Right-hand workspace pane layout, lazy hydration & desktop notification lifecycle mixin.

Split out of ``main_window.py`` to keep MainWindow focused and maintainable.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from helios.backend import execution_plan, model_catalog, notifications
from helios.backend.ui_state import RIGHT_PANE_TAB_KEY, RIGHT_PANE_WIDTH_KEY
from helios.log import get_logger

_log = get_logger("window")

_RIGHT_PANE_DEFAULT_WIDTH = 360
_RIGHT_PANE_MIN_WIDTH = 280
_RIGHT_PANE_MAX_WIDTH = 720
_MAIN_MIN_WIDTH = 360

_WORKSPACE_TABS: tuple[tuple[str, str, str], ...] = (
    ("changes", "Changes", "Review git diff, comment, and commit"),
    ("terminal", "Terminal", "Run commands in the current project"),
    ("background", "Background", "Monitor and stop background tasks"),
)

_STEP_ICONS = {
    execution_plan.STEP_COMPLETED: ("✓", "success"),
    execution_plan.STEP_IN_PROGRESS: ("●", "accent"),
    execution_plan.STEP_BLOCKED: ("⊘", "error"),
    execution_plan.STEP_INTERRUPTED: ("⏸", "warning"),
    execution_plan.STEP_DROPPED: ("–", "dim-label"),
}


class WindowWorkspaceMixin:
    """Resizable 3-tab right workspace drawer, on-demand dialogs & notification ledger."""

    # --- right workspace segmented switcher & resizable layout ---

    @staticmethod
    def _clamp_right_pane_width(width: int) -> int:
        try:
            value = int(width)
        except (TypeError, ValueError):
            value = _RIGHT_PANE_DEFAULT_WIDTH
        return max(_RIGHT_PANE_MIN_WIDTH, min(_RIGHT_PANE_MAX_WIDTH, value))

    def _build_workspace_switcher(self, active_tab: str) -> Gtk.Box:
        """Build the 3-segment switcher (Changes · Terminal · Background)."""
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        bar.add_css_class("linked")
        bar.add_css_class("helios-workspace-switcher")
        bar.set_homogeneous(True)
        bar.set_margin_top(8)
        bar.set_margin_bottom(4)
        bar.set_margin_start(8)
        bar.set_margin_end(8)

        self._right_tab_buttons: dict[str, Gtk.ToggleButton] = {}
        first_btn: Gtk.ToggleButton | None = None
        for page_id, label, tip in _WORKSPACE_TABS:
            btn = Gtk.ToggleButton(label=label)
            btn.set_tooltip_text(tip)
            btn.update_property([Gtk.AccessibleProperty.LABEL], [f"{label} workspace tab"])
            if first_btn is None:
                first_btn = btn
            else:
                btn.set_group(first_btn)
            if page_id == active_tab:
                btn.set_active(True)
            btn.connect("toggled", self._on_workspace_tab_toggled, page_id)
            bar.append(btn)
            self._right_tab_buttons[page_id] = btn
        return bar

    def _on_workspace_tab_toggled(self, btn: Gtk.ToggleButton, page_id: str) -> None:
        if not btn.get_active() or getattr(self, "_destroyed", False):
            return
        stack = getattr(self, "_right_stack", None)
        if stack is not None and stack.get_visible_child_name() != page_id:
            stack.set_visible_child_name(page_id)

    def _apply_workspace_paned_width(self) -> bool:
        """Restore the persisted right-pane pixel width on the resizable paned."""
        if getattr(self, "_destroyed", False) or getattr(self, "_compact_layout", False):
            self._workspace_width_pending = False
            return False
        paned = getattr(self, "_workspace_paned", None)
        right_box = getattr(self, "_right_box", None)
        if paned is None or right_box is None or not right_box.get_visible():
            self._workspace_width_pending = False
            return False
        total = paned.get_width()
        if total <= 0:
            self._workspace_width_pending = True
            return False
        saved = self._clamp_right_pane_width(
            getattr(self, "_right_pane_width", _RIGHT_PANE_DEFAULT_WIDTH)
        )
        max_right = max(_RIGHT_PANE_MIN_WIDTH, total - _MAIN_MIN_WIDTH)
        target = min(saved, max_right)
        paned.set_position(max(0, total - target))
        self._workspace_width_pending = False
        return False

    def _on_workspace_paned_layout_ready(self, *_args) -> None:
        if getattr(self, "_workspace_width_pending", False):
            self._apply_workspace_paned_width()

    def _capture_right_pane_width(self) -> int | None:
        """Read and persist the user's dragged width before hiding or closing."""
        if getattr(self, "_compact_layout", False):
            return None
        paned = getattr(self, "_workspace_paned", None)
        right_box = getattr(self, "_right_box", None)
        if paned is None or right_box is None or not right_box.get_visible():
            return None
        width = right_box.get_width()
        if width <= 0:
            total = paned.get_width()
            pos = paned.get_position()
            if total > 0 and pos > 0:
                width = total - pos
        if width < _RIGHT_PANE_MIN_WIDTH:
            return None
        clamped = self._clamp_right_pane_width(width)
        self._right_pane_width = clamped
        ui = getattr(self, "_ui_state", None)
        if ui is not None:
            ui.set(RIGHT_PANE_WIDTH_KEY, clamped)
        return clamped

    def _set_right_pane_visible(self, active: bool, *, persist: bool = True) -> None:
        if not active:
            self._capture_right_pane_width()
        self._show_context = active
        compact = getattr(self, "_compact_layout", False)
        right_box = getattr(self, "_right_box", None)
        if compact or right_box is None:
            self._outer.set_show_sidebar(active)
        else:
            right_box.set_visible(active)
            if active:
                self._workspace_width_pending = True
                self._apply_workspace_paned_width()
                GLib.idle_add(self._apply_workspace_paned_width)
        if persist and hasattr(self, "_ui_state"):
            self._ui_state.set("panel_context", active)
        if active and hasattr(self, "_right_stack"):
            self._hydrate_right_page(self._right_stack.get_visible_child_name())

    def _sync_right_layout(self, compact: bool) -> None:
        """Move the right workspace column between the wide resizable Gtk.Paned
        and the narrow-window Adw.OverlaySplitView drawer."""
        paned = getattr(self, "_workspace_paned", None)
        right_box = getattr(self, "_right_box", None)
        if paned is None or right_box is None:
            visible = self._outer.get_show_sidebar()
            self._outer.set_collapsed(compact)
            self._outer.set_show_sidebar(visible)
            return

        if compact:
            self._capture_right_pane_width()
            if paned.get_end_child() is right_box:
                paned.set_end_child(None)
            right_box.set_visible(True)
            if self._outer.get_sidebar() is not right_box:
                self._outer.set_sidebar(right_box)
            self._outer.set_collapsed(True)
            self._outer.set_show_sidebar(bool(getattr(self, "_show_context", False)))
        else:
            visible = bool(getattr(self, "_show_context", False))
            self._outer.set_collapsed(False)
            self._outer.set_show_sidebar(False)
            if self._outer.get_sidebar() is right_box:
                self._outer.set_sidebar(None)
            if paned.get_end_child() is not right_box:
                paned.set_end_child(right_box)
            right_box.set_visible(visible)
            if visible:
                self._workspace_width_pending = True
                self._apply_workspace_paned_width()
                GLib.idle_add(self._apply_workspace_paned_width)

    # --- right-pane lazy hydration & background indicator ---

    def _is_right_page_visible(self, name: str | None = None) -> bool:
        if not getattr(self, "_show_context", False):
            return False
        stack = getattr(self, "_right_stack", None)
        if stack is None:
            return False
        if name is None:
            return True
        return stack.get_visible_child_name() == name

    def _hydrate_right_page(self, page: str | None) -> None:
        if not page or getattr(self, "_destroyed", False):
            return
        dirty = getattr(self, "_right_dirty", None)
        if page == "changes":
            changes = getattr(self, "_changes", None)
            if changes is not None:
                if dirty is not None and "changes_project" in dirty:
                    dirty.discard("changes_project")
                    dirty.discard("changes")
                    changes.set_project(getattr(self, "_pending_changes_project", None))
                else:
                    if dirty is not None:
                        dirty.discard("changes")
                    changes.refresh()

    def _set_changes_project_lazy(self, project) -> None:
        self._pending_changes_project = project
        changes = getattr(self, "_changes", None)
        if changes is None:
            return
        if WindowWorkspaceMixin._is_right_page_visible(self, "changes") or not hasattr(self, "_right_dirty"):
            if hasattr(self, "_right_dirty"):
                self._right_dirty.discard("changes_project")
                self._right_dirty.discard("changes")
            changes.set_project(project)
        else:
            self._right_dirty.add("changes_project")

    def _set_context_project_lazy(self, project) -> None:
        """Remember the current local project for the on-demand Project memory dialog."""
        self._pending_context_project = project
        ctx = getattr(self, "_context", None)
        if ctx is not None:
            ctx.set_project(project)

    def _on_context_toggle(self, btn: Gtk.ToggleButton) -> None:
        self._set_right_pane_visible(btn.get_active(), persist=True)

    def _on_background_tasks(self, drv, rows) -> None:
        if not self._destroyed and self._drv_is_current(drv):
            self._background.show_tasks(drv, rows)
            count = len(rows) if rows else 0
            tab_buttons = getattr(self, "_right_tab_buttons", None)
            if isinstance(tab_buttons, dict) and "background" in tab_buttons:
                tab_buttons["background"].set_label(
                    f"Background · {count}" if count > 0 else "Background"
                )
            btn = getattr(self, "_context_btn", None)
            if btn is not None:
                if count > 0:
                    btn.add_css_class("helios-has-background")
                    btn.set_tooltip_text(
                        f"Workspace pane — {count} background task"
                        f"{'s' if count != 1 else ''} running (Ctrl+3)"
                    )
                else:
                    btn.remove_css_class("helios-has-background")
                    btn.set_tooltip_text(
                        "Toggle workspace pane — Changes, Terminal, Background (Ctrl+3)"
                    )

    def _on_right_stack_child_changed(self, _stack, _pspec) -> None:
        page = self._right_stack.get_visible_child_name()
        buttons = getattr(self, "_right_tab_buttons", None)
        if isinstance(buttons, dict) and page in buttons and not buttons[page].get_active():
            buttons[page].set_active(True)
        if page in getattr(self, "_right_pages", ()):
            self._ui_state.set(RIGHT_PANE_TAB_KEY, page)
        if self._is_right_page_visible(page):
            self._hydrate_right_page(page)

    def _refresh_capabilities(self, *_args, force: bool = False) -> None:
        """Retained no-op hook when Capabilities is absent; keeps stubs compatible."""
        pane = getattr(self, "_capabilities", None)
        if pane is None or getattr(self, "_destroyed", False):
            return
        driver = self._driver
        if driver is not None and (
            not self._driver_matches_selected_provider(driver)
            or not self._driver_matches_target_binding(driver)
        ):
            driver = None
        pane.set_driver(driver, self._selected_provider(), self._current_project_cwd())

    # --- on-demand dialogs (retired sidebar tabs, zero startup cost) ---

    def _show_execution_plan_dialog(self) -> None:
        """Present the current durable ExecutionPlan in a focused dialog."""
        if getattr(self, "_destroyed", False):
            return
        plan = None
        coordinator = getattr(self, "_work_coordinator", None)
        current_work_id = getattr(self, "_current_work_id", None)
        work_id = current_work_id() if callable(current_work_id) else ""
        if coordinator is not None and work_id:
            try:
                plan = coordinator.store.get_execution_plan(work_id)
            except Exception as exc:
                _log.warning("could not load execution plan for dialog: %s", exc)
        if plan is None:
            progress = getattr(self, "_plan_progress", None)
            plan = getattr(progress, "_plan", None)

        dlg = Adw.Dialog(title="Execution plan", content_width=480, content_height=420)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(14)
        body.set_margin_bottom(16)
        body.set_margin_start(16)
        body.set_margin_end(16)

        if plan is None or not getattr(plan, "steps", None):
            empty = Adw.StatusPage(
                icon_name="checkbox-checked-symbolic",
                title="No active execution plan",
                description="Structured task steps appear here when a session reports a plan.",
            )
            empty.add_css_class("compact")
            body.append(empty)
        else:
            noun = "task" if plan.total_count == 1 else "tasks"
            summary = Gtk.Label(
                label=f"{plan.completed_count}/{plan.total_count} {noun} complete",
                xalign=0,
            )
            summary.add_css_class("heading")
            body.append(summary)

            explanation = str(getattr(plan, "explanation", "") or "").strip()
            if explanation:
                exp = Gtk.Label(label=explanation, xalign=0, wrap=True)
                exp.add_css_class("caption")
                exp.add_css_class("dim-label")
                body.append(exp)

            listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            listbox.add_css_class("boxed-list")
            for step in plan.steps:
                row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row_box.add_css_class("helios-plan-dialog-step")
                glyph, css = _STEP_ICONS.get(step.status, ("○", "dim-label"))
                marker = Gtk.Label(label=glyph)
                marker.add_css_class(css)
                marker.set_valign(Gtk.Align.START)
                row_box.append(marker)

                text_lbl = Gtk.Label(label=step.text, xalign=0, wrap=True)
                text_lbl.set_hexpand(True)
                if step.status in {
                    execution_plan.STEP_COMPLETED,
                    execution_plan.STEP_DROPPED,
                }:
                    text_lbl.add_css_class("dim-label")
                row_box.append(text_lbl)

                row = Gtk.ListBoxRow()
                row.set_activatable(False)
                row.set_child(row_box)
                listbox.append(row)
            body.append(listbox)

        scroller.set_child(body)
        toolbar.set_content(scroller)
        dlg.set_child(toolbar)
        self._active_plan_dialog = dlg
        dlg.connect("closed", lambda *_: setattr(self, "_active_plan_dialog", None))
        dlg.present(self)

    def _show_project_memory_dialog(self) -> None:
        """Lazily open CLAUDE.md / MEMORY.md editor on demand with zero startup cost."""
        if getattr(self, "_destroyed", False):
            return
        from helios.widgets.context_pane import ContextPane

        pane = ContextPane()
        pane.set_project(getattr(self, "_pending_context_project", None))
        dlg = Adw.Dialog(title="Project memory", content_width=560, content_height=560)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.set_content(pane)
        dlg.set_child(toolbar)

        def _on_closed(_dlg) -> None:
            try:
                pane.shutdown()
            except Exception:
                pass

        dlg.connect("closed", _on_closed)
        dlg.present(self)

    def _on_handoff_action(self, _action, _param) -> None:
        if getattr(self, "_destroyed", False):
            return
        session = getattr(self, "_handoff_target", None)
        if session is None:
            self._toast("Open a local session to hand off.")
            return
        self._on_handoff_requested(None, session)

    def _on_focus_missions_action(self, _action, _param) -> None:
        self.present()
        if getattr(self, "_destroyed", False):
            return
        from helios.widgets.mission_pane import MissionPane

        pane = MissionPane()
        dlg = Adw.Dialog(title="Missions", content_width=560, content_height=560)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.set_content(pane)
        dlg.set_child(toolbar)

        def _on_closed(_dlg) -> None:
            try:
                pane.shutdown(join=False)
            except Exception:
                pass

        dlg.connect("closed", _on_closed)
        dlg.present(self)
        pane.on_tab_visible()

    # --- desktop notifications lifecycle ---

    def _reconcile_startup_notifications(self) -> bool:
        """Withdraw stale desktop notifications from prior runs so the icon
        badge never reflects dead/viewed sessions."""
        if self._destroyed:
            return False
        app_fn = getattr(self, "get_application", None)
        app = app_fn() if callable(app_fn) else None
        if app is None:
            return False
        ledger = getattr(self, "_notifications", None)
        if ledger is None:
            return False
        ledger.withdraw_all(app.withdraw_notification)
        try:
            from helios.backend import mission_store, title_store

            sids = set(title_store.store().keys())
            sessions = getattr(self, "_sessions", None)
            if sessions is not None and hasattr(sessions, "_all_sessions"):
                for sess in getattr(sessions, "_all_sessions", ()):
                    sid = getattr(sess, "session_id", "")
                    if sid:
                        sids.add(sid)
            slugs: list[str] = []
            try:
                slugs = [m.slug for m in mission_store.load_missions()]
            except Exception:
                pass
            ledger.sweep_legacy_once(
                app.withdraw_notification,
                session_ids=sids,
                mission_slugs=slugs,
            )
        except Exception as exc:
            _log.debug("legacy notification sweep skipped: %s", exc)
        return False

    def _on_window_visibility_changed(self, *_args) -> None:
        if not self._destroyed:
            self._sync_motion_state()

    def _sync_motion_state(self) -> None:
        """Pause idle CSS keyframes and status polling for unfocused, hidden, or
        locked/blanked states without altering the user reduced-motion setting."""
        if self._destroyed:
            return
        monitor = getattr(self, "_desktop_idle", None)
        desktop_idle = bool(monitor.idle_blanked) if monitor is not None else False
        mapped = bool(self.get_mapped())
        active = bool(self.is_active())
        pause_anim = desktop_idle or not mapped or not active
        has_paused = self.has_css_class("animations-paused")
        if pause_anim and not has_paused:
            self.add_css_class("animations-paused")
        elif not pause_anim and has_paused:
            self.remove_css_class("animations-paused")
        sessions = getattr(self, "_sessions", None)
        set_mode = getattr(sessions, "set_refresh_mode", None)
        if callable(set_mode):
            if desktop_idle or not mapped:
                set_mode("paused")
            elif not active:
                set_mode("backoff")
            else:
                set_mode("active")

    def _on_window_active_changed(self, *_args) -> None:
        if self._destroyed:
            return
        sync = getattr(self, "_sync_motion_state", None)
        if callable(sync):
            sync()
        if not self.is_active():
            return
        sid = str(
            getattr(self._driver, "session_id", "")
            or getattr(getattr(self, "_next_chat", None), "resume_id", "")
            or ""
        )
        if sid:
            self._clear_session_notifications(sid)

    def _clear_session_notifications(
        self,
        session_id: str,
        *,
        include_question: bool = False,
    ) -> None:
        if not session_id:
            return
        app_fn = getattr(self, "get_application", None)
        app = app_fn() if callable(app_fn) else None
        if app is None:
            return
        ledger = getattr(self, "_notifications", None)
        if ledger is not None:
            ledger.withdraw_for_session(
                app.withdraw_notification,
                session_id,
                include_question=include_question,
            )
        else:
            app.withdraw_notification(notifications.finish_id(session_id))
            if include_question:
                app.withdraw_notification(notifications.question_id(session_id))
        if include_question:
            self._notified_question_sids.discard(session_id)

    def _notify_session_finished(self, drv) -> None:
        """Post a desktop notification that a background session finished its
        turn. Respects the `notify_on_finish` preference (default on); clicking
        the notification deep-links back to that session."""
        if not self._ui_state.get("notify_on_finish", True):
            return
        app_fn = getattr(self, "get_application", None)
        app = app_fn() if callable(app_fn) else None
        sid = drv.session_id
        if app is None or not sid:
            return
        title = ""
        try:
            from helios.backend.process.title_generator import store as title_store
            title = title_store().get(sid) or ""
        except Exception:
            pass
        label = title or f"Session {sid[:8]}"
        provider_label = model_catalog.PROVIDER_LABELS.get(self._driver_provider(drv), "Assistant")
        note = Gio.Notification.new(f"{provider_label} finished")
        note.set_body(f"{label} is ready for your next message.")
        try:
            note.set_default_action_and_target_value(
                "app.focus-session", GLib.Variant("s", sid)
            )
        except Exception:
            pass
        nid = notifications.finish_id(sid)
        app.send_notification(nid, note)
        ledger = getattr(self, "_notifications", None)
        if ledger is not None:
            ledger.record(nid, kind=notifications.KIND_FINISH, target=sid)

    def _notify_pending_question(self, drv) -> None:
        """Desktop notification that a background session is waiting on your
        answer — the reliable channel when its sidebar row is filtered out of
        view. Clicking reveals the session. Respects the notifications toggle;
        the per-session id coalesces repeats so it never stacks."""
        if self._destroyed or not self._ui_state.get("notify_on_finish", True):
            return
        app_fn = getattr(self, "get_application", None)
        app = app_fn() if callable(app_fn) else None
        sid = getattr(drv, "session_id", "")
        if app is None or not sid:
            return
        title = ""
        try:
            from helios.backend.process.title_generator import store as title_store
            title = title_store().get(sid) or ""
        except Exception:
            pass
        label = title or f"Session {sid[:8]}"
        provider_label = model_catalog.PROVIDER_LABELS.get(self._driver_provider(drv), "Assistant")
        note = Gio.Notification.new(f"{provider_label} needs your answer")
        note.set_body(f"{label} asked you a question.")
        try:
            note.set_priority(Gio.NotificationPriority.HIGH)
        except Exception:
            pass
        try:
            note.set_default_action_and_target_value(
                "app.focus-session", GLib.Variant("s", sid)
            )
        except Exception:
            pass
        nid = notifications.question_id(sid)
        app.send_notification(nid, note)
        self._notified_question_sids.add(sid)
        ledger = getattr(self, "_notifications", None)
        if ledger is not None:
            ledger.record(nid, kind=notifications.KIND_QUESTION, target=sid)

    def _on_focus_session_action(self, _action, param) -> None:
        sid = param.get_string() if param is not None else ""
        if not sid:
            return
        self._clear_session_notifications(sid)
        self.present()
        if not self._sessions.reveal_session(sid):
            self._toast("That session is no longer available.")
