"""Helios settings — a multi-page Adw.PreferencesDialog.

Four surfaces, opened from the header's gear button:

  * **Accounts** — who's signed in across providers, with sign-in/switch/out
    flows opened in each provider's own CLI.
  * **Settings** — default model, fallback permissions for unconfigured
    workspaces, appearance, notifications, title generation, and session list.
  * **Providers** — compact per-provider catalog & optional API-key controls,
    plus model picker curation and the OpenRouter shortlist.
  * **Tools** — browser & OS agent automation controls, trusted browser hosts,
    unified per-provider MCP inventory (loaded lazily), and Claude built-in
    tools.

Network/subprocess work runs on a worker thread; results are marshalled back
with GLib.idle_add and guarded so a late callback can't touch a closed dialog.
"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from helios import APP_ID
from helios.backend import accounts, claude_env, codex_env, model_catalog
from helios.backend import model_picker, ollama_titles, updates
from helios.backend.process.codex_app_hub import (
    CodexCredentialUpdateInUseError,
    get_shared_hub,
)
from helios.backend.project_perms import (
    GLOBAL_DEFAULT_MODES,
    PERMISSION_MODE_DESCRIPTORS,
    is_home_cwd,
)
from helios.backend.ui_state import (
    BROWSER_PHANTOM_CURSOR_KEY,
    DEFAULT_CWD_KEY,
    HIDDEN_MODELS_KEY,
    OPENROUTER_PICKER_KEY,
    OS_AGENT_ENABLED_KEY,
    PICKER_SHOW_MORE_KEY,
    default_cwd,
    store as ui_state_store,
)
from helios.desktop import MAC, WINDOWS
from helios.log import log_file_path

# The shortlist list renders eagerly; several hundred Adw rows in one pass is a
# visible hitch. Anything past this needs the filter box, which is right there.
_OR_PICKER_ROW_CAP = 80


# The GLOBAL default picker. Every mode — including Bypass (full agentic
# access) — is selectable as the default; the picker flags Bypass with a
# warning. Corrupt/unknown state still falls back to Ask (see
# project_perms.sanitize_global_default), a persisted Bypass needs explicit
# confirmation at startup, legacy workspace Bypass stays retired to Ask, and a
# unknown providers still narrow global Bypass to Ask.
PERMISSION_MODES: list[tuple[str, str, str]] = [
    (mode.key, mode.label, mode.description)
    for mode in PERMISSION_MODE_DESCRIPTORS
    if mode.key in GLOBAL_DEFAULT_MODES
]

_DEFAULT_PERMISSION_SCOPE = "Starting fallback for unconfigured conversations."


_HEALTH_ICON: dict[str, tuple[str, str]] = {
    "connected": ("object-select-symbolic", "success"),
    "needs_auth": ("dialog-warning-symbolic", "warning"),
    "failed": ("dialog-error-symbolic", "error"),
    "unknown": ("dialog-question-symbolic", "dim-label"),
}


def _descendants(widget: Gtk.Widget, kind: type) -> list:
    found = []
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, kind):
            found.append(child)
        found.extend(_descendants(child, kind))
        child = child.get_next_sibling()
    return found


def _once(callback) -> bool:
    callback()
    return False


class SettingsDialog(Adw.PreferencesDialog):
    """Settings surface. Emits `apply(permission_mode, model)` on Save,
    `pool-visibility-changed` when the shared-pool toggle flips (so the
    window can reload the session list immediately). Credential mutation uses
    a durable callback because the dialog may close before its worker ends."""

    __gsignals__ = {
        "apply": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        "default-model-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "pool-visibility-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        permission_mode: str,
        model: str,
        *,
        on_codex_credentials_changed: Callable[[], None] | None = None,
        on_openrouter_credentials_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_title("Helios Settings")
        self.set_content_width(620)
        self.set_content_height(640)

        self._closed = False
        self._codex_credentials_changed = on_codex_credentials_changed
        self._openrouter_credentials_changed = on_openrouter_credentials_changed
        self._codex_generation = 0
        self._codex_update_running = False
        self._ollama_check_generation = 0
        self._ollama_check_busy = False
        self.connect("closed", self._on_closed)

        # Start with cheap fallback/current rows so the dialog opens without
        # blocking on binary/App Server work. The one Codex worker below loads
        # both provider status and the full picker catalog.
        self._selected_model_id = model
        self._model_choices: list[tuple[str, str]] = self._initial_model_choices(model)
        self._selected_model_id = model_catalog.picker_model_id(
            model, (model_id for model_id, _label in self._model_choices),
        )
        self._model_choices = self._with_saved_default_row(
            self._selected_model_id, self._model_choices
        )

        self._tools_loaded = False
        self._build_accounts_page()
        self._build_settings_page(permission_mode, self._selected_model_id)
        self._build_providers_page()
        self._build_tools_page()
        self._install_floating_save()

        # Kick off Accounts and Providers catalog loads so the default-model
        # combo stays current; Tools MCP probes load lazily on first visit to
        # the Tools tab so opening Settings never stalls on `claude mcp list`.
        self._reload_accounts()
        self._reload_codex()
        self._reload_google()
        self._reload_muse()
        self._reload_kimi()
        self._reload_openrouter()

    @staticmethod
    def _entry_pairs(entries: list[model_catalog.ModelEntry]) -> list[tuple[str, str]]:
        return [(e.id, e.label) for e in entries]

    @staticmethod
    def _selectable_openai_models(
        models: list[model_catalog.ModelEntry],
        status: str,
    ) -> list[model_catalog.ModelEntry]:
        """Return only GPT rows proven by the current App Server account.

        ``chatgpt-fallback`` rows are useful catalog diagnostics, but they are
        curated rather than account-bound and therefore cannot authorize a
        selectable model.
        """
        return list(models) if status == "app-server" else []

    def _initial_model_choices(self, selected_model: str) -> list[tuple[str, str]]:
        choices = self._entry_pairs(list(model_catalog.FALLBACK_ANTHROPIC))
        google_entries, _ = model_catalog.google_entries(cached_only=True)
        if google_entries:
            choices.extend(self._entry_pairs(google_entries))
        muse_entries, muse_status = model_catalog.muse_entries(cached_only=True)
        if muse_entries and muse_status == "muse-serve":
            choices.extend(self._entry_pairs(muse_entries))
        selected_model = model_catalog.picker_model_id(
            selected_model, (model_id for model_id, _label in choices),
        )
        if (
            selected_model
            and model_catalog.provider_for(selected_model)
            not in {model_catalog.PROVIDER_OPENAI, model_catalog.PROVIDER_GOOGLE, model_catalog.PROVIDER_MUSE, model_catalog.PROVIDER_KIMI}
            and all(model_id != selected_model for model_id, _label in choices)
        ):
            choices.insert(0, (selected_model, selected_model.removesuffix("[1m]")))
        return choices

    def _hidden_models(self) -> set[str]:
        stored = ui_state_store().get(HIDDEN_MODELS_KEY, []) or []
        return {str(item) for item in stored if isinstance(item, str)}

    def _set_model_choices(self, choices: list[tuple[str, str]]) -> None:
        if not choices:
            choices = self._initial_model_choices(self._selected_model_id)
        # One row per model id, first wins — async provider reloads merge
        # overlapping lists and used to render the same model twice.
        seen_ids: set[str] = set()
        deduped: list[tuple[str, str]] = []
        for model_id, label in choices:
            if model_id in seen_ids:
                continue
            seen_ids.add(model_id)
            deduped.append((model_id, label))
        # The unfiltered master backs the Shown-models list (restore path)
        # and reload merges; the combo renders the hidden-filtered view.
        self._all_model_choices = deduped
        self._selected_model_id = model_catalog.picker_model_id(
            self._selected_model_id, seen_ids,
        )
        hidden = SettingsDialog._hidden_models(self)
        choices = [
            choice for choice in deduped
            if choice[0] not in hidden or choice[0] in (self._selected_model_id, "")
        ] or deduped
        self._model_choices = SettingsDialog._with_saved_default_row(
            self._selected_model_id, choices
        )
        model_model = Gtk.StringList()
        for _key, label in self._model_choices:
            model_model.append(label)
        # Replacing the list emits selection changes, including an intermediate
        # first-row selection. Publish only the final selection, and never as
        # a user pick.
        self._applying_model_choices = True
        try:
            with self._model_row.freeze_notify():
                self._model_row.set_model(model_model)
                SettingsDialog._sync_model_row_selection(self)
        finally:
            self._applying_model_choices = False

    @staticmethod
    def _is_native_catalog_model(model_id: str) -> bool:
        return model_catalog.provider_for(model_id) in {
            model_catalog.PROVIDER_OPENAI,
            model_catalog.PROVIDER_GOOGLE,
            model_catalog.PROVIDER_MUSE,
            model_catalog.PROVIDER_KIMI,
        }

    @staticmethod
    def _saved_default_placeholder(model_id: str) -> str:
        return f"{model_id} (saved default, not in the current list)"

    @staticmethod
    def _with_saved_default_row(
        selected: str, choices: list[tuple[str, str]]
    ) -> list[tuple[str, str]]:
        """Keep the saved default on screen even when this list lacks it.

        A GPT/Gemini/Muse/Kimi default absent from the list (its provider's
        catalog has not landed, or no longer offers it) gets a placeholder row
        that only means "keep the saved default"; choosing it changes nothing.
        It is never replaced by row 0: the Google/Muse/Kimi/OpenRouter lists
        land before Codex's, and that swap is what turned a saved GPT default
        into Fable on the next Save.
        """
        if not selected or any(model_id == selected for model_id, _label in choices):
            return choices
        if SettingsDialog._is_native_catalog_model(selected):
            label = SettingsDialog._saved_default_placeholder(selected)
        else:
            label = selected.removesuffix("[1m]")
        return [(selected, label), *choices]

    def _sync_model_row_selection(self) -> None:
        midx = next(
            (
                i
                for i, (model_id, _label) in enumerate(self._model_choices)
                if model_id == self._selected_model_id
            ),
            0,
        )
        self._model_row.set_selected(midx)
        label = self._model_choices[midx][1] if self._model_choices else ""
        if label == SettingsDialog._saved_default_placeholder(self._selected_model_id):
            self._model_row.set_subtitle(
                "Not offered by the loaded model lists yet — it stays the "
                "default for new chats unless you pick another model"
            )
        else:
            self._model_row.set_subtitle("Default model for new chats")

    # ── page 1: account + defaults ──────────────────────────────────────

    def _build_accounts_page(self) -> None:
        """Every provider's sign-in on one page: who, how, and a way to change it."""
        page = Adw.PreferencesPage()
        page.set_title("Accounts")
        page.set_icon_name("avatar-default-symbolic")
        self.add(page)

        group = Adw.PreferencesGroup()
        group.set_title("Signed-in accounts")
        group.set_description(
            "Each provider's own CLI keeps its sign-in; Helios keeps no copy. "
            "Account status updates when the provider finishes. "
            "Use refresh to check for changes made outside Helios."
        )
        refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh.add_css_class("flat")
        refresh.set_tooltip_text("Refresh account status")
        refresh.set_valign(Gtk.Align.CENTER)
        refresh.connect("clicked", lambda *_: self._reload_accounts())
        group.set_header_suffix(refresh)
        page.add(group)

        self._account_rows: dict[str, tuple[Adw.ActionRow, Gtk.Box]] = {}
        self._account_seen: dict[str, tuple[bool, str]] = {}
        self._account_reads: dict[str, object] = {}
        self._account_watches: dict[str, tuple[tempfile.TemporaryDirectory, Gio.FileMonitor]] = {}
        for provider in accounts.PROVIDERS:
            row = Adw.ActionRow()
            row.set_title(model_catalog.PROVIDER_LABELS.get(provider, provider))
            row.set_subtitle("Checking…")
            row.set_subtitle_selectable(True)
            buttons = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
            row.add_suffix(buttons)
            group.add(row)
            self._account_rows[provider] = (row, buttons)

    def _reload_accounts(self) -> None:
        for provider in self._account_rows:
            self._reload_account(provider)

    def _reload_account(self, provider: str) -> None:
        row, buttons = self._account_rows[provider]
        row.set_subtitle("Checking…")
        self._set_account_buttons(buttons, ())
        request = object()
        self._account_reads[provider] = request

        def apply(result) -> None:
            if self._account_reads.get(provider) is request:
                self._apply_account(result)

        self._run_async(lambda: accounts.read(provider), apply)

    def _apply_account(self, account) -> None:
        if self._closed or not isinstance(account, accounts.Account):
            return
        row, buttons = self._account_rows[account.provider]
        if account.signed_in:
            row.set_subtitle(" · ".join(
                bit for bit in (account.identity or "Signed in", account.detail) if bit
            ))
        else:
            row.set_subtitle(account.error or (
                "Not signed in" if account.provider in accounts.TERMINAL_PROVIDERS
                else "No API key"
            ))
        provider = account.provider
        if provider not in accounts.TERMINAL_PROVIDERS:
            def _open_openrouter(*_args) -> None:
                self.set_visible_page(self._providers_page)
                exp = getattr(self, "_or_expander", None)
                if exp is not None:
                    exp.set_expanded(True)

            actions = (("Manage key…", "", _open_openrouter),)
        elif account.signed_in:
            actions = (
                ("Switch account…", "", lambda *_: self._on_account_action(provider, "switch")),
                ("Sign out", "", lambda *_: self._on_account_action(provider, "sign-out")),
            )
        else:
            actions = (
                ("Sign in…", "suggested-action",
                 lambda *_: self._on_account_action(provider, "sign-in")),
            )
        self._set_account_buttons(buttons, actions)
        # A changed identity means a changed model catalog: refresh the app's
        # pickers and this dialog's provider details.
        seen = (account.signed_in, account.identity)
        previous = self._account_seen.get(provider)
        self._account_seen[provider] = seen
        if previous is not None and previous != seen:
            if self._codex_credentials_changed is not None:
                self._codex_credentials_changed()
            refresh = {
                model_catalog.PROVIDER_OPENAI: lambda: self._reload_codex(force_models=True),
                model_catalog.PROVIDER_GOOGLE: lambda: self._reload_google(force=True),
                model_catalog.PROVIDER_MUSE: lambda: self._reload_muse(force=True),
                model_catalog.PROVIDER_KIMI: lambda: self._reload_kimi(force=True),
            }.get(provider)
            if refresh is not None:
                refresh()

    @staticmethod
    def _set_account_buttons(box: Gtk.Box, actions) -> None:
        while (child := box.get_first_child()) is not None:
            box.remove(child)
        for label, css, handler in actions:
            button = Gtk.Button.new_with_label(label)
            if css:
                button.add_css_class(css)
            button.connect("clicked", handler)
            box.append(button)

    def _on_account_action(self, provider: str, action: str) -> None:
        directory = None
        try:
            directory = tempfile.TemporaryDirectory(
                prefix="helios-auth-", dir=GLib.get_user_runtime_dir()
            )
            monitor = Gio.File.new_for_path(directory.name).monitor_directory(
                Gio.FileMonitorFlags.NONE, None
            )
        except (OSError, GLib.Error):
            if directory is not None:
                directory.cleanup()
            ok, message = accounts.launch(provider, action)
            row, _buttons = self._account_rows[provider]
            row.set_subtitle("Refresh account status when the provider finishes." if ok else message)
            return

        completion = Path(directory.name) / "finished"

        def on_changed(watch, file, _other_file, _event) -> None:
            active_watch = self._account_watches.get(provider)
            if active_watch is None or active_watch[1] is not watch:
                return
            if file.get_path() == str(completion) and completion.exists():
                self._stop_account_watch(provider)
                self._reload_account(provider)

        monitor.connect("changed", on_changed)
        ok, message = accounts.launch(provider, action, completion=completion)
        row, _buttons = self._account_rows[provider]
        if not ok:
            monitor.cancel()
            directory.cleanup()
            row.set_subtitle(message)
            return
        self._stop_account_watch(provider)
        self._account_watches[provider] = (directory, monitor)
        self._account_reads.pop(provider, None)
        row.set_subtitle(message)

    def _stop_account_watch(self, provider: str) -> None:
        watch = self._account_watches.pop(provider, None)
        if watch is not None:
            directory, monitor = watch
            monitor.cancel()
            directory.cleanup()

    def _build_settings_page(self, permission_mode: str, model: str) -> None:
        page = Adw.PreferencesPage()
        page.set_title("Settings")
        page.set_icon_name("emblem-system-symbolic")
        self.add(page)


        # --- Defaults ----------------------------------------------------
        defaults_group = Adw.PreferencesGroup()
        defaults_group.set_title("Defaults")
        defaults_group.set_description(
            "The model and safe permission mode are starting defaults. Use the "
            "Execution control beside the composer for the current conversation."
        )
        page.add(defaults_group)

        self._perm_row = Adw.ComboRow()
        self._perm_row.set_title("Default permissions")
        perm_model = Gtk.StringList()
        for _key, label, _desc in PERMISSION_MODES:
            perm_model.append(label)
        self._perm_row.set_model(perm_model)
        idx = next(
            (i for i, (k, _l, _d) in enumerate(PERMISSION_MODES) if k == permission_mode),
            0,
        )
        self._perm_row.set_selected(idx)
        self._perm_row.set_subtitle(self._permission_subtitle(idx))
        self._perm_row.connect("notify::selected", self._on_perm_changed)
        defaults_group.add(self._perm_row)

        self._model_row = Adw.ComboRow()
        # The combined catalog runs to hundreds of rows; without search the
        # default-model combo is scroll-only. Guarded for older libadwaita.
        if hasattr(self._model_row, "set_enable_search"):
            self._model_row.set_enable_search(True)
        self._model_row.set_title("Model")
        self._model_row.set_subtitle("Loading available models…")
        model_model = Gtk.StringList()
        for _key, label in self._model_choices:
            model_model.append(label)
        self._model_row.set_model(model_model)
        self._selected_model_id = model
        self._sync_model_row_selection()
        self._model_row.connect("notify::selected", self._on_model_changed)
        defaults_group.add(self._model_row)

        self._cwd_row = Adw.ActionRow()
        self._cwd_row.set_title("Default working directory")
        self._cwd_row.set_subtitle_selectable(True)
        choose_cwd = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        choose_cwd.add_css_class("flat")
        choose_cwd.set_tooltip_text("Choose the working directory for new chats")
        choose_cwd.set_valign(Gtk.Align.CENTER)
        choose_cwd.connect("clicked", self._on_pick_default_cwd)
        self._cwd_row.add_suffix(choose_cwd)
        self._cwd_row.set_activatable_widget(choose_cwd)
        self._refresh_cwd_row()
        defaults_group.add(self._cwd_row)

        # --- Appearance (applied immediately, persisted in ui-state) ------
        from helios.backend import appearance

        appearance_ui = ui_state_store()
        appearance_group = Adw.PreferencesGroup()
        appearance_group.set_title("Appearance")
        page.add(appearance_group)

        theme_row = Adw.ComboRow()
        theme_row.set_title("Theme")
        theme_row.set_subtitle(
            "Automatic follows your system's dark-style setting; "
            "Light and Dark override it."
        )
        theme_model = Gtk.StringList()
        for _theme_label, _theme_value in appearance.SCHEME_CHOICES:
            theme_model.append(_theme_label)
        theme_row.set_model(theme_model)
        _saved_scheme = appearance.normalize_scheme(
            appearance_ui.get(appearance.UI_STATE_KEY, "auto")
        )
        theme_row.set_selected(
            next(
                (
                    i
                    for i, (_l, v) in enumerate(appearance.SCHEME_CHOICES)
                    if v == _saved_scheme
                ),
                0,
            )
        )

        def _on_theme_changed(row, _p) -> None:
            sel = row.get_selected()
            if 0 <= sel < len(appearance.SCHEME_CHOICES):
                value = appearance.SCHEME_CHOICES[sel][1]
                appearance_ui.set(appearance.UI_STATE_KEY, value)
                from helios.app import apply_color_scheme

                apply_color_scheme(value)

        theme_row.connect("notify::selected", _on_theme_changed)
        appearance_group.add(theme_row)

        glass_row = Adw.SwitchRow()
        glass_row.set_title("Translucent sessions sidebar")
        glass_row.set_subtitle(
            "Lets the desktop show through behind the session list. Needs a "
            "compositor blur: Blur My Shell → Applications, allowing "
            f"{APP_ID}, and Dynamic opacity OFF — it hides the blur on whichever "
            "window has focus, which is always this one while you are using it."
        )
        if MAC:
            glass_row.set_title("Translucent conversation")
            glass_row.set_subtitle(
                "The desktop shows through behind the conversation too, not only the session list."
            )
        glass_row.set_visible(not WINDOWS)  # nothing there blurs what is behind a GTK window
        glass_row.set_active(
            appearance.normalize_glass(
                appearance_ui.get(appearance.GLASS_UI_STATE_KEY, False)
            )
        )

        def _on_glass_changed(row, _p) -> None:
            value = row.get_active()
            appearance_ui.set(appearance.GLASS_UI_STATE_KEY, value)
            # Apply to the live window rather than waiting for a restart. The
            # dialog is transient-for the main window, so that is the root.
            from helios.app import apply_glass

            window = self.get_root()
            transient = getattr(window, "get_transient_for", None)
            target = transient() if transient is not None else None
            apply_glass(target or window, value)

        glass_row.connect("notify::active", _on_glass_changed)
        appearance_group.add(glass_row)

        # --- Behavior (applied immediately, persisted in ui-state) -------
        behavior = Adw.PreferencesGroup()
        behavior.set_title("Behavior")
        page.add(behavior)
        ui = ui_state_store()

        notify_row = Adw.SwitchRow()
        notify_row.set_title("Notify when a background session finishes")
        notify_row.set_subtitle(
            "Desktop notification when a session you're not viewing completes a turn."
        )
        notify_row.set_active(bool(ui.get("notify_on_finish", True)))
        notify_row.connect(
            "notify::active",
            lambda r, _p: ui.set("notify_on_finish", r.get_active()),
        )
        behavior.add(notify_row)

        if updates.offered():
            update_row = Adw.SwitchRow()
            update_row.set_title("Say when a new version is out")
            update_row.set_subtitle(
                "Asks GitHub for the latest version when Helios starts, at most once a day. "
                "Nothing is downloaded."
            )
            update_row.set_active(updates.enabled())
            update_row.connect(
                "notify::active",
                lambda r, _p: ui.set(updates.ENABLED_KEY, r.get_active()),
            )
            behavior.add(update_row)

        self._title_backend_row = Adw.ComboRow()
        self._title_backend_row.set_title("Title Generation Backend")
        self._title_backend_row.set_subtitle("Select the engine used to generate session titles in the sidebar.")
        self._title_backend_model = Gtk.StringList.new(
            ["First message (no model)", "Ollama", "Built-in Local Engine", "Claude"]
        )
        self._title_backend_row.set_model(self._title_backend_model)

        backend_map = {"first_message": 0, "none": 0, "ollama": 1, "builtin": 2, "claude": 3}
        reverse_map = {0: "first_message", 1: "ollama", 2: "builtin", 3: "claude"}
        current_backend = str(ui.get("title_backend", "first_message") or "first_message")
        self._title_backend_row.set_selected(backend_map.get(current_backend, 0))

        self._title_builtin_model_row = Adw.ComboRow()
        self._title_builtin_model_row.set_title("Built-in Model")
        self._title_builtin_model_list = Gtk.StringList.new(["Qwen 2.5 0.5B", "Llama 3.2 1B", "Phi-3 Mini"])
        self._title_builtin_model_row.set_model(self._title_builtin_model_list)

        builtin_map = {
            "qwen2.5-0.5b": 0, "qwen2.5:0.5b": 0,
            "llama-3.2-1b": 1, "llama3.2:1b": 1,
            "phi-3-mini": 2, "phi3:mini": 2,
        }
        reverse_builtin_map = {0: "qwen2.5-0.5b", 1: "llama-3.2-1b", 2: "phi-3-mini"}
        current_builtin = str(
            ui.get("builtin_title_model") or ui.get("title_builtin_model") or "qwen2.5-0.5b"
        )
        self._title_builtin_model_row.set_selected(builtin_map.get(current_builtin, 0))

        self._title_builtin_model_row.connect(
            "notify::selected",
            lambda r, _p: ui.set(
                "builtin_title_model",
                reverse_builtin_map.get(r.get_selected(), "qwen2.5-0.5b"),
            ),
        )

        behavior.add(self._title_backend_row)
        behavior.add(self._title_builtin_model_row)

        self._ollama_url_row = Adw.EntryRow(title="Ollama server URL")
        self._ollama_url_row.set_text(str(ui.get("ollama_url", ollama_titles.DEFAULT_URL) or ollama_titles.DEFAULT_URL))
        self._ollama_model_row = Adw.EntryRow(title="Title model")
        self._ollama_model_row.set_text(str(ui.get("ollama_title_model", ollama_titles.DEFAULT_MODEL) or ollama_titles.DEFAULT_MODEL))
        behavior.add(self._ollama_url_row)
        behavior.add(self._ollama_model_row)

        self._ollama_status_row = Adw.ActionRow(title="Ollama connection")
        self._ollama_status_row.set_use_markup(False)
        self._ollama_status_row.set_subtitle("Save these settings and check model availability without generating text.")
        self._ollama_check_btn = Gtk.Button(label="Save and check")
        self._ollama_check_btn.set_valign(Gtk.Align.CENTER)
        self._ollama_check_btn.connect("clicked", self._on_ollama_check)
        self._ollama_status_row.add_suffix(self._ollama_check_btn)
        behavior.add(self._ollama_status_row)

        def _update_visibility(*args):
            idx = self._title_backend_row.get_selected()
            is_ollama = idx == 1
            is_builtin = idx == 2
            self._ollama_url_row.set_visible(is_ollama)
            self._ollama_model_row.set_visible(is_ollama)
            self._ollama_status_row.set_visible(is_ollama)
            self._title_builtin_model_row.set_visible(is_builtin)
            ui.set("title_backend", reverse_map.get(idx, "first_message"))

        self._title_backend_row.connect("notify::selected", _update_visibility)
        _update_visibility()
        for row in (self._ollama_url_row, self._ollama_model_row):
            row.connect("changed", self._on_ollama_inputs_changed)

        pool_row = Adw.SwitchRow()
        pool_row.set_title("Show other machines' sessions")
        pool_row.set_subtitle(
            "List read-only sessions synced from other hosts in the shared "
            "session pool (view-only — they can't be resumed here)."
        )
        pool_row.set_active(bool(ui.get("show_pool_sessions", False)))

        def _on_pool_toggle(r, _p) -> None:
            ui.set("show_pool_sessions", r.get_active())
            self.emit("pool-visibility-changed")

        pool_row.connect("notify::active", _on_pool_toggle)
        behavior.add(pool_row)
        self._pool_row = pool_row

        # --- Diagnostics: where to find logs for a bug report ---
        diag = Adw.PreferencesGroup()
        diag.set_title("Diagnostics")
        page.add(diag)
        log_path = log_file_path()
        log_row = Adw.ActionRow()
        log_row.set_title("Log file")
        log_row.set_subtitle(str(log_path))
        log_row.set_subtitle_selectable(True)
        open_log_btn = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        open_log_btn.set_tooltip_text("Open log folder")
        open_log_btn.set_valign(Gtk.Align.CENTER)
        open_log_btn.add_css_class("flat")

        def _open_log_folder(_btn) -> None:
            uri = GLib.filename_to_uri(str(log_path.parent), None)
            launcher = Gtk.UriLauncher.new(uri)
            launcher.launch(self.get_root(), None, None)

        open_log_btn.connect("clicked", _open_log_folder)
        log_row.add_suffix(open_log_btn)
        diag.add(log_row)

        # The Save button floats over the page's bottom-left corner (see
        # _install_floating_save), so it never needs a scroll to reach. This
        # spacer keeps the last row from ending up underneath it.
        clearance = Adw.PreferencesGroup()
        spacer = Gtk.Box()
        spacer.set_size_request(-1, 40)
        clearance.add(spacer)
        page.add(clearance)
        self._settings_page = page
        save_btn = Gtk.Button(label="Save chat defaults")
        save_btn.add_css_class("suggested-action")
        save_btn.add_css_class("pill")
        save_btn.add_css_class("helios-floating-save")
        save_btn.connect("clicked", self._on_save)
        self._save_btn = save_btn

    def _install_floating_save(self) -> None:
        """Pin "Save chat defaults" to the bottom-left of the Settings page.

        The page scrolls; the button used to sit at its very end. The
        dialog's content goes under an overlay, and the button is shown
        only while the Settings page is the one on screen.
        """
        button = self._save_btn
        button.set_halign(Gtk.Align.START)
        button.set_valign(Gtk.Align.END)
        button.set_margin_start(18)
        button.set_margin_bottom(16)
        content = self.get_child()
        if content is None:
            # Unknown dialog internals: fall back to the end of the page.
            group = Adw.PreferencesGroup()
            group.add(button)
            self._settings_page.add(group)
            return
        self.set_child(None)
        overlay = Gtk.Overlay()
        overlay.set_child(content)
        overlay.add_overlay(button)
        self.set_child(overlay)

        def sync(*_args) -> None:
            button.set_visible(self.get_visible_page() is self._settings_page)

        self.connect("notify::visible-page", sync)
        sync()

        # Narrow windows turn the dialog into a bottom sheet with the page
        # switcher in a bar along the bottom; the overlay spans it, so lift
        # the button above that bar while it is revealed.
        watched: list = []

        def lift(*_args) -> None:
            shown = [bar for bar in watched if bar.get_reveal()]
            extra = max((bar.get_height() for bar in shown), default=0)
            if shown and extra <= 0:
                extra = 46
            button.set_margin_bottom(16 + extra)

        def watch(*_args) -> None:
            for bar in _descendants(content, Adw.ViewSwitcherBar):
                if bar not in watched:
                    watched.append(bar)
                    bar.connect("notify::reveal", lambda *_a: GLib.idle_add(_once, lift))
            lift()

        self.connect("map", watch)

    def _refresh_cwd_row(self) -> None:
        """Show the resolved directory, including HOME's read-only clamp.

        `$HOME` is where this lands with no setting saved, and it is silently
        clamped to read-only below the UI layer — which reads as "Helios won't
        edit anything" rather than "your workspace is wrong". Name it here.
        """

        resolved = default_cwd()
        if is_home_cwd(resolved):
            self._cwd_row.set_subtitle(
                f"{resolved} — HOME is read-only. New chats can inspect and "
                "answer; choose another directory to let them make changes."
            )
        else:
            self._cwd_row.set_subtitle(resolved)

    def _on_pick_default_cwd(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("Choose the default working directory for new chats")
        dialog.set_modal(True)

        def on_pick(dlg, result) -> None:
            try:
                folder = dlg.select_folder_finish(result)
            except GLib.Error:
                return  # user cancelled
            path = folder.get_path() if folder is not None else None
            if not path:
                return
            ui_state_store().set(DEFAULT_CWD_KEY, path)
            self._refresh_cwd_row()

        # Pin the dialog across the async call — see the composer's attach flow.
        self._cwd_dialog = dialog
        # An Adw.Dialog's root is the window it was presented in, but only once
        # presented; select_folder wants a Gtk.Window or None, so don't hand it
        # whatever else get_root() returns.
        root = self.get_root()
        dialog.select_folder(root if isinstance(root, Gtk.Window) else None, None, on_pick)

    def _on_perm_changed(self, *_args) -> None:
        idx = self._perm_row.get_selected()
        if 0 <= idx < len(PERMISSION_MODES):
            self._perm_row.set_subtitle(self._permission_subtitle(idx))

    @staticmethod
    def _permission_subtitle(idx: int) -> str:
        safe_idx = idx if 0 <= idx < len(PERMISSION_MODES) else 0
        key, _label, description = PERMISSION_MODES[safe_idx]
        prefix = "⚠ " if key == "bypassPermissions" else ""
        return f"{prefix}{_DEFAULT_PERMISSION_SCOPE} {description}"

    def _on_save(self, *_args) -> None:
        perm = PERMISSION_MODES[self._perm_row.get_selected()][0]
        self.emit("apply", perm, self._selected_model_id)

    def _on_model_changed(self, *_args) -> None:
        if getattr(self, "_applying_model_choices", False):
            return
        idx = self._model_row.get_selected()
        if 0 <= idx < len(self._model_choices):
            model_id = self._model_choices[idx][0]
            changed = model_id != self._selected_model_id
            self._selected_model_id = model_id
            self._model_row.set_subtitle("Default model for new chats")
            if changed:
                # Saved on pick, like the working directory beside it: the
                # Save button sits at the bottom of the page, and closing the
                # dialog after choosing a model used to discard the choice.
                self.emit("default-model-changed", model_id)

    # ── page 2: providers ───────────────────────────────────────────────

    def _build_providers_page(self) -> None:
        page = Adw.PreferencesPage()
        page.set_name("providers")
        page.set_title("Providers")
        page.set_icon_name("network-server-symbolic")
        self.add(page)
        self._providers_page = page

        providers_group = Adw.PreferencesGroup()
        providers_group.set_title("Providers")
        providers_group.set_description(
            "Model catalogs and optional API keys. Manage CLI sign-in on Accounts."
        )
        page.add(providers_group)

        refresh_all = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_all.add_css_class("flat")
        refresh_all.set_tooltip_text("Refresh all provider statuses and model catalogs")
        refresh_all.set_valign(Gtk.Align.CENTER)
        refresh_all.connect("clicked", lambda *_: self._refresh_all_providers())
        providers_group.set_header_suffix(refresh_all)

        # 1. Claude
        self._claude_expander = Adw.ExpanderRow(title="Claude")
        self._claude_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self._claude_icon.add_css_class("dim-label")
        self._claude_expander.add_prefix(self._claude_icon)
        binary_row = Adw.ActionRow(title="CLI binary")
        bin_icon = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        bin_icon.add_css_class("dim-label")
        binary_row.add_prefix(bin_icon)
        try:
            from helios.backend.claude_binary import find_claude_binary

            binary = find_claude_binary()
            binary_row.set_subtitle(str(binary.path))
            source_badge = Gtk.Label(label=binary.source)
            source_badge.add_css_class("caption")
            source_badge.add_css_class("dim-label")
            source_badge.set_valign(Gtk.Align.CENTER)
            source_badge.set_tooltip_text(
                "Binary source: env override, PATH, standalone install, or IDE bundle."
            )
            binary_row.add_suffix(source_badge)
            self._claude_expander.set_subtitle("Loading models…")
            self._set_icon_state(self._claude_icon, "object-select-symbolic", "success")
        except Exception:
            binary_row.set_subtitle("Not found — set $HELIOS_CLAUDE_BINARY")
            self._claude_expander.set_subtitle("CLI not found")
            self._set_icon_state(self._claude_icon, "dialog-warning-symbolic", "warning")
        binary_row.set_subtitle_selectable(True)
        self._claude_expander.add_row(binary_row)

        self._claude_catalog_row = Adw.ActionRow(title="Model catalog")
        self._claude_catalog_row.set_subtitle("Loading Claude models…")
        claude_cat_icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        claude_cat_icon.add_css_class("dim-label")
        self._claude_catalog_row.add_prefix(claude_cat_icon)
        self._claude_expander.add_row(self._claude_catalog_row)
        providers_group.add(self._claude_expander)

        # 2. GPT (Codex)
        self._codex_expander = Adw.ExpanderRow(title="GPT (Codex)", subtitle="Checking…")
        self._codex_icon = Gtk.Image.new_from_icon_name("content-loading-symbolic")
        self._codex_icon.add_css_class("dim-label")
        self._codex_expander.add_prefix(self._codex_icon)

        self._codex_status_row = Adw.ActionRow(title="Checking…")
        self._codex_expander.add_row(self._codex_status_row)

        self._codex_catalog_row = Adw.ActionRow(title="Model catalog")
        self._codex_catalog_row.set_subtitle("Loading Codex capabilities…")
        codex_cat_icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        codex_cat_icon.add_css_class("dim-label")
        self._codex_catalog_row.add_prefix(codex_cat_icon)
        self._codex_expander.add_row(self._codex_catalog_row)

        self._key_row = Adw.PasswordEntryRow()
        self._key_row.set_title("OpenAI API key (optional)")
        self._key_row.set_tooltip_text(
            "Stored directly by `codex login`; Helios keeps no copy. ChatGPT sign-in works without a key."
        )
        self._key_row.set_show_apply_button(True)
        self._key_row.connect("apply", self._on_key_apply)
        self._codex_expander.add_row(self._key_row)
        providers_group.add(self._codex_expander)

        # 3. Gemini
        self._google_expander = Adw.ExpanderRow(title="Gemini", subtitle="Checking…")
        self._google_icon = Gtk.Image.new_from_icon_name("content-loading-symbolic")
        self._google_icon.add_css_class("dim-label")
        self._google_expander.add_prefix(self._google_icon)

        self._google_status_row = Adw.ActionRow(title="Checking…")
        self._google_expander.add_row(self._google_status_row)

        self._google_catalog_row = Adw.ActionRow(title="Model catalog")
        self._google_catalog_row.set_subtitle("Loading Google models…")
        google_cat_icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        google_cat_icon.add_css_class("dim-label")
        self._google_catalog_row.add_prefix(google_cat_icon)
        self._google_expander.add_row(self._google_catalog_row)
        providers_group.add(self._google_expander)

        # 4. Muse
        self._muse_expander = Adw.ExpanderRow(title="Muse", subtitle="Checking…")
        self._muse_icon = Gtk.Image.new_from_icon_name("content-loading-symbolic")
        self._muse_icon.add_css_class("dim-label")
        self._muse_expander.add_prefix(self._muse_icon)

        self._muse_status_row = Adw.ActionRow(title="Checking…")
        self._muse_expander.add_row(self._muse_status_row)

        self._muse_catalog_row = Adw.ActionRow(title="Model catalog")
        self._muse_catalog_row.set_subtitle("Loading Muse models…")
        muse_cat_icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        muse_cat_icon.add_css_class("dim-label")
        self._muse_catalog_row.add_prefix(muse_cat_icon)
        self._muse_expander.add_row(self._muse_catalog_row)

        self._muse_key_row = Adw.PasswordEntryRow()
        self._muse_key_row.set_title("Meta API key (optional)")
        self._muse_key_row.set_tooltip_text(
            "Stored by `muse auth set`; Helios keeps no copy. META_API_KEY in the environment takes precedence."
        )
        self._muse_key_row.set_show_apply_button(True)
        self._muse_key_row.connect("apply", self._on_muse_key_apply)
        self._muse_expander.add_row(self._muse_key_row)
        providers_group.add(self._muse_expander)

        # 5. Kimi
        self._kimi_expander = Adw.ExpanderRow(title="Kimi", subtitle="Checking…")
        self._kimi_icon = Gtk.Image.new_from_icon_name("content-loading-symbolic")
        self._kimi_icon.add_css_class("dim-label")
        self._kimi_expander.add_prefix(self._kimi_icon)

        self._kimi_status_row = Adw.ActionRow(title="Checking…")
        self._kimi_expander.add_row(self._kimi_status_row)

        self._kimi_catalog_row = Adw.ActionRow(title="Model catalog")
        self._kimi_catalog_row.set_subtitle("Loading Kimi models…")
        kimi_cat_icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        kimi_cat_icon.add_css_class("dim-label")
        self._kimi_catalog_row.add_prefix(kimi_cat_icon)
        self._kimi_expander.add_row(self._kimi_catalog_row)
        providers_group.add(self._kimi_expander)

        # 6. OpenRouter
        self._or_expander = Adw.ExpanderRow(title="OpenRouter", subtitle="No API key")
        self._or_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        self._or_icon.add_css_class("dim-label")
        self._or_expander.add_prefix(self._or_icon)

        self._or_key_row = Adw.PasswordEntryRow()
        self._or_key_row.set_title("OpenRouter API key (sk-or-…)")
        self._or_key_row.set_show_apply_button(True)
        self._or_key_row.connect("apply", self._on_or_key_apply)
        self._or_expander.add_row(self._or_key_row)

        self._or_status_row = Adw.ActionRow(title="Key not set")
        self._or_status_row.set_subtitle("Add an API key to enable OpenRouter models.")
        self._or_remove_btn = Gtk.Button(label="Remove key")
        self._or_remove_btn.add_css_class("flat")
        self._or_remove_btn.set_valign(Gtk.Align.CENTER)
        self._or_remove_btn.set_visible(False)
        self._or_remove_btn.connect("clicked", lambda *_: self._on_or_key_remove())
        self._or_status_row.add_suffix(self._or_remove_btn)
        self._or_expander.add_row(self._or_status_row)

        self._or_catalog_row = Adw.ActionRow(title="Model catalog")
        self._or_catalog_row.set_subtitle("Not loaded yet.")
        or_cat_icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        or_cat_icon.add_css_class("dim-label")
        self._or_catalog_row.add_prefix(or_cat_icon)
        self._or_expander.add_row(self._or_catalog_row)
        providers_group.add(self._or_expander)

        # Compact Model Picker group (includes collapsible OpenRouter shortlist)
        self._build_model_picker_group(page)

    @staticmethod
    def _set_icon_state(image: Gtk.Image, icon_name: str, css: str) -> None:
        image.set_from_icon_name(icon_name)
        for c in ("success", "warning", "error", "dim-label"):
            image.remove_css_class(c)
        image.add_css_class(css)

    def _refresh_all_providers(self) -> None:
        self._reload_codex(force_models=True)
        self._reload_google(force=True)
        self._reload_muse(force=True)
        self._reload_kimi(force=True)
        self._reload_openrouter()

    def _reload_kimi(self, *, force: bool = False) -> None:
        self._kimi_status_row.set_title("Checking…")
        self._kimi_status_row.set_subtitle("")
        if hasattr(self, "_kimi_expander"):
            self._kimi_expander.set_subtitle("Checking…")
        self._set_kimi_icon("content-loading-symbolic", "dim-label")

        def work():
            from helios.backend import kimi_env
            from helios.backend.kimi_binary import kimi_version
            auth = kimi_env.fetch_auth_status(force=force)
            models, status = model_catalog.kimi_entries(auth=auth)
            return auth, models, status, kimi_version()

        def on_done(result):
            if self._closed or isinstance(result, Exception):
                return
            auth, models, status, version = result
            if auth.ok and auth.logged_in:
                self._kimi_status_row.set_title("Kimi Code membership verified")
                self._kimi_status_row.set_subtitle(f"CLI {version}" if version else "Managed subscription")
                self._set_kimi_icon("object-select-symbolic", "success")
                summary = f"Signed in · {len(models)} models" if models else "Signed in"
            else:
                self._kimi_status_row.set_title("Kimi unavailable")
                self._kimi_status_row.set_subtitle(auth.error or "Sign in on Accounts, then refresh.")
                self._set_kimi_icon("dialog-warning-symbolic", "warning")
                summary = "Not signed in"
            if hasattr(self, "_kimi_expander"):
                self._kimi_expander.set_subtitle(summary)
            self._kimi_catalog_row.set_subtitle(
                f"{len(models)} models ({', '.join(m.id for m in models[:3])})"
                if models else "No verified model catalog available."
            )
            other_choices = [choice for choice in getattr(self, "_all_model_choices", self._model_choices)
                             if model_catalog.provider_for(choice[0]) != model_catalog.PROVIDER_KIMI]
            self._set_model_choices(other_choices + self._entry_pairs(models))

        self._run_async(work, on_done)

    def _set_kimi_icon(self, icon_name: str, css: str) -> None:
        self._set_icon_state(self._kimi_icon, icon_name, css)

    def _reload_google(self, *, force: bool = False) -> None:
        self._google_status_row.set_title("Checking…")
        self._google_status_row.set_subtitle("")
        if hasattr(self, "_google_expander"):
            self._google_expander.set_subtitle("Checking…")
        self._set_google_icon("content-loading-symbolic", "dim-label")

        def work():
            from helios.backend import google_env
            auth = google_env.fetch_auth_status(force=force)
            models, status = model_catalog.google_entries(auth=auth)
            return auth, models, status

        def on_done(result):
            if self._closed or isinstance(result, Exception):
                return
            auth, models, status = result
            if auth.ok and auth.logged_in:
                self._google_status_row.set_title(
                    f"Signed in as {auth.email}" if auth.email else "Google account verified"
                )
                self._google_status_row.set_subtitle(
                    f"Plan: {auth.plan_name or 'Not reported'} · CLI: {auth.binary_path or 'agy'}"
                )
                self._set_google_icon("object-select-symbolic", "success")
                summary = f"Signed in · {len(models)} models" if models else "Signed in"
            elif auth.ok and models:
                self._google_status_row.set_title("Sign-in not verified")
                self._google_status_row.set_subtitle(auth.auth_warning)
                self._set_google_icon("dialog-warning-symbolic", "warning")
                summary = f"Unverified · {len(models)} models"
            else:
                self._google_status_row.set_title("Google unavailable")
                self._google_status_row.set_subtitle(
                    auth.error or "Sign in on Accounts or check `agy` in a terminal."
                )
                self._set_google_icon("dialog-warning-symbolic", "warning")
                summary = "Unavailable"
            if hasattr(self, "_google_expander"):
                self._google_expander.set_subtitle(summary)

            if models:
                self._google_catalog_row.set_subtitle(
                    f"{len(models)} models ({', '.join(m.id for m in models[:3])})"
                )
            else:
                self._google_catalog_row.set_subtitle("No verified model catalog available.")
            other_choices = [
                choice for choice in getattr(self, "_all_model_choices", self._model_choices)
                if model_catalog.provider_for(choice[0]) != model_catalog.PROVIDER_GOOGLE
            ]
            self._set_model_choices(other_choices + self._entry_pairs(models))

        self._run_async(work, on_done)

    def _reload_muse(self, *, force: bool = False) -> None:
        self._muse_status_row.set_title("Checking…")
        self._muse_status_row.set_subtitle("")
        if hasattr(self, "_muse_expander"):
            self._muse_expander.set_subtitle("Checking…")
        self._set_muse_icon("content-loading-symbolic", "dim-label")

        def work():
            from helios.backend import muse_env
            from helios.backend.muse_binary import muse_version
            auth = muse_env.fetch_auth_status(force=force)
            models, status = model_catalog.muse_entries(auth=auth)
            return auth, models, status, muse_version()

        def on_done(result):
            if self._closed or isinstance(result, Exception):
                return
            auth, models, status, version = result
            selectable = list(models) if status == "muse-serve" else []
            if auth.ok and auth.logged_in:
                method = {"accountLogin": "Meta account", "apiKey": "API key",
                          "envKey": "META_API_KEY"}.get(auth.state, auth.state)
                self._muse_status_row.set_title(
                    f"Signed in as {auth.label}" if auth.label and "@" in auth.label
                    else "Muse account verified")
                bits = [method] if method else []
                if version:
                    bits.append(f"CLI {version}")
                self._muse_status_row.set_subtitle(" · ".join(bits) or "Signed in")
                self._set_muse_icon("object-select-symbolic", "success")
                summary = f"Signed in · {len(selectable)} models" if selectable else "Signed in"
            elif auth.ok:
                self._muse_status_row.set_title("Not signed in")
                self._muse_status_row.set_subtitle(
                    "Sign in on Accounts, or enter a Meta API key below.")
                self._set_muse_icon("dialog-warning-symbolic", "warning")
                summary = "Not signed in"
            else:
                self._muse_status_row.set_title("Muse unavailable")
                self._muse_status_row.set_subtitle(
                    auth.error or "Install Muse Code, then refresh.")
                self._set_muse_icon("dialog-warning-symbolic", "warning")
                summary = "Unavailable"
            if hasattr(self, "_muse_expander"):
                self._muse_expander.set_subtitle(summary)
            if selectable:
                self._muse_catalog_row.set_subtitle(
                    f"{len(selectable)} models ({', '.join(m.id for m in selectable[:3])})")
            else:
                self._muse_catalog_row.set_subtitle("No verified model catalog available.")
            other_choices = [
                choice for choice in getattr(self, "_all_model_choices", self._model_choices)
                if model_catalog.provider_for(choice[0]) != model_catalog.PROVIDER_MUSE
            ]
            self._set_model_choices(other_choices + self._entry_pairs(selectable))

        self._run_async(work, on_done)

    def _set_muse_icon(self, icon_name: str, css: str) -> None:
        self._set_icon_state(self._muse_icon, icon_name, css)

    def _on_muse_key_apply(self, *_args) -> None:
        key = (self._muse_key_row.get_text() or "").strip()
        if not key:
            return
        self._muse_key_row.set_text("")
        self._muse_key_row.set_sensitive(False)
        self._muse_status_row.set_title("Saving key…")
        self._set_muse_icon("content-loading-symbolic", "dim-label")

        def work():
            from helios.backend import muse_env
            return muse_env.set_api_key(key)

        def on_done(result):
            if self._closed:
                return
            self._muse_key_row.set_sensitive(True)
            if isinstance(result, Exception):
                self._muse_status_row.set_title("Key save failed")
                self._muse_status_row.set_subtitle(str(result))
                self._set_muse_icon("dialog-error-symbolic", "error")
                return
            ok, msg = result
            self._muse_status_row.set_subtitle(msg)
            if ok:
                self._reload_muse(force=True)
                if self._codex_credentials_changed is not None:
                    try:
                        self._codex_credentials_changed()
                    except Exception:
                        pass
            else:
                self._muse_status_row.set_title("Key save failed")
                self._set_muse_icon("dialog-error-symbolic", "error")

        self._run_async(work, on_done)

    def _set_google_icon(self, icon_name: str, css: str) -> None:
        self._set_icon_state(self._google_icon, icon_name, css)

    def _reload_codex(self, *, force_models: bool = False) -> None:
        if self._codex_update_running:
            return
        self._codex_generation += 1
        generation = self._codex_generation
        self._codex_status_row.set_title("Checking…")
        self._codex_status_row.set_subtitle("")
        if hasattr(self, "_codex_expander"):
            self._codex_expander.set_subtitle("Checking…")
        self._set_codex_icon("content-loading-symbolic", "dim-label")

        def work() -> tuple:
            auth = codex_env.fetch_auth_status()
            version = codex_env.codex_version()
            try:
                anthropic = model_catalog.anthropic_entries()
            except Exception:  # noqa: BLE001 — Settings must always retain a picker
                anthropic = list(model_catalog.FALLBACK_ANTHROPIC)
            models, status = model_catalog.openai_entries(
                force=force_models,
                auth=auth,
            )
            return auth, version, anthropic, models, status

        self._run_async(
            work,
            lambda result: self._apply_codex(result, generation=generation),
        )

    def _apply_codex(self, result, *, generation: int | None = None) -> None:
        if (
            self._closed
            or isinstance(result, Exception)
            or self._codex_update_running
            or (generation is not None and generation != self._codex_generation)
        ):
            return
        auth, version, anthropic, models, status = result
        catalog_row = getattr(self, "_claude_catalog_row", None)
        if catalog_row is not None:
            families = [entry.label for entry in anthropic if entry.group == "Latest"]
            catalog_row.set_subtitle(" · ".join(families) or "No Claude models found")
            claude_exp = getattr(self, "_claude_expander", None)
            if claude_exp is not None and families:
                claude_exp.set_subtitle(f"{len(families)} current families")
        selectable_models = SettingsDialog._selectable_openai_models(models, status)
        google, _ = model_catalog.google_entries(cached_only=True)
        muse_rows, muse_status = model_catalog.muse_entries(cached_only=True)
        muse_selectable = muse_rows if muse_status == "muse-serve" else []
        kimi_choices = [
            choice for choice in getattr(self, "_all_model_choices", getattr(self, "_model_choices", []))
            if model_catalog.provider_for(choice[0]) == model_catalog.PROVIDER_KIMI
        ]
        self._set_model_choices(
            self._entry_pairs(anthropic + selectable_models + google + muse_selectable)
            + kimi_choices
        )
        codex_exp = getattr(self, "_codex_expander", None)
        if not auth.ok and not auth.logged_in:
            self._codex_status_row.set_title("Codex CLI not available")
            self._codex_status_row.set_subtitle(auth.detail)
            self._set_codex_icon("dialog-error-symbolic", "error")
            self._codex_catalog_row.set_subtitle("Unavailable until Codex starts")
            if codex_exp is not None:
                codex_exp.set_subtitle("CLI unavailable")
            return
        if not auth.logged_in:
            self._codex_status_row.set_title("Not signed in")
            self._codex_status_row.set_subtitle(
                "Sign in on Accounts, or enter an OpenAI API key below."
            )
            self._set_codex_icon("dialog-warning-symbolic", "warning")
            self._codex_catalog_row.set_subtitle("Sign in to discover models")
            if codex_exp is not None:
                codex_exp.set_subtitle("Not signed in")
            return
        bits = [version or "codex"]
        if selectable_models:
            bits.append(f"{len(selectable_models)} models available")
        elif status == "chatgpt-fallback":
            bits.append("informational catalog fallback; unverified")
        elif status != "app-server":
            bits.append("model list unavailable")
        self._codex_status_row.set_title(auth.detail)
        self._codex_status_row.set_subtitle(" · ".join(bits))
        self._set_codex_icon("object-select-symbolic", "success")
        if codex_exp is not None:
            codex_exp.set_subtitle(
                f"Signed in · {len(selectable_models)} models"
                if selectable_models else "Signed in"
            )

        source_label = {
            "app-server": "Live from Codex App Server",
            "app-server-empty": "Codex App Server returned no usable models",
            "chatgpt-fallback": (
                "Informational fallback · unverified for activation · not selectable"
            ),
            "access_token-catalog-unavailable": "Live account; catalog unavailable",
            "authenticated-catalog-unavailable": "Live account; catalog unavailable",
            "apikey-catalog-unavailable": "Live account; catalog unavailable",
        }.get(status, status or "Unavailable")
        preferred = model_catalog.preferred_openai_model(selectable_models)
        default_entry = next(
            (entry for entry in selectable_models if entry.id == preferred),
            None,
        )
        detail = source_label
        if default_entry is not None:
            detail += f" · Default: {default_entry.label}"
            efforts = [key for key, _desc in default_entry.reasoning_efforts]
            if efforts:
                detail += f" · Reasoning: {' / '.join(efforts)}"
            if default_entry.service_tiers:
                detail += " · Fast tier available"
        self._codex_catalog_row.set_subtitle(detail)

    def _set_codex_icon(self, icon_name: str, css: str) -> None:
        self._set_icon_state(self._codex_icon, icon_name, css)

    def _on_key_apply(self, row: Adw.PasswordEntryRow) -> None:
        key = (row.get_text() or "").strip()
        if not key:
            return
        self._codex_status_row.set_title("Saving key…")
        self._set_codex_icon("content-loading-symbolic", "dim-label")
        row.set_sensitive(False)
        self._codex_update_running = True
        # Invalidate constructor/manual loaders that belong to the old account.
        self._codex_generation += 1

        def runner() -> None:
            result = self._save_codex_api_key(key)
            # Completion is durable: this idle always runs even if the dialog
            # closes, so MainWindow learns that its catalog identity changed.
            GLib.idle_add(self._finish_key_update, result)

        threading.Thread(target=runner, daemon=True).start()

    def _finish_key_update(self, result) -> bool:
        self._codex_update_running = False
        # Invalidate any refresh that was queued during credential rotation.
        self._codex_generation += 1
        mutation_attempted = (
            isinstance(result, tuple)
            and len(result) >= 4
            and result[3] != "active-gpt-sessions"
        )
        if mutation_attempted and self._codex_credentials_changed is not None:
            try:
                self._codex_credentials_changed()
            except Exception:  # noqa: BLE001 — app callback cannot break GTK idle
                pass
        if not self._closed:
            self._apply_key_result(result)
        return False

    # ── OpenRouter key + catalog ─────────────────────────────────────────

    def _on_or_key_apply(self, row: Adw.PasswordEntryRow) -> None:
        key = (row.get_text() or "").strip()
        if not key:
            return
        row.set_sensitive(False)
        self._or_status_row.set_title("Saving…")

        def runner() -> None:
            from helios.backend.openrouter import key as or_key
            try:
                or_key.save_key(key)
                ok = True
            except or_key.KeyValidationError:
                ok = False
            GLib.idle_add(self._finish_or_key_save, ok)

        threading.Thread(target=runner, daemon=True).start()

    def _on_or_key_remove(self) -> None:
        from helios.backend.openrouter import key as or_key

        try:
            or_key.delete_key()
        except Exception:
            pass
        self._reload_openrouter()
        if self._openrouter_credentials_changed is not None:
            try:
                self._openrouter_credentials_changed()
            except Exception:  # noqa: BLE001
                pass

    def _finish_or_key_save(self, ok: bool) -> bool:
        self._or_key_row.set_sensitive(True)
        self._or_key_row.set_text("")
        if not ok:
            self._or_status_row.set_title("Invalid key")
            self._or_status_row.set_subtitle("The key was too short or malformed.")
            self._set_icon_state(self._or_icon, "dialog-error-symbolic", "error")
            return False
        self._reload_openrouter()
        if self._openrouter_credentials_changed is not None:
            try:
                self._openrouter_credentials_changed()
            except Exception:  # noqa: BLE001
                pass
        return False

    # ── Model picker + collapsible OpenRouter shortlist ──────────────────

    def _build_or_picker_expander(self) -> Adw.ExpanderRow:
        exp = Adw.ExpanderRow(title="OpenRouter shortlist")
        exp.set_subtitle("0 models pinned")
        icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        icon.add_css_class("dim-label")
        exp.add_prefix(icon)
        self._or_picker_expander = exp

        self._or_picker_count = Adw.ActionRow()
        self._or_picker_count.set_title("No models selected")
        self._or_picker_count.set_subtitle("Tick models to pin them up front in the chat picker.")
        clear = Gtk.Button(label="Clear")
        clear.add_css_class("flat")
        clear.set_valign(Gtk.Align.CENTER)
        clear.connect("clicked", lambda *_: self._set_or_picked(set()))
        self._or_picker_count.add_suffix(clear)
        exp.add_row(self._or_picker_count)

        search = Gtk.SearchEntry()
        search.set_placeholder_text("Filter OpenRouter models…")
        search.connect("search-changed", lambda e: self._fill_or_picker(e.get_text()))
        search_row = Adw.PreferencesRow()
        search_row.set_activatable(False)
        search.set_margin_top(6)
        search.set_margin_bottom(6)
        search.set_margin_start(6)
        search.set_margin_end(6)
        search_row.set_child(search)
        exp.add_row(search_row)

        self._or_picker_list = Gtk.ListBox()
        self._or_picker_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._or_picker_list.add_css_class("boxed-list")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(180)
        scroller.set_max_content_height(260)
        scroller.set_child(self._or_picker_list)
        list_row = Adw.PreferencesRow()
        list_row.set_activatable(False)
        list_row.set_child(scroller)
        exp.add_row(list_row)

        self._or_picker_entries: list = []
        self._fill_or_picker("")
        self._refresh_or_picker_count()
        return exp

    def _or_picked(self) -> set[str]:
        stored = ui_state_store().get(OPENROUTER_PICKER_KEY, []) or []
        return {str(x) for x in stored if isinstance(x, str)}

    def _set_or_picked(self, ids: set[str]) -> None:
        previous = self._or_picked()
        ui_state_store().set(OPENROUTER_PICKER_KEY, sorted(ids))
        # A model ticked here must show even if it was hidden from the picker;
        # one unticked must leave the picker list even if it was reordered.
        model_picker.sync_openrouter_shortlist(previous, ids)
        self._refresh_or_picker_count()
        if hasattr(self, "_picker_summary_row"):
            self._refresh_picker_summary()

    def _refresh_or_picker_count(self) -> None:
        picked = self._or_picked()
        if picked:
            label = f"{len(picked)} model{'s' if len(picked) != 1 else ''} pinned"
            self._or_picker_count.set_title(label)
            self._or_picker_count.set_subtitle(
                "Shown up front in OpenRouter's chat picker list."
            )
        else:
            label = "No models pinned"
            self._or_picker_count.set_title("No models selected")
            self._or_picker_count.set_subtitle("Tick models to pin them up front in the chat picker.")
        exp = getattr(self, "_or_picker_expander", None)
        if exp is not None:
            exp.set_subtitle(label)

    def _fill_or_picker(self, query: str) -> None:
        if not self._or_picker_entries:
            from helios.backend.openrouter import catalog as or_catalog

            self._or_picker_entries = or_catalog.cached_models()

        while (row := self._or_picker_list.get_first_child()) is not None:
            self._or_picker_list.remove(row)

        picked = self._or_picked()
        needle = (query or "").strip().lower()
        matches = [
            e for e in self._or_picker_entries
            if not needle or needle in e.id.lower() or needle in e.label.lower()
        ]
        if not matches:
            empty = Adw.ActionRow()
            empty.set_title(
                "No models match" if needle else "Catalog not loaded yet"
            )
            empty.set_subtitle(
                "" if needle else "Add an OpenRouter API key above, then refresh."
            )
            self._or_picker_list.append(empty)
            return
        matches.sort(key=lambda e: (e.id not in picked, e.group, e.label.lower()))
        for entry in matches[:_OR_PICKER_ROW_CAP]:
            self._or_picker_list.append(self._or_picker_row(entry, picked))
        if len(matches) > _OR_PICKER_ROW_CAP:
            more = Adw.ActionRow()
            more.set_title(f"…and {len(matches) - _OR_PICKER_ROW_CAP} more")
            more.set_subtitle("Narrow the filter to reach them.")
            self._or_picker_list.append(more)

    def _or_picker_row(self, entry, picked: set[str]) -> Gtk.Widget:
        row = Adw.ActionRow()
        row.set_title(entry.label)
        row.set_subtitle(f"{entry.id} · {entry.description}" if entry.description else entry.id)
        check = Gtk.CheckButton()
        check.set_active(entry.id in picked)
        check.set_valign(Gtk.Align.CENTER)
        check.connect("toggled", self._on_or_pick_toggled, entry.id)
        row.add_prefix(check)
        row.set_activatable_widget(check)
        return row

    def _build_model_picker_group(self, page: Adw.PreferencesPage) -> None:
        group = Adw.PreferencesGroup()
        group.set_title("Model picker")
        group.set_description(
            "Curate models directly in the chat picker, or reset custom order and hidden models here."
        )
        page.add(group)

        self._picker_more_row = Adw.SwitchRow()
        self._picker_more_row.set_title("Show older models")
        self._picker_more_row.set_subtitle(
            "Include a folded “More” section under each provider in the picker."
        )
        self._picker_more_row.set_active(
            bool(ui_state_store().get(PICKER_SHOW_MORE_KEY, False))
        )
        self._picker_more_row.connect(
            "notify::active",
            lambda row, _p: ui_state_store().set(PICKER_SHOW_MORE_KEY, row.get_active()),
        )
        group.add(self._picker_more_row)

        self._picker_summary_row = Adw.ActionRow()
        icon = Gtk.Image.new_from_icon_name("view-list-symbolic")
        icon.add_css_class("dim-label")
        self._picker_summary_row.add_prefix(icon)
        self._picker_reset_btn = Gtk.Button.new_with_label("Reset")
        self._picker_reset_btn.set_valign(Gtk.Align.CENTER)
        self._picker_reset_btn.set_tooltip_text(
            "Show every provider's default list again, in default order"
        )
        self._picker_reset_btn.connect("clicked", lambda *_: self._reset_model_picker())
        self._picker_summary_row.add_suffix(self._picker_reset_btn)
        group.add(self._picker_summary_row)
        self._refresh_picker_summary()

        group.add(self._build_or_picker_expander())

    def _refresh_picker_summary(self) -> None:
        hidden, placed = model_picker.customization_counts()
        if not hidden and not placed:
            self._picker_summary_row.set_title("Default lists")
            self._picker_summary_row.set_subtitle("Nothing hidden, added or reordered.")
            self._picker_reset_btn.set_sensitive(False)
            return
        parts = []
        if hidden:
            parts.append(f"{hidden} hidden")
        if placed:
            parts.append(f"{placed} in your order")
        self._picker_summary_row.set_title("Customized")
        self._picker_summary_row.set_subtitle(" · ".join(parts))
        self._picker_reset_btn.set_sensitive(True)

    def _reset_model_picker(self) -> None:
        model_picker.reset_all()
        self._refresh_picker_summary()
        # Re-render the default-model combo now that nothing is hidden.
        self._set_model_choices(list(getattr(self, "_all_model_choices", self._model_choices)))

    def _on_or_pick_toggled(self, check: Gtk.CheckButton, model_id: str) -> None:
        picked = self._or_picked()
        if check.get_active():
            picked.add(model_id)
        else:
            picked.discard(model_id)
        self._set_or_picked(picked)

    def _reload_openrouter(self) -> None:
        from helios.backend.openrouter import key as or_key

        has_key = bool(or_key.load_key())
        if has_key:
            self._or_status_row.set_title("Key saved")
            self._or_status_row.set_subtitle("OpenRouter chat is enabled.")
            self._set_icon_state(self._or_icon, "object-select-symbolic", "success")
            if hasattr(self, "_or_expander"):
                self._or_expander.set_subtitle("Key saved · loading models…")
        else:
            self._or_status_row.set_title("Key not set")
            self._or_status_row.set_subtitle("Add an API key to enable OpenRouter models.")
            self._set_icon_state(self._or_icon, "dialog-warning-symbolic", "warning")
            if hasattr(self, "_or_expander"):
                self._or_expander.set_subtitle("No API key")
        remove_btn = getattr(self, "_or_remove_btn", None)
        if remove_btn is not None:
            remove_btn.set_visible(has_key)
        self._or_catalog_row.set_subtitle("Loading…" if has_key else "Not loaded.")
        if not has_key:
            return

        def runner() -> None:
            from helios.backend import model_catalog as mc
            entries, status = mc.openrouter_entries(force=True)
            GLib.idle_add(self._apply_or_catalog, entries, status)

        threading.Thread(target=runner, daemon=True).start()

    def _apply_or_catalog(self, entries: list, status: str) -> bool:
        if self._closed:
            return False
        if entries:
            self._or_catalog_row.set_subtitle(
                f"{len(entries)} models available ({status})."
            )
            if hasattr(self, "_or_expander"):
                self._or_expander.set_subtitle(f"Key saved · {len(entries)} models")
        else:
            self._or_catalog_row.set_subtitle(
                f"No models loaded ({status}). Check your connection."
            )
            if hasattr(self, "_or_expander"):
                self._or_expander.set_subtitle("Key saved · catalog unavailable")
        if entries:
            self._or_picker_entries = list(entries)
            self._fill_or_picker("")
        return False

    @staticmethod
    def _save_codex_api_key(key: str) -> tuple[bool, str, list, str]:
        """Change the Codex credential and discover its catalog atomically.

        The shared hub lease prevents a persistent App Server from retaining
        the previous account and prevents a new session from starting midway
        through the update.  Exact credential text is redacted from every
        user-visible failure returned by this boundary.
        """
        key = (key or "").strip()
        try:
            with get_shared_hub().credential_update():
                ok, _detail = codex_env.login_with_api_key(key)
                if not ok:
                    # Codex stderr is untrusted at this credential boundary: a
                    # CLI could echo a full or partial key. Never reflect it.
                    return (
                        False,
                        "Codex rejected the credential. Check the key and try again.",
                        [],
                        "credential-update-failed",
                    )
                try:
                    models, status = model_catalog.openai_entries(force=True)
                except Exception:  # noqa: BLE001 — login already mutated credentials
                    # The durable app callback must still run after a successful
                    # login even if capability discovery fails unexpectedly.
                    models, status = [], "credential-update-catalog-unavailable"
                return (
                    True,
                    "Key saved by Codex's configured credential store.",
                    models,
                    status,
                )
        except CodexCredentialUpdateInUseError as exc:
            return False, str(exc), [], "active-gpt-sessions"
        except Exception:  # noqa: BLE001 — never surface a credential-bearing error
            return False, "Codex credential update failed.", [], "credential-update-error"

    def _apply_key_result(self, result) -> None:
        if self._closed:
            return
        self._key_row.set_sensitive(True)
        if isinstance(result, Exception):
            self._replace_openai_choices([])
            self._codex_status_row.set_title("Key save failed")
            self._codex_status_row.set_subtitle("Codex credential update failed.")
            self._set_codex_icon("dialog-error-symbolic", "error")
            return
        ok, msg, models, status = result
        if not ok:
            blocked = status == "active-gpt-sessions"
            if not blocked:
                # A non-zero CLI exit can still follow a partial credential
                # store mutation. Fail closed in this dialog while the durable
                # app callback re-checks the authoritative account.
                self._replace_openai_choices([])
            self._codex_status_row.set_title(
                "Close active GPT sessions first" if blocked else "Key save failed"
            )
            self._codex_status_row.set_subtitle(msg)
            self._set_codex_icon(
                "dialog-warning-symbolic" if blocked else "dialog-error-symbolic",
                "warning" if blocked else "error",
            )
            return
        self._key_row.set_text("")
        selectable_models = SettingsDialog._selectable_openai_models(models, status)
        self._replace_openai_choices(selectable_models)
        if selectable_models:
            self._codex_status_row.set_title("Signed in")
            self._codex_status_row.set_subtitle(
                f"{msg} {len(selectable_models)} models available."
            )
            self._set_codex_icon("object-select-symbolic", "success")
        elif status == "chatgpt-fallback":
            self._codex_status_row.set_title("Key saved; GPT catalog unverified")
            self._codex_status_row.set_subtitle(
                f"{msg} Curated fallback is informational only; "
                "no GPT models were activated."
            )
            self._set_codex_icon("dialog-warning-symbolic", "warning")
        else:
            self._codex_status_row.set_title("Key saved, but model catalog unavailable")
            self._codex_status_row.set_subtitle(
                f"{status} — Codex could not verify this account's models."
            )
            self._set_codex_icon("dialog-warning-symbolic", "warning")

    def _replace_openai_choices(self, models: list[model_catalog.ModelEntry]) -> None:
        """Replace prior GPT rows with caller-verified App Server entries.

        Callers must pass an empty list for every status except ``app-server``.
        An empty authoritative result clears old-account choices decisively.
        """
        non_openai = [
            pair for pair in self._model_choices
            if model_catalog.provider_for(pair[0]) != model_catalog.PROVIDER_OPENAI
        ]
        available_openai = {entry.id for entry in models}
        if (
            model_catalog.provider_for(self._selected_model_id)
            == model_catalog.PROVIDER_OPENAI
            and self._selected_model_id not in available_openai
        ):
            self._selected_model_id = (
                model_catalog.preferred_openai_model(models)
                or (non_openai[0][0] if non_openai else "")
            )
        # Replace, never merge, the previous account's GPT rows. An empty
        # authoritative result must clear them just as decisively as a new list.
        self._set_model_choices(non_openai + self._entry_pairs(models))

    # ── page 3: tools ────────────────────────────────────────────────────

    @staticmethod
    def _add_container_row(container, row: Gtk.Widget) -> None:
        add_row = getattr(container, "add_row", None)
        if callable(add_row):
            add_row(row)
        else:
            container.add(row)

    def _build_tools_page(self) -> None:
        page = Adw.PreferencesPage()
        page.set_name("tools")
        page.set_title("Tools")
        page.set_icon_name("applications-utilities-symbolic")
        self.add(page)
        self._tools_page = page
        page.connect("map", lambda *_: self._ensure_tools_loaded())

        # --- Group 1: Browser & OS automation (actionable controls) ------
        auto_group = Adw.PreferencesGroup()
        auto_group.set_title("Browser and OS automation")
        auto_group.set_description(
            "Control visual cursor feedback, saved browser host permissions, and desktop navigation."
        )
        page.add(auto_group)

        self._phantom_cursor_row = Adw.SwitchRow()
        self._phantom_cursor_row.set_title("Agent phantom cursor")
        self._phantom_cursor_row.set_subtitle(
            "Show an animated pointer, element highlight, and click ripple while an agent drives pages or apps."
        )
        self._phantom_cursor_row.set_active(
            bool(ui_state_store().get(BROWSER_PHANTOM_CURSOR_KEY, True))
        )
        self._phantom_cursor_row.connect(
            "notify::active",
            lambda row, _p: ui_state_store().set(BROWSER_PHANTOM_CURSOR_KEY, row.get_active()),
        )
        auto_group.add(self._phantom_cursor_row)

        self._os_agent_row = Adw.SwitchRow()
        self._os_agent_row.set_title("Desktop OS navigation")
        self._os_agent_row.set_subtitle(
            "Allow agents to inspect desktop windows and perform approved clicks, typing, and app switches."
        )
        self._os_agent_row.set_active(
            bool(ui_state_store().get(OS_AGENT_ENABLED_KEY, False))
        )
        self._os_agent_row.connect(
            "notify::active",
            lambda row, _p: ui_state_store().set(OS_AGENT_ENABLED_KEY, row.get_active()),
        )
        self._os_agent_row.set_visible(not (MAC or WINDOWS))
        auto_group.add(self._os_agent_row)

        self._trusted_hosts_expander = Adw.ExpanderRow(title="Trusted browser hosts")
        hosts_icon = Gtk.Image.new_from_icon_name("security-high-symbolic")
        hosts_icon.add_css_class("dim-label")
        self._trusted_hosts_expander.add_prefix(hosts_icon)
        self._trusted_host_rows: list[Gtk.Widget] = []
        auto_group.add(self._trusted_hosts_expander)
        self._reload_trusted_hosts()

        self._ext_browser_row = Adw.ActionRow(title="External web browsers")
        self._ext_browser_row.set_subtitle("Click Scan to check local Chromium/Brave CDP endpoints.")
        ext_icon = Gtk.Image.new_from_icon_name("web-browser-symbolic")
        ext_icon.add_css_class("dim-label")
        self._ext_browser_row.add_prefix(ext_icon)
        scan_btn = Gtk.Button(label="Scan")
        scan_btn.add_css_class("flat")
        scan_btn.set_valign(Gtk.Align.CENTER)
        scan_btn.connect("clicked", lambda *_: self._reload_external_browsers())
        self._ext_browser_row.add_suffix(scan_btn)
        auto_group.add(self._ext_browser_row)

        # --- Group 2: Unified MCP servers --------------------------------
        mcp_overview = Adw.PreferencesGroup()
        mcp_overview.set_title("MCP servers")
        mcp_overview.set_description(
            "Connected and configured external tool servers per provider."
        )
        page.add(mcp_overview)

        refresh_all_mcp = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_all_mcp.add_css_class("flat")
        refresh_all_mcp.set_tooltip_text("Refresh all MCP server lists")
        refresh_all_mcp.set_valign(Gtk.Align.CENTER)
        refresh_all_mcp.connect("clicked", lambda *_: self._refresh_all_mcp())
        mcp_overview.set_header_suffix(refresh_all_mcp)

        self._mcp_group = Adw.ExpanderRow(title="Claude", subtitle="Click to inspect")
        self._mcp_rows: list[Gtk.Widget] = []
        mcp_overview.add(self._mcp_group)

        self._codex_mcp_group = Adw.ExpanderRow(title="Codex", subtitle="Cached session snapshot")
        self._codex_mcp_rows: list[Gtk.Widget] = []
        mcp_overview.add(self._codex_mcp_group)

        self._gemini_mcp_group = Adw.ExpanderRow(title="Gemini", subtitle="From ~/.gemini/config/mcp_config.json")
        self._gemini_mcp_rows: list[Gtk.Widget] = []
        mcp_overview.add(self._gemini_mcp_group)

        self._muse_mcp_group = Adw.ExpanderRow(title="Muse", subtitle="From ~/.config/muse/settings.json")
        self._muse_mcp_rows: list[Gtk.Widget] = []
        mcp_overview.add(self._muse_mcp_group)

        self._kimi_mcp_group = Adw.ExpanderRow(title="Kimi", subtitle="From ~/.kimi-code/config.toml")
        self._kimi_mcp_rows: list[Gtk.Widget] = []
        mcp_overview.add(self._kimi_mcp_group)

        # --- Group 3: Built-in tools (collapsed by default) --------------
        self._builtin_group = Adw.PreferencesGroup()
        self._builtin_group.set_title("Built-in tools")
        page.add(self._builtin_group)
        self._builtin_expander = Adw.ExpanderRow(title="Claude built-in tools")
        self._builtin_group.add(self._builtin_expander)
        self._reload_builtin()

    def _ensure_tools_loaded(self) -> None:
        if self._tools_loaded:
            return
        self._tools_loaded = True
        self._refresh_all_mcp()
        self._reload_external_browsers()

    def _refresh_all_mcp(self) -> None:
        self._reload_trusted_hosts()
        self._reload_mcp()
        self._reload_codex_mcp()
        self._reload_google_mcp()
        self._reload_muse_mcp()
        self._reload_kimi_mcp()

    def _reload_trusted_hosts(self) -> None:
        for row in self._trusted_host_rows:
            self._trusted_hosts_expander.remove(row)
        self._trusted_host_rows = []
        raw = ui_state_store().get("browser_allowed_hosts", []) or []
        hosts = sorted({str(h) for h in raw if isinstance(h, str) and h})
        if not hosts:
            self._trusted_hosts_expander.set_subtitle("No remote hosts permanently allowed")
            empty = Adw.ActionRow(
                title="No saved host approvals",
                subtitle="Hosts you allow permanently from browser consent prompts appear here.",
            )
            self._trusted_hosts_expander.add_row(empty)
            self._trusted_host_rows.append(empty)
            return
        self._trusted_hosts_expander.set_subtitle(
            f"{len(hosts)} host{'s' if len(hosts) != 1 else ''} allowed"
        )
        clear_row = Adw.ActionRow(title="Revoke all trusted hosts")
        clear_btn = Gtk.Button(label="Clear all")
        clear_btn.add_css_class("flat")
        clear_btn.set_valign(Gtk.Align.CENTER)
        clear_btn.connect("clicked", lambda *_: self._clear_trusted_hosts())
        clear_row.add_suffix(clear_btn)
        self._trusted_hosts_expander.add_row(clear_row)
        self._trusted_host_rows.append(clear_row)
        for host in hosts:
            row = Adw.ActionRow(title=host)
            rm = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            rm.add_css_class("flat")
            rm.set_valign(Gtk.Align.CENTER)
            rm.set_tooltip_text(f"Revoke {host}")
            rm.connect("clicked", lambda _b, h=host: self._revoke_trusted_host(h))
            row.add_suffix(rm)
            self._trusted_hosts_expander.add_row(row)
            self._trusted_host_rows.append(row)

    def _revoke_trusted_host(self, host: str) -> None:
        raw = ui_state_store().get("browser_allowed_hosts", []) or []
        remaining = sorted({str(h) for h in raw if isinstance(h, str) and h and h != host})
        ui_state_store().set("browser_allowed_hosts", remaining)
        self._reload_trusted_hosts()

    def _clear_trusted_hosts(self) -> None:
        ui_state_store().set("browser_allowed_hosts", [])
        self._reload_trusted_hosts()

    def _reload_external_browsers(self) -> None:
        self._ext_browser_row.set_subtitle("Scanning local browsers and CDP ports…")

        def work() -> str:
            try:
                from helios.backend import external_browser
                return external_browser.discover_summary()
            except Exception:
                import shutil
                found = [
                    label for binary, label in (
                        ("brave-browser", "Brave"),
                        ("google-chrome", "Chrome"),
                        ("chromium", "Chromium"),
                        ("firefox", "Firefox"),
                    )
                    if shutil.which(binary)
                ]
                return (
                    f"Installed: {', '.join(found)}"
                    if found else "No supported external web browser found on PATH."
                )

        def on_done(summary):
            if self._closed or isinstance(summary, Exception):
                return
            self._ext_browser_row.set_subtitle(str(summary))

        self._run_async(work, on_done)

    def _reload_builtin(self) -> None:
        names, source = claude_env.builtin_tools()
        if source == "session":
            self._builtin_expander.set_subtitle(
                f"{len(names)} tools captured from your last Claude session"
            )
        else:
            self._builtin_expander.set_subtitle(f"{len(names)} standard Claude tools")
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(30)
        flow.set_column_spacing(6)
        flow.set_row_spacing(6)
        flow.set_margin_top(8)
        flow.set_margin_bottom(8)
        flow.set_margin_start(12)
        flow.set_margin_end(12)
        flow.set_homogeneous(False)
        for name in names:
            chip = Gtk.Label(label=name)
            chip.add_css_class("helios-tool-chip")
            flow.append(chip)
        holder = Adw.PreferencesRow()
        holder.set_activatable(False)
        holder.set_child(flow)
        self._builtin_expander.add_row(holder)

    # ── live loads (threaded) ────────────────────────────────────────────

    def _reload_mcp(self) -> None:
        self._clear_mcp_rows()
        if hasattr(self._mcp_group, "set_subtitle"):
            self._mcp_group.set_subtitle("Checking `claude mcp list`…")
        spinner_row = Adw.ActionRow(title="Checking MCP servers…")
        spin = Gtk.Spinner()
        spin.start()
        spinner_row.add_prefix(spin)
        self._add_container_row(self._mcp_group, spinner_row)
        self._mcp_rows.append(spinner_row)
        self._run_async(claude_env.fetch_mcp_servers, self._apply_mcp)

    def _apply_mcp(self, result: tuple[list, str]) -> None:
        if self._closed:
            return
        servers, error = result
        self._clear_mcp_rows()
        if error:
            if hasattr(self._mcp_group, "set_subtitle"):
                self._mcp_group.set_subtitle("Check failed")
            row = Adw.ActionRow(title="Couldn't list MCP servers", subtitle=error)
            icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
            icon.add_css_class("error")
            row.add_prefix(icon)
            self._add_container_row(self._mcp_group, row)
            self._mcp_rows.append(row)
            return
        if not servers:
            if hasattr(self._mcp_group, "set_subtitle"):
                self._mcp_group.set_subtitle("None configured")
            row = Adw.ActionRow(
                title="No MCP servers configured",
                subtitle="Add one with `claude mcp add …`.",
            )
            self._add_container_row(self._mcp_group, row)
            self._mcp_rows.append(row)
            return
        connected = sum(1 for s in servers if getattr(s, "health", "") == "connected")
        if hasattr(self._mcp_group, "set_subtitle"):
            self._mcp_group.set_subtitle(
                f"{len(servers)} server{'s' if len(servers) != 1 else ''} · {connected} connected"
            )
        for srv in servers:
            self._add_container_row(self._mcp_group, self._make_mcp_row(srv))

    def _make_mcp_row(self, srv: claude_env.McpServer) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(srv.name)
        row.set_subtitle(srv.target)
        row.set_subtitle_lines(1)

        transport_icon = Gtk.Image.new_from_icon_name(
            "network-server-symbolic" if srv.transport == "http"
            else "utilities-terminal-symbolic"
        )
        transport_icon.add_css_class("dim-label")
        transport_icon.set_tooltip_text(srv.transport)
        row.add_prefix(transport_icon)

        icon_name, css = _HEALTH_ICON.get(srv.health, _HEALTH_ICON["unknown"])
        suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if srv.status_text:
            lbl = Gtk.Label(label=srv.status_text)
            lbl.add_css_class("caption")
            lbl.add_css_class("dim-label")
            suffix.append(lbl)
        health_icon = Gtk.Image.new_from_icon_name(icon_name)
        health_icon.add_css_class(css)
        suffix.append(health_icon)
        suffix.set_valign(Gtk.Align.CENTER)
        row.add_suffix(suffix)
        self._mcp_rows.append(row)
        return row

    def _clear_mcp_rows(self) -> None:
        for row in self._mcp_rows:
            self._mcp_group.remove(row)
        self._mcp_rows = []

    def _reload_codex_mcp(self) -> None:
        self.set_codex_mcp_servers(codex_env.load_mcp_snapshot())

    def set_codex_mcp_servers(self, servers) -> None:
        """Render a live or cached native Codex MCP inventory."""

        if self._closed:
            return
        for row in self._codex_mcp_rows:
            self._codex_mcp_group.remove(row)
        self._codex_mcp_rows = []
        servers = (
            [server for server in servers if isinstance(server, dict)]
            if isinstance(servers, list)
            else []
        )
        if not servers:
            if hasattr(self._codex_mcp_group, "set_subtitle"):
                self._codex_mcp_group.set_subtitle("No snapshot yet")
            row = Adw.ActionRow()
            row.set_title("No Codex MCP snapshot yet")
            row.set_subtitle("Start a GPT chat to capture its tool inventory.")
            self._add_container_row(self._codex_mcp_group, row)
            self._codex_mcp_rows.append(row)
            return
        if hasattr(self._codex_mcp_group, "set_subtitle"):
            self._codex_mcp_group.set_subtitle(
                f"{len(servers)} server{'s' if len(servers) != 1 else ''} (last session snapshot)"
            )
        for server in servers:
            row = self._make_codex_mcp_row(server)
            self._add_container_row(self._codex_mcp_group, row)
            self._codex_mcp_rows.append(row)

    def _make_codex_mcp_row(self, server: dict) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(str(server.get("name") or "MCP server"))
        tools = server.get("tools")
        tool_count = len(tools) if isinstance(tools, dict) else 0
        auth = server.get("authStatus")
        auth_text = ""
        if isinstance(auth, str):
            auth_text = auth
        elif isinstance(auth, dict):
            auth_text = str(auth.get("status") or auth.get("type") or "")
        status = str(server.get("status") or "ready")
        failure = str(server.get("failureReason") or "")
        bits = [f"{tool_count} tools"] if tool_count else []
        if auth_text:
            bits.append(auth_text)
        if failure:
            bits.append(
                "Reconnect required"
                if failure == "reauthenticationRequired"
                else failure
            )
        row.set_subtitle(" · ".join(bits) or status)
        row.set_subtitle_lines(1)
        health = "connected" if status == "ready" else (
            "needs_auth" if failure == "reauthenticationRequired" else (
                "failed" if status in {"failed", "cancelled"} else "unknown"
            )
        )
        icon_name, css = _HEALTH_ICON[health]
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.add_css_class(css)
        row.add_suffix(icon)
        return row

    def _populate_config_mcp_rows(
        self,
        group,
        rows_attr: str,
        servers: list,
        *,
        empty_title: str,
        empty_subtitle: str,
    ) -> None:
        existing = getattr(self, rows_attr)
        for row in existing:
            group.remove(row)
        new_rows: list[Gtk.Widget] = []
        if not servers:
            if hasattr(group, "set_subtitle"):
                group.set_subtitle("None configured")
            row = Adw.ActionRow(title=empty_title, subtitle=empty_subtitle)
            self._add_container_row(group, row)
            new_rows.append(row)
        else:
            if hasattr(group, "set_subtitle"):
                group.set_subtitle(
                    f"{len(servers)} configured server{'s' if len(servers) != 1 else ''}"
                )
            for server in servers:
                row = Adw.ActionRow(title=str(server.get("name") or "MCP server"))
                cmd = str(server.get("command") or server.get("url") or "")
                args = " ".join(str(a) for a in server.get("args") or [])
                sub = f"{cmd} {args}".strip()
                row.set_subtitle(sub or "Configured")
                row.set_subtitle_lines(1)
                is_http = sub.startswith(("http://", "https://"))
                icon = Gtk.Image.new_from_icon_name(
                    "network-server-symbolic" if is_http else "utilities-terminal-symbolic"
                )
                icon.add_css_class("dim-label")
                row.add_prefix(icon)
                self._add_container_row(group, row)
                new_rows.append(row)
        setattr(self, rows_attr, new_rows)

    def _reload_google_mcp(self) -> None:
        def work():
            from helios.backend import google_env
            return google_env.list_mcp_servers()

        def on_done(servers):
            if self._closed or isinstance(servers, Exception):
                return
            self._populate_config_mcp_rows(
                self._gemini_mcp_group,
                "_gemini_mcp_rows",
                servers or [],
                empty_title="No Gemini MCP servers configured",
                empty_subtitle="Configured in ~/.gemini/config/mcp_config.json.",
            )

        self._run_async(work, on_done)

    def _reload_muse_mcp(self) -> None:
        def work():
            from helios.backend import muse_env
            return muse_env.list_mcp_servers()

        def on_done(servers):
            if self._closed or isinstance(servers, Exception):
                return
            self._populate_config_mcp_rows(
                self._muse_mcp_group,
                "_muse_mcp_rows",
                servers or [],
                empty_title="No Muse MCP servers configured",
                empty_subtitle="Configured in ~/.config/muse/settings.json.",
            )

        self._run_async(work, on_done)

    def _reload_kimi_mcp(self) -> None:
        def work():
            from helios.backend import kimi_env
            return kimi_env.list_mcp_servers()

        def on_done(servers):
            if self._closed or isinstance(servers, Exception):
                return
            self._populate_config_mcp_rows(
                self._kimi_mcp_group,
                "_kimi_mcp_rows",
                servers or [],
                empty_title="No Kimi MCP servers configured",
                empty_subtitle="Configured in ~/.kimi-code/config.toml.",
            )

        self._run_async(work, on_done)

    def _on_ollama_inputs_changed(self, *_args) -> None:
        self._ollama_check_generation += 1
        self._ollama_status_row.set_subtitle("Settings changed. Save and check to use this server and model.")

    def _on_ollama_check(self, *_args) -> None:
        if self._closed or self._ollama_check_busy:
            return
        try:
            url, model = ollama_titles.validate_config(
                self._ollama_url_row.get_text(), self._ollama_model_row.get_text(),
            )
            ui_state_store().update(ollama_url=url, ollama_title_model=model)
        except (ValueError, OSError) as exc:
            self._ollama_status_row.set_subtitle(str(exc))
            return
        self._ollama_check_generation += 1
        generation = self._ollama_check_generation
        self._ollama_check_busy = True
        self._ollama_check_btn.set_sensitive(False)
        self._ollama_status_row.set_subtitle("Settings saved. Checking model availability…")
        self._run_async(
            lambda: ollama_titles.check_model(url, model),
            lambda result: self._apply_ollama_check(result, generation),
        )

    def _apply_ollama_check(self, result, generation: int) -> None:
        if self._closed:
            return
        self._ollama_check_busy = False
        self._ollama_check_btn.set_sensitive(True)
        if generation != self._ollama_check_generation:
            return
        if isinstance(result, Exception):
            message = f"Settings saved, but connection check failed: {str(result)[:240]}"
        elif result.available:
            message = f"Connected — {result.model} is installed. No text was generated."
        else:
            message = f"Connected, but {result.model} is not installed on this server."
        self._ollama_status_row.set_subtitle(message)

    # ── threading plumbing ───────────────────────────────────────────────

    def _run_async(self, work: Callable[[], object], on_done: Callable[[object], None]) -> None:
        """Run `work()` on a daemon thread; deliver its result to `on_done`
        on the GTK main loop. Exceptions are passed through so callers can
        decide — but our `work` fns already never raise."""
        def runner() -> None:
            try:
                result = work()
            except Exception as e:  # noqa: BLE001 — surfaced to the UI
                result = e
            GLib.idle_add(self._deliver, on_done, result)

        threading.Thread(target=runner, daemon=True).start()

    def _deliver(self, on_done: Callable[[object], None], result: object) -> bool:
        if not self._closed:
            try:
                on_done(result)
            except Exception:  # noqa: BLE001 — never crash the loop on UI update
                pass
        return False  # one-shot

    def _on_closed(self, *_args) -> None:
        self._closed = True
        for provider in tuple(self._account_watches):
            self._stop_account_watch(provider)
