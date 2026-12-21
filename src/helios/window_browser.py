"""Per-chat browser pane, external CDP browser, OS navigation & D-Bus broker mixin.

Behaviour-preserving mixin: every method runs on the composed MainWindow
instance so widget handles and session-target state resolve identically while
giving the browser-pane and agent-navigation surfaces clear module ownership.
"""

from __future__ import annotations

import json
import shlex
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from helios.backend import (
    browser_target,
    browser_tools,
    external_browser,
    os_navigator,
    playtest,
    ui_state,
)
from helios.backend.process.snap_env import apply_host_env_to_gio_launcher
from helios.log import get_logger
from helios.widgets.browser_pane import launch_external

_log = get_logger("window")

_SESSION_CONSENT_TIMEOUT_MS = 170_000


def _load_atspi():
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    return Atspi


class WindowBrowserMixin:
    """Per-chat browser pane and session D-Bus tool broker for MainWindow."""

    def _active_chat_cwd(self) -> str:
        browser = getattr(self, "_browser", None)
        if browser is not None and callable(getattr(browser, "_cwd", None)):
            cwd = browser._cwd()
            if cwd:
                return cwd
        transcript = getattr(self, "_transcript", None)
        return str(getattr(transcript, "_cwd", "") or "")

    def _open_in_pane(self, target: str) -> None:
        """Open the preview from a transcript, attachment or terminal.

        Directories open in the system file browser instead of failing as a
        non-file browser target.
        """
        cwd = self._active_chat_cwd()
        directory = browser_target.resolve_directory(target, cwd)
        if directory is not None:
            self._open_in_file_manager(directory)
            return
        try:
            url = self._browser.resolve_target(target)
        except browser_target.TargetError as exc:
            self._toast(str(exc))
            return
        if not self._browser.available:
            launch_external(self, url, self._toast)
            return
        self._browser.open(url, reuse=True)

    def _open_external_target(self, target: str) -> None:
        """Open a web URL or safe local document in the user's external browser/app."""
        cwd = self._active_chat_cwd()
        try:
            resolved = browser_target.resolve(target, cwd)
        except browser_target.TargetError as exc:
            self._toast(str(exc))
            return
        launch_external(self, resolved, self._toast)

    def _open_in_file_manager(self, target: str) -> None:
        """Open a folder or highlight a file inside the desktop file browser."""
        cwd = self._active_chat_cwd()
        resolved = browser_target.resolve_local_file_or_dir(target, cwd)
        if resolved is None:
            self._toast(f"File or folder not found: {target}")
            return
        real_path, is_dir = resolved
        gfile = Gio.File.new_for_path(real_path)
        launcher = Gtk.FileLauncher.new(gfile)

        # Pin the async callback so PyGObject cannot GC it mid-flight.
        def _finished(source, result) -> None:
            try:
                if is_dir:
                    source.launch_finish(result)
                else:
                    source.open_containing_folder_finish(result)
            except GLib.Error as exc:
                if not exc.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self._toast(f"Could not open Files: {exc.message}")
            finally:
                self._active_file_launchers.discard(_finished)

        launchers = getattr(self, "_active_file_launchers", None)
        if launchers is None:
            launchers = set()
            self._active_file_launchers = launchers
        launchers.add(_finished)
        if is_dir:
            launcher.launch(self, None, _finished)
        else:
            launcher.open_containing_folder(self, None, _finished)

    def _prefill_composer(self, text: str) -> None:
        """Insert a suggested follow-up prompt into the composer without sending."""
        composer = getattr(self, "_composer", None)
        if composer is None or not text:
            return
        if getattr(composer, "_read_only", False):
            self._toast("This conversation is read-only.")
            return
        composer.set_text(text)
        composer.grab_input_focus()

    def _launch_playtest(self, raw_payload: str) -> None:
        """Validate and execute a user-clicked playtest slot launch."""
        try:
            data = json.loads(raw_payload)
        except ValueError:
            self._toast("Invalid playtest launch request.")
            return
        if not isinstance(data, dict):
            self._toast("Invalid playtest launch request.")
            return
        try:
            plan = playtest.resolve_launch(
                str(data.get("slot") or ""),
                revision=str(data.get("revision") or ""),
                target=str(data.get("target") or ""),
                action=str(data.get("action") or "launch"),
            )
        except playtest.PlaytestError as exc:
            self._toast(str(exc))
            return

        if playtest.is_slot_allowed(plan.trust_key):
            self._spawn_playtest_plan(plan)
            return

        verb = "Stop" if plan.action == "stop" else "Launch"
        cmd_preview = shlex.join(plan.argv)
        dialog = Adw.AlertDialog(
            heading=f"{verb} {plan.slot_title}?",
            body=f"Helios will run this registered local playtest launcher:\n\n{cmd_preview}",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("once", f"{verb} once")
        dialog.add_response("always", "Always allow this slot")
        dialog.set_response_appearance("always", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("always")
        dialog.set_close_response("cancel")

        def answered(_dlg, response: str) -> None:
            if response == "always":
                playtest.allow_slot(plan.trust_key)
                self._spawn_playtest_plan(plan)
            elif response == "once":
                self._spawn_playtest_plan(plan)

        dialog.connect("response", answered)
        dialog.present(self)

    def _spawn_playtest_plan(self, plan: playtest.PlaytestLaunchPlan) -> None:
        launcher = Gio.SubprocessLauncher.new(
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE
        )
        apply_host_env_to_gio_launcher(launcher)
        for var in ("HELIOS_CHILD_GROUP", "HELIOS_BROWSER_TOKEN", "HELIOS_BROWSER_BUS"):
            launcher.unsetenv(var)
        launcher.set_cwd(plan.cwd)
        try:
            proc = launcher.spawnv(list(plan.argv))
        except GLib.Error as exc:
            self._toast(f"Could not start playtest: {exc.message}")
            return

        if plan.action == "stop":
            self._toast(f"Stopping {plan.slot_title}…")
        else:
            where = f" — {plan.target_label}" if plan.target_label else ""
            self._toast(f"Launching {plan.revision_label}{where}…")

        def _done(source, result) -> None:
            try:
                ok, stdout, _stderr = source.communicate_utf8_finish(result)
                code = source.get_exit_status()
                if not ok or code != 0:
                    detail = (stdout or "").strip().splitlines()
                    msg = detail[-1][:180] if detail else f"exit code {code}"
                    self._toast(f"Playtest launcher failed: {msg}")
                elif plan.action == "stop":
                    self._toast(f"Stopped {plan.slot_title}.")
            except GLib.Error as exc:
                self._toast(f"Playtest error: {exc.message}")
            finally:
                self._active_playtest_procs.discard(_done)

        procs = getattr(self, "_active_playtest_procs", None)
        if procs is None:
            procs = set()
            self._active_playtest_procs = procs
        procs.add(_done)
        proc.communicate_utf8_async(None, None, _done)

    def _on_browser_toggle(self, button: Gtk.ToggleButton) -> None:
        shown = button.get_active()
        if shown and not self._browser.get_visible():
            # Half the content width on first use, then wherever it was left.
            width = self._browser_paned.get_width() or 1000
            saved = int(self._ui_state.get("browser_paned", 0) or 0)
            self._browser_paned.set_position(saved if 200 < saved < width - 200 else width // 2)
        self._browser.set_shown(shown)

    @staticmethod
    def _browser_target_identity(target) -> tuple[str, str, str]:
        if target is None:
            return "", "", ""
        project = target.project
        origin = ""
        if getattr(project, "read_only", False):
            origin = str(getattr(project, "origin", "") or "remote")
        work_id = "" if origin else str(getattr(target, "work_id", "") or "")
        return str(target.resume_id or ""), origin, work_id

    def _bind_browser_work(self, work_id: str) -> None:
        browser = getattr(self, "_browser", None)
        if browser is not None and work_id:
            browser.bind_work(work_id)

    def _select_browser_session(self, target=None) -> None:
        browser = getattr(self, "_browser", None)
        if browser is None:
            return
        session_id, origin, work_id = WindowBrowserMixin._browser_target_identity(target)
        browser.select_session(session_id, origin=origin, work_id=work_id)

    def _register_browser_bus(self) -> None:
        """Export the pane on the session bus and tell drivers how to reach it."""
        os_navigator.register_atspi_loader(_load_atspi)
        self._desktop_consented_scopes: set[object] = set()
        self._external_consented_scopes: set[object] = set()
        app = self.get_application()
        connection = app.get_dbus_connection() if app is not None else None
        self._browser_bus_id = 0
        if connection is None or not self._browser.available:
            return
        node = Gio.DBusNodeInfo.new_for_xml(browser_tools.INTERFACE_XML)
        # closures2 is GLib 2.84+; the older call is what 24.04 (2.80) has.
        register = (
            getattr(connection, "register_object_with_closures2", None)
            or connection.register_object
        )
        try:
            self._browser_bus_id = register(
                browser_tools.OBJECT_PATH,
                node.interfaces[0],
                self._on_browser_bus_call,
                None,
                None,
            )
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        except GLib.Error as exc:
            _log.warning("browser pane is not reachable by agents: %s", exc.message)
            return
        self._browser_bus = connection
        browser_tools.publish(address)

    def _confirm_scope_capability(
        self,
        scope: object,
        cache: set[object],
        *,
        heading: str,
        body: str,
        proceed,
        reply,
    ) -> None:
        if scope in cache:
            proceed()
            return
        if getattr(self, "_destroyed", False):
            reply({"ok": False, "error": "Helios is closing."})
            return
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("deny", "Deny")
        dialog.add_response("allow", "Allow for this chat")
        dialog.set_response_appearance("allow", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("deny")
        dialog.set_close_response("deny")

        expired: list[bool] = []

        def answered(_dlg, response: str) -> None:
            if expired:
                return
            try:
                GLib.source_remove(timer)
            except Exception:
                pass
            if response != "allow":
                reply({"ok": False, "error": "The person declined this request."})
                return
            cache.add(scope)
            proceed()

        def expire() -> bool:
            expired.append(True)
            dialog.force_close()
            reply({"ok": False, "error": "The person did not answer in time; ask again."})
            return False

        timer = GLib.timeout_add(_SESSION_CONSENT_TIMEOUT_MS, expire)
        dialog.connect("response", answered)
        dialog.present(self)

    def _run_tool_async(self, work, reply) -> None:
        def runner() -> None:
            try:
                result = work()
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
            GLib.idle_add(lambda: (reply(result), False)[1])

        threading.Thread(target=runner, daemon=True, name="helios-agent-nav").start()

    def _on_desktop_phantom_action(self, verb: str, x: int, y: int, label: str) -> None:
        if not ui_state.store().get(ui_state.BROWSER_PHANTOM_CURSOR_KEY, True):
            return
        if getattr(self, "_destroyed", False):
            return
        summary = f"OS Agent · {verb} {label} ({x}, {y})"
        GLib.idle_add(lambda: (self._toast(summary, timeout=2), False)[1])

    def _on_browser_bus_call(
        self, _conn, _sender, _path, _iface, _method, params, invocation
    ) -> None:
        replied = False
        agent = ""
        started = time.monotonic()

        def reply(result: dict) -> None:
            nonlocal replied
            if replied:
                return
            replied = True
            if agent and tool in browser_tools.TOOL_NAMES:
                _log.info(
                    "browser tool provider=%s tool=%s outcome=%s elapsed_ms=%d",
                    agent, tool, "ok" if result.get("ok") else "error",
                    round((time.monotonic() - started) * 1000),
                )
            invocation.return_value(GLib.Variant("(s)", (json.dumps(result),)))

        tool, raw = params.unpack()
        try:
            args = json.loads(raw)
        except ValueError:
            args = None
        if not isinstance(args, dict):
            reply({"ok": False, "error": "Browser tool arguments must be a JSON object."})
        elif self._destroyed:
            reply({"ok": False, "error": "Helios is closing."})
        else:
            # Folder and agent come from the token Helios issued at spawn,
            # never from the payload; an unknown caller gets nothing.
            session = browser_tools.session_for(args.pop("_token", None))
            args = {k: v for k, v in args.items() if not str(k).startswith("_")}
            if session is None or session[2] is None:
                reply({"ok": False, "error": "Unknown Helios browser session."})
                return
            args["_cwd"], args["_agent"], scope = session
            agent = " ".join(str(args.get("_agent") or "The agent").split())[:40]

            if tool.startswith("external_browser_"):
                if tool == "external_browser_status":
                    self._run_tool_async(
                        lambda: external_browser.handle_tool(tool, args), reply,
                    )
                    return
                cache = getattr(self, "_external_consented_scopes", set())
                self._external_consented_scopes = cache
                self._confirm_scope_capability(
                    scope,
                    cache,
                    heading=f"Let {agent} drive your external web browser?",
                    body="It can open tabs, inspect elements, click, type, and take screenshots in your local CDP-connected browser for this chat.",
                    proceed=lambda: self._run_tool_async(
                        lambda: external_browser.handle_tool(tool, args), reply,
                    ),
                    reply=reply,
                )
                return

            if tool.startswith("desktop_"):
                if not os_navigator.is_enabled():
                    reply({
                        "ok": False,
                        "error": (
                            "Desktop OS navigation is disabled. Enable Settings -> Tools -> "
                            "Desktop OS navigation to let agents inspect and drive native apps."
                        ),
                    })
                    return
                cache = getattr(self, "_desktop_consented_scopes", set())
                self._desktop_consented_scopes = cache
                self._confirm_scope_capability(
                    scope,
                    cache,
                    heading=f"Let {agent} navigate desktop apps in this chat?",
                    body="It can inspect open windows, launch apps, click buttons, type text, and capture desktop screenshots for this chat.",
                    proceed=lambda: self._run_tool_async(
                        lambda: os_navigator.handle_tool(
                            tool, args, on_phantom=self._on_desktop_phantom_action,
                        ),
                        reply,
                    ),
                    reply=reply,
                )
                return

            self._browser.handle_call(scope, tool, args, reply)
