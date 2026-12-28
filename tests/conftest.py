"""Shared pytest configuration for the Helios test suite.

Five responsibilities:

0. **Import-time state quarantine** — redirect ``HOME`` (and
   ``HELIOS_STATE_DIR`` / ``CLAUDE_HOME``) to a throwaway directory *before
   anything under ``helios`` is imported*.  This is the load-bearing guard, and
   it exists because the ``isolate_state_dir`` fixture below cannot possibly
   protect a module that computes ``Path.home() / ".helios" / ...`` at **import**
   time: by the time any fixture runs, the constant is already bound to the real
   path.  Nine modules did exactly that, and on 2026-07-28 a plain
   ``python3 -m pytest`` on the developer's workstation overwrote the running
   app's ``~/.helios/openrouter-models.json``, cutting its live model catalog
   from 367 entries to 1.  ``test_state_quarantine.py`` fails if a new module
   reintroduces the pattern.

1. **sys.path bootstrap** — add ``src/`` to ``sys.path`` so that ``import
   helios`` works without an editable install (``pip install -e .``).

2. **State-directory isolation** — the ``isolate_state_dir`` fixture
   (function-scoped, autouse) redirects every piece of Helios file I/O that
   goes through :func:`helios.paths.state_dir` to a fresh temporary directory
   for each test.  This keeps the real ``~/.helios`` untouched during test runs.

   Concretely the fixture:
   * sets ``HELIOS_STATE_DIR`` to ``tmp_path`` via ``monkeypatch.setenv``;
   * sets ``HOME`` to ``tmp_path`` as a belt-and-suspenders guard for any call
     that still resolves ``Path.home()`` directly;
   * calls ``helios.log._reset()`` so the next :func:`helios.log.setup` (or
     :func:`helios.log.get_logger`) creates a fresh ``RotatingFileHandler``
     under the temporary directory rather than recycling the one pointed at the
     real log file;
   * calls ``helios.backend.session_providers.reload()`` so the provider cache
     is dropped and the next read goes to the temporary directory.

   All of these side-effects are automatically reversed by ``monkeypatch`` and
   by the ``finally`` block in the fixture body after each test.

3. **Swallowed-exception guard**: the ``fail_on_swallowed_exception``
   fixture (function-scoped, autouse) fails any test whose code hands an
   exception to ``sys.excepthook``. That is where PyGObject sends an exception
   raised in a signal handler or idle callback, and a test would otherwise pass.

4. **Garbage collection on the main thread**, as in the app: a WebKit view that an
   earlier test left behind ends pytest if a background thread frees it.
"""

import gc
import os
import sys
import tempfile
from pathlib import Path

# ── Import-time quarantine (must run before ANY helios import) ─────────────
# Deliberately at module scope, above the sys.path bootstrap, so it is in
# effect for every subsequent import in the whole session. Not cleaned up: the
# process exits at the end of the run, and leaving it lets a failed run be
# inspected. tempfile puts it under TMPDIR, which the OS reaps.
REAL_HOME = Path(os.path.expanduser("~")).resolve()
QUARANTINE = Path(tempfile.mkdtemp(prefix="helios-tests-home-"))
os.environ["HOME"] = str(QUARANTINE)
os.environ["USERPROFILE"] = str(QUARANTINE)  # Path.home() reads this on Windows
os.environ["HELIOS_STATE_DIR"] = str(QUARANTINE / ".helios")
os.environ["CLAUDE_HOME"] = str(QUARANTINE / ".claude")
# Helios reads system-prompt.d and the session pool through these at import.
os.environ["XDG_CONFIG_HOME"] = str(QUARANTINE / ".config")
os.environ["XDG_DATA_HOME"] = str(QUARANTINE / ".local" / "share")
(QUARANTINE / ".helios").mkdir(parents=True, exist_ok=True)
(QUARANTINE / ".claude").mkdir(parents=True, exist_ok=True)

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pytest  # noqa: E402 — must come after sys.path fixup

gc.disable()  # collect_on_main_thread does it

if sys.platform == "win32":
    _setenv = pytest.MonkeyPatch.setenv

    def _setenv_and_profile(self, name, value, prepend=None):
        _setenv(self, name, value, prepend)
        if name == "HOME":  # Path.home() reads this one there
            _setenv(self, "USERPROFILE", value, prepend)

    pytest.MonkeyPatch.setenv = _setenv_and_profile

    # GTK programs share a message bus there, which this process would find or start.
    # With another home folder for every test, GLib waits for its answer for ever.
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "disabled:"

    import helios.windows  # noqa: E402, F401  as the app does, before any window exists

