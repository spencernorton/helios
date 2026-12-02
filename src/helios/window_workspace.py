"""Right-hand workspace pane lazy hydration & desktop notification lifecycle mixin.

Split out of ``main_window.py`` to keep MainWindow focused and maintainable.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from helios.backend import model_catalog, notifications
from helios.backend.ui_state import RIGHT_PANE_TAB_KEY
from helios.log import get_logger

_log = get_logger("window")


class WindowWorkspaceMixin:
    """Visibility-gated right-pane hydration and desktop notification ledger."""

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
        elif page == "context":
            ctx = getattr(self, "_context", None)
            if ctx is not None and dirty is not None and "context" in dirty:
                dirty.discard("context")
                ctx.set_project(getattr(self, "_pending_context_project", None))
        elif page == "plan":
            plan = getattr(self, "_plan", None)
            if plan is not None and dirty is not None and "plan" in dirty:
                dirty.discard("plan")
                pending_sess = getattr(self, "_pending_plan_session", None)
                pending_live = getattr(self, "_pending_plan_live_label", None)
                if pending_sess is not None:
                    plan.set_session(pending_sess)
                elif pending_live is not None:
                    plan.set_live_pending(pending_live)
                else:
                    plan.clear()
                self._refresh_execution_plan()
                if self._driver is not None:
                    self._sync_visible_agent_activity(self._driver)
        elif page == "missions":
            self._missions.on_tab_visible()
        elif page == "capabilities":
            if dirty is not None:
                dirty.discard("capabilities")
            self._refresh_capabilities(force=True)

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
        self._pending_context_project = project
        ctx = getattr(self, "_context", None)
        if ctx is None:
            return
        if WindowWorkspaceMixin._is_right_page_visible(self, "context") or not hasattr(self, "_right_dirty"):
            if hasattr(self, "_right_dirty"):
                self._right_dirty.discard("context")
            ctx.set_project(project)
        else:
            self._right_dirty.add("context")

    def _on_context_toggle(self, btn: Gtk.ToggleButton) -> None:
        active = btn.get_active()
        self._show_context = active
        self._outer.set_show_sidebar(active)
        self._ui_state.set("panel_context", active)
        if active:
            self._hydrate_right_page(self._right_stack.get_visible_child_name())

    def _on_background_tasks(self, drv, rows) -> None:
        if not self._destroyed and self._drv_is_current(drv):
            self._background.show_tasks(drv, rows)
            btn = getattr(self, "_context_btn", None)
            if btn is not None:
                count = len(rows) if rows else 0
                if count > 0:
                    btn.add_css_class("helios-has-background")
                    btn.set_tooltip_text(
                        f"Workspace pane — {count} background task"
                        f"{'s' if count != 1 else ''} running (Ctrl+3)"
                    )
                else:
                    btn.remove_css_class("helios-has-background")
                    btn.set_tooltip_text(
                        "Toggle workspace pane — Changes, Terminal, Background, Plan (Ctrl+3)"
                    )

    def _on_right_pane_selected(self, selector, _pspec) -> None:
        index = selector.get_selected()
        if index < len(self._right_pages):
            self._right_stack.set_visible_child_name(self._right_pages[index])

    def _on_right_stack_child_changed(self, _stack, _pspec) -> None:
        page = self._right_stack.get_visible_child_name()
        selector = getattr(self, "_right_switcher", None)
        if selector is not None and page in self._right_pages:
            selector.set_selected(self._right_pages.index(page))
        if page in self._right_pages:
            self._ui_state.set(RIGHT_PANE_TAB_KEY, page)
        if self._is_right_page_visible(page):
            self._hydrate_right_page(page)

    def _refresh_capabilities(self, *_args, force: bool = False) -> None:
        """Copy only the selected driver's reports; never initiate discovery."""
        pane = getattr(self, "_capabilities", None)
        if pane is None or getattr(self, "_destroyed", False):
            return
        if not force and hasattr(self, "_right_stack") and not self._is_right_page_visible("capabilities"):
            dirty = getattr(self, "_right_dirty", None)
            if dirty is not None:
                dirty.add("capabilities")
            return
        driver = self._driver
        if driver is not None and (
            not self._driver_matches_selected_provider(driver)
            or not self._driver_matches_target_binding(driver)
        ):
            driver = None
        pane.set_driver(driver, self._selected_provider(), self._current_project_cwd())

    def _on_focus_missions_action(self, _action, _param) -> None:
        self.present()
        self._show_context = True
        self._outer.set_show_sidebar(True)
        self._context_btn.set_active(True)
        self._right_stack.set_visible_child_name("missions")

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

    def _on_window_active_changed(self, *_args) -> None:
        if self._destroyed or not self.is_active():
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
