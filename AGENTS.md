# Helios contributor guidance

Helios is a native GTK4/libadwaita coding desktop. Follow CONTRIBUTING.md
for development dependencies and the required backend, native GTK and installed
package acceptance checks. Keep changes on a branch and preserve existing work.

Helios ships in four versions from this one source: the Debian package, the Snap,
the Mac app and the Windows app. Every build or design change goes to all four.
Write it once, in the shared code; only what a system really does differently
belongs in `desktop.py`, `mac.py`, `windows.py` and the modules they name. Before
a merge, the macOS, Windows and Snap checks must pass along with `tests`, and a
visible change needs a look at the pictures that the macOS and Windows checks
attach. One `vX.Y.Z` tag publishes all four together, or nothing.

Document shipped behaviour from the current source. Provider models, reasoning,
permissions, native commands, quotas and image support differ; a roadmap or a
disabled command is not evidence that a feature is available. Keep setup
instructions aligned with the actual Settings labels and state-directory rules.

Keep demonstrations fictional and isolated from real histories and accounts.
Never commit credentials, private prompts, personal paths or local infrastructure
details. Public documentation and media should explain any staged provider
content. Record meaningful changes as a new top entry in AGENTS/journal.md;
preserve earlier entries.

Prefer short GIFs of real app interactions to static feature screenshots in the
public presentation. Keep demos fictional and staged provider content explicit;
offer still fallbacks and link the complete narrated walkthrough.

Preserve each Work's revisioned `ProductBrief` (outcome, open criteria, reference artifacts, rejected approaches, explicit user stops, and delivery evidence) across turns and handoffs; never clear an active user stop or self-certify `user_accepted` from model output.