#: Tests of something that Windows has no equivalent for.
_NOT_ON_WINDOWS = {
    "permission bits; files in the user's folder are private there": """
        test_a_private_context_file_is_never_exposed_mid_save test_a_save_keeps_the_files_existing_permissions
        test_an_executable_still_keeps_its_bits test_atomic_write_is_owner_only test_edit_preserves_mode_too
        test_file_permissions_are_owner_only test_insecure_auth_file_permissions_rejected test_log_dir_is_owner_only
        test_new_file_gets_umask_derived_mode_not_mkstemps_0600
        test_the_temp_file_is_never_wider_than_the_destination
        test_write_preserves_0644 test_write_preserves_0755_executable""",
    "named pipes among its files": """
        test_fifo_archive_is_rejected_without_waiting_for_a_writer test_fifo_inputs_fail_without_blocking""",
    "file names with a colon or an asterisk": """
        test_a_pathspec_magic_filename_cannot_restore_unticked_files test_rename_paths_and_literal_pathspecs""",
    "scripts that start by their first line": """
        test_auth_mode_ignores_bare_parent_env test_cli_status_modes_are_classified_without_echoing_cli_output
        test_helios_launcher_snapshots_and_round_trips_host_env test_keyring_backed_login_is_live_without_auth_json
        test_relocate_classic_runtime_patches_webkit_glycin_pixbuf_and_fonts
        test_subprocess_output_and_time_are_bounded test_terminal_signals_completion_before_waiting_for_enter""",
    "/proc": "test_open_conversation_ids_reads_an_agy_process_descriptors",
    "programs that leave their group, so nothing looks for them": """
        test_a_child_is_found_after_the_process_between_has_gone test_the_environment_tells_ours_from_not_ours""",
    "a way to replace a file that is open": "test_views_reader_reuses_connection_ends_tx_and_reopens_on_replace",
    # provider_instructions names this gap where it checks for links.
    "a way to hold a folder open while looking inside": """
        test_ancestor_replacement_cannot_redirect_a_directory_relative_read
        test_final_component_replacement_cannot_redirect_an_instruction_read""",
    "links that a later '..' still passes through": """
        test_parent_traversal_does_not_erase_a_symlink_before_validation""",
    "kernel process groups": "test_process_group_capture_uses_kernel_pgid_not_leader_assumption",
    "Snap": "test_gio_launcher_restores_host_env_and_scrubs_secrets",
    "terminal for GTK": """
        test_missing_folder_falls_back_to_home test_terminal_opens_in_the_chat_folder_and_sends_selection
        test_terminal_pane_passes_no_parent_envv_in_snap""",
}


def pytest_collection_modifyitems(items):
    if sys.platform != "win32":
        return
    reasons = {name: why for why, names in _NOT_ON_WINDOWS.items() for name in names.split()}
    for item in items:
        if why := reasons.get(getattr(item, "originalname", None)):
            item.add_marker(pytest.mark.skip(reason=f"Windows has no {why}"))


@pytest.fixture(autouse=True)
def collect_on_main_thread():
    yield
    from helios.gtk_runtime import collect_garbage

    collect_garbage()


@pytest.fixture(autouse=True)
def own_trash(tmp_path, monkeypatch):
    """A Mac and Windows have one trash per user, whatever HOME says."""
    import helios.desktop

    folder = tmp_path / "trash"

    def trash(path):
        folder.mkdir(exist_ok=True)
        target = folder / Path(path).name
        while target.exists():
            target = target.with_name(f"again-{target.name}")
        os.rename(path, target)

    monkeypatch.setattr(helios.desktop, "trash", trash)
    return folder


@pytest.fixture(autouse=True)
def isolate_state_dir(tmp_path, monkeypatch):
    """Redirect all Helios state I/O to a per-test temp directory.

    Sets ``HELIOS_STATE_DIR`` (and ``HOME`` as a fallback) to *tmp_path*,
    then resets the log and session-provider caches so they re-initialise
    against the temporary tree.  Everything is automatically restored after
    the test body returns.
    """
    # Point Helios state at the per-test temp directory.
    monkeypatch.setenv("HELIOS_STATE_DIR", str(tmp_path))
    # Belt-and-suspenders: any Path.home() call (not yet routed through
    # state_dir()) will also land under tmp_path.
    monkeypatch.setenv("HOME", str(tmp_path))

    # Import lazily so that earlier sys.path mutation is visible.
    import helios.log as _log
    import helios.backend.conversation_perms as _cp
    import helios.backend.project_perms as _pp
    import helios.backend.session_providers as _sp

    # Re-initialise logging under the new temp directory. Reset clears the
    # real-dir handler that get_logger() attached at import time (before this
    # fixture ran), then setup() deterministically re-attaches a handler under
    # HELIOS_STATE_DIR=tmp_path — so logging during the test lands in the temp
    # tree, never the real ~/.helios/logs/helios.log. (Lazy re-setup via the
    # next get_logger() call was racy: cached loggers don't re-trigger it.)
    _log._reset()
    _log.setup()

    # Drop the session-provider cache so the next read resolves _path() fresh.
    _cp.reload()
    _pp.reload_legacy_permissions()
    _sp.reload()

    yield tmp_path

    # Tear down logging handlers pointing at tmp_path before pytest removes it,
    # then restore the "unconfigured" state so the next test can set up cleanly.
    _log._reset()
    _cp.reload()
    _pp.reload_legacy_permissions()
    _sp.reload()


@pytest.fixture(autouse=True)
def fail_on_swallowed_exception():
    """Fail a test whose code hands an exception to ``sys.excepthook``.

    PyGObject prints and swallows an exception raised in a signal handler or
    idle callback by passing it to ``sys.excepthook``. The test keeps passing
    while the code after the failure never runs, and a failing assertion inside
    the handler cannot fail it either. On Ubuntu the default hook is Apport's,
    which recorded each such run as a crash of pytest. A test that calls the
    hook on purpose installs its own first, as ``test_log.py`` does.
    """
    import traceback

    caught = []
    original = sys.excepthook

    def record(exc_type, exc_value, exc_tb):
        caught.append("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))

    sys.excepthook = record
    try:
        yield
    finally:
        sys.excepthook = original
    if caught:
        pytest.fail(
            f"{len(caught)} exception(s) reached sys.excepthook instead of failing the test, "
            f"e.g. raised in a GObject signal handler:\n\n{caught[0]}",
            pytrace=False,
        )
