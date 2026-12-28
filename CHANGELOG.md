# Changelog

All notable changes to Helios are documented here. Each release is a
`vX.Y.Z` tag on `main`; its GitHub Release carries the `.deb`, the Snap, the
Mac disk image, the Windows installer, the tagged source (`source.tar.gz`) and
`SHA256SUMS.txt`.

## Unreleased

### Changed

- **Deleted chats go to the trash.** Helios used to erase their files at once, and with them the history that Claude's own app shows. Now you can put them back.
- **The Mac app has the system's own sidebar.** macOS itself draws what lies behind the session list, so its blur is that of Finder or Notes: in every version of macOS, in light and dark, and flat when another window is in front. *Settings → Appearance* can make the conversation see-through as well.
- **Less work while an agent writes.** For a long answer Helios needs a quarter less CPU on a Mac, and 60 % less while nobody can see the window, for example behind a full-screen app. The spinner beside the message box alone redrew 120 times a second.
- **An open window rests when nothing in it moves.** A dot that was not even shown had Helios draw its window at the full rate of the display while you worked in it, 120 times a second on many Macs. That is gone on every system.
- **Pulsing dots hardly need any CPU,** and a running turn needs a third less. On a Mac, a single dot had the window redrawn 120 times a second and took 6 % of a processor core or more. Now all dots share one calm beat with three new pictures a second. Their glow holds still and fades with them.
- A Mac app opened from the Dock may keep 10,240 files open instead of 256, which many agents at once could use up.
- On a Mac, the icon in the Dock shows how many chats wait for your answer.
- **A Mac stays awake while an agent works,** and may sleep when all are done or wait for your answer. Closing the lid still puts it to sleep.
- The Mac app no longer runs other programs' code with the permissions you gave Helios.
- **The same icons everywhere.** macOS and Windows now show the icons that Helios has on Ubuntu.
- **Long chats open at once.** Helios reads a chat from its end. A chat of 950 MB opens in 0.2 seconds instead of 3, and the window no longer stands still meanwhile.
- Resizing a window with a long chat is about twice as smooth. A chat opens with its last 24 turns; *Load earlier* brings the ones before.
- Search looks through whole chats. It used to stop after the first 8 MB.
- With many or long chats, a start needs far less CPU, from the second start on.

### Fixed

- **Chats of Claude's app are safe.** Helios did not see that one was open there, so it could delete or archive it. It also archived chats after four days, and that app then showed them without their history. Helios no longer moves chats from Claude's app by itself.
- **Mac: no more scraps of old pictures.** After a pane opened or closed, parts of the window could show a squeezed copy of all of it, or stay empty after the window grew.
- **Mac: the window keeps the size macOS gives it.** Tiling and other changes by the system often had no effect.
- **Mac: no click or shortcut gets lost after typing in a page.** On macOS 26 and earlier, a bubble that offered to correct a word took the next one for itself. Pages in Helios get no such offers now. The red line under a misspelled word stays.
- **Text is no longer cut off in a narrow window.** A long folder path in the heading, or a long address in a reply, kept the chat wider than its window.
- Tables with five or more columns show all of their rows when their text wraps.
- Mac: code is in a font with equal widths again.
- **Helios no longer ends by chance after a browser tab was closed.** What was left of the tab could be cleared away on a background thread, and WebKit then ends the whole app.
- Mac: Helios finds the agents also when a script opened it.

## 0.133.0 — 2026-12-24

### Added

- **Helios says when a new version is out, on macOS and Windows.** When one of these two apps starts, it asks GitHub for the latest version, at most once a day. If there is a newer one, a notice says so, with a button to the download page. Helios downloads nothing by itself. *Settings → Behavior → Say when a new version is out* turns this off. On Linux, APT or the Snap Store brings new versions, so Helios never asks there.

### Changed

- **The Mac app is signed and notarized by Apple.** macOS no longer stops the first start, so nobody has to choose *Open Anyway* in System Settings. The Windows installer is still not signed.

## 0.132.0 — 2026-12-23

### Added

- **Helios for macOS and Windows.** The same app now also runs on Macs with Apple silicon (macOS 15 or later) and on Windows 11. Each follows its system's window buttons, shortcuts, colours and notifications. Neither app is signed yet, so macOS and Windows stop the first start; the [install steps](https://github.com/spencernorton/helios#install) show how to allow it. On Windows the terminal opens in its own window. These two apps do not update themselves: install a new version over the old one.
- **Message a running subagent.** The Agent Dock has a message button for running Muse agents and for Claude agents that work in the background.
- **Review single checklist items.** In the goal dialog, accept one item or say what is wrong with it. Agents can report what they checked and what they saw. Only you can accept an item.

### Changed

- **One approval dialog for every provider.** It shows the whole command or diff, the agent's reason and what a wider answer covers, with the same buttons everywhere. You can type what the agent should do instead. No answer is selected in advance.
- Kimi's approvals, plan reviews, checklists and tool rows read like the other providers'. Typed plan changes and answers in your own words go out at once.
- Long chats need less CPU. Helios reads only what a chat file gained.
- The Missions window is gone, because nothing in Helios opened it any more. `notify_on_mission_gate`, `HELIOS_TANDEM_BINARY` and `TANDEM_STATE_DIR` have no effect.

### Fixed

- GPT can use MCP tools that change something: Helios asks you. Before, it declined every such request without a word.
- Messages typed after choosing another model are sent in order once the provider has confirmed the model.
- *Allow once* covers a whole compound command from Muse. The chat no longer waits for good after its first part.
- Plans approved in Kimi leave Plan mode, so the edits that follow are no longer declined.
- A click on a *Claude finished* notification opens that session.

## 0.131.0 — 2026-12-22

### Added

- Follow turns running in another Helios process that shares your local profile. The sidebar shows when a turn needs a reply. You can draft a message while the other process controls the conversation.
- Select several sessions and archive them together. Helios asks before stopping any active turns.
- Administrators can opt into scoped delegation for agent runs. It is off by default.

### Fixed

- A change to one configured tool server no longer prevents the other verified servers from starting. Kimi receives the selected servers when a session starts, resumes or forks.
- Background windows do less work. Status updates pause while the desktop is locked or the display is off. Closing a session releases its tool output and toolbar menus.

## 0.130.1 — 2026-12-12

### Fixed

- Switching chats preserves the current activity and any waiting notice. After about 20 minutes without progress, Helios shows **Waiting** and keeps the turn open. Silence alone never cancels or retries a request.
- Antigravity chats can show a reply while a background command is still running. Returning to the chat restores the pending text.
- Claude output readers continue past malformed records so a later result can still reach the chat.
- Closing or rebuilding a chat releases old sidebar rows, messages and rich content. Sidebar refreshes and provider output use less CPU.
- Shared Context scrolls very long lines horizontally to avoid freezing the window. **Copy full entry** still copies the original data.

## 0.130.0 — 2026-12-11

### Added

- **Rich inline chat surfaces for every model.** Standalone local Markdown images render directly in chat as framed media cards and multi-image galleries with an in-app lightbox viewer (zoom, gallery navigation, copy, open in Helios Browser, reveal in Files); remote images stay click-to-open link cards without unsolicited fetches.
- **Native illustrations, diagrams and charts.** Fenced `svg` blocks render as HiDPI vector illustrations with a `Preview`/`Source` switcher and Auto/Light/Dark canvas toggle. `mermaid` flowcharts and sequence diagrams and `helios-chart` blocks (`hbar`, `bar`, `line`, `progress`) draw natively in Cairo, track dark/light themes and the system accent, and respect reduced motion.
- **Browser open prompt windows and file browser links.** Fenced `helios-browser` blocks present an in-chat prompt card with Helios Browser, External Browser, Show in Files, Copy URL, and a lazy sandboxed inline preview drawer. Fenced `helios-files` cards show live disk metadata with native **Open Folder** / **Reveal in Files** actions, and directory links in prose open directly in the system file manager.
- **Richer formatted text and extensible agent cards.** Adds GitHub-style callouts (`> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`, `> [!CAUTION]`), smooth `<details>` disclosures, task checklists, nested lists, strikethrough, `<kbd>` keys, horizontally scrollable wide tables, a Preview button on `html` code blocks, and fenced `helios-metrics`, `helios-steps`, `helios-tabs`, `helios-actions`, `helios-html` and `helios-card` blocks.

## 0.129.7 — 2026-12-10

### Fixes

- **Release publishing recovers from interrupted GitHub requests.** The workflow resumes the release draft and verifies the Debian package, Snap, tagged source and checksums before making them public.

## 0.129.6 — 2026-12-10

### Fixes

- **Accounts refresh when a sign-in finishes.** A sign-in started from Settings refreshes that provider as soon as its CLI finishes. Manual refresh remains available for account changes made elsewhere.
- **Notices stay clear of the composer.** Short updates appear in a compact, dismissible notice above the conversation. Provider errors stay inline for reading and copying, with no duplicate notice.
- **The browser and tools start on demand.** WebKit starts when a browser tab needs it. Browser MCP discovery works before connecting to the desktop bridge, and targeted OpenRouter tool searches connect to the requested MCP server on demand.
- **The context meter follows the active provider.** The meter uses model metadata and live session limits when available. Reopening a conversation keeps its estimated token count without guessing a larger window, and unknown limits display usage without a percentage.

## 0.129.5 — 2026-12-06

### Fixes
- **Muse Bypass chats no longer prompt for every subagent tool call.** Helios now selects Muse's matching built-in permission profile (`:unrestricted`, `:read-only`, `:auto-review`, `:ask-me`) on start and reconciles both profile and approval mode when resuming an older session, so spawned subagents and workflows inherit the session's permissions instead of falling back to human approval.
- **Kimi permission modes now match Kimi Code's actual rules.** Never ask no longer turns on YOLO, Accept edits is hidden where Kimi has no edit-only tier, Auto maps to Kimi's Ask When Needed mode, Bypass auto-approves Kimi's guard prompts while keeping questions working, and resumed Kimi chats now reapply their saved permission mode.
- **Switching permissions on a live Muse or Google chat works cleanly.** Muse switches in place when sandbox flags stay the same, and both Muse and Google cleanly save and restart an idle session when a permission change needs new sandbox flags instead of failing with an error.

## 0.129.4 — 2026-12-06

### Fixes
- **A mid-reply message to GPT no longer repeats context.** A message you send to GPT while it is still replying can carry an update on what other models did in the conversation. Helios never marked that update as delivered, so your next message sent it again. It is now marked delivered when GPT accepts the message. A message that also carries images now waits for the reply to finish, so the images are not lost.

### Changed
- **Model switches are logged.** Each switch writes a line to `helios.log`: the model it came from and went to, how it switched, whether it worked, and how long it took. A second line gives the token use of the new model's first reply. That reply re-reads the conversation, because each model keeps its own prompt cache.

## 0.129.3 — 2026-12-06

### Fixes
- **Resumed Muse chats keep working after a restart.** When Muse resumed a chat by first finishing work left over from before the restart, Helios mistook that turn for your message and blocked the chat. Your next message then failed with "Muse refused to start: session … is already in use". Helios now sends your message after that turn ends. If you press Stop, or the turn fails, your message returns to the composer.

## 0.129.2 — 2026-12-06

### Fixes
- **Click-to-view mockups open in the browser pane.** Links in replies open local files, image references, dev servers and web pages. Click the same preview again to refresh its tab.
- **The browser pane recovers from failed loads.** It shows load errors and offers Retry after a renderer stops. Closing one tab leaves related tabs running. Browser tools report the outcome of each navigation and keep the tab ID when a preview fails.

## 0.129.1 — 2026-12-06

### Fixes
- **One model switch counts as one.** Switching a Claude chat from Sonnet to Opus made the conversation list say "3 models", and the transcript showed a second switch divider. Helios recorded the model you picked, then recorded it again under the full model name Claude Code reported when it started. A switch is now recorded once. Conversations that already have the extra record are repaired the first time Helios opens. They keep resuming on the same model as before.

## 0.129.0 — 2026-12-05

### Changed
- **Mouse-wheel scrolling glides.** Each notch used to jump the view; it now glides to the same place over a few frames, in the transcript, the session list, the side panes and dialogs. Quick notches add up. *Jump to latest* glides down to the newest message and keeps up with a reply that is still streaming in. Scrolling by any other means stops a glide where it is. Touchpads, sideways scrolling, sliders, the terminal and the browser behave as before. With the desktop's animations turned off, wheel scrolling steps instantly as it did before.

## 0.128.2 — 2026-12-05

### Fixes
- **The header globe is the plain white one.** 0.128.1 put the full-colour app icon at the top of the session column. It now shows the symbolic globe it had before the brand moved to the corner, drawn in the text colour by Yaru. Other icon themes may draw their own glyph.

## 0.128.1 — 2026-12-05

### Fixes
- **The header shows the Helios globe again.** The brand at the top of the session column used a separate ring-and-dot glyph. It now shows the app icon, the same one as in the dock and the About dialog.

## 0.128.0 — 2026-12-03

### Fixes
- **GPT chats that OpenAI stops as a precaution no longer leave you at a dead end.** When OpenAI's safety monitor blocks a GPT turn ("This request was blocked by our safety systems. Reason: Potentially unintended activity."), the thread refuses further messages. Helios used to show the error twice and send every retry, typed or queued, back into that thread, where each was blocked again. A notice in the transcript now offers three ways forward:
  - **Continue in a new thread** starts a fresh GPT thread on the same model in the same chat and carries the chat's context forward.
  - **New chat** starts an empty chat in the same folder.
  - **Review and continue…** appears when OpenAI sends its findings with the block. It shows what OpenAI detected and, after you confirm, sends OpenAI's own continuation request the way Codex's client does.

  Messages queued during the blocked turn return to the composer, and sending into the blocked chat keeps your message as a draft. See *Troubleshooting* in the user guide.

## 0.127.1 — 2026-12-03

### Fixes
- **Agent Dock showed another chat's subagents:** after 0.127.0 a new chat, and any chat you switched to, kept the previous chat's subagent strip on screen. 0.127.0 stopped building the plan pane, and the helpers that reset the dock on a chat switch, a new chat or a new turn still required it, so they returned before clearing the dock. The dock is now reset and re-projected for the visible chat whether or not the plan pane exists.

## 0.127.0 — 2026-12-03

### Highlights
- **Streamlined, resizable right workspace drawer (`Changes` · `Terminal` · `Background`):** Replaced the 8-item right-pane dropdown with a 3-segment switcher showing only the high-utility developer tools, mounted inside a user-resizable `Gtk.Paned` (persisted pixel width, 280–720 px) in wide layouts with seamless `Adw.OverlaySplitView` fallback below 1000 px. Retired unused startup panels (`Plan`, `Missions`, `Capabilities`, `Shared`, `Claude memory`) from `MainWindow.__init__`, eliminating their background threads, file monitors, and per-turn update fan-out while keeping **Execution plan** (clicking the progress strip), **Project memory…**, and **Hand off session…** available on demand.
- **Phantom-cursor agent browser & opt-in OS navigation:**
  - Added a closed Shadow DOM animated Helios phantom cursor (pointer, target highlight box, click ripple, optional Set-of-Mark ref badges, reduced-motion support) plus Shadow DOM and same-origin iframe-piercing `browser_snapshot` with stable `e1`/`e2` refs across the built-in browser pane and external CDP browsers.
  - Upgraded `BrowserPane` with a floating **Agent driving** HUD (Pause/Resume human takeover), smart page settlement, non-blocking JS dialog capture, off-thread PNG downscaling, and expanded interaction/tab/network tools (`browser_snapshot`, `browser_hover`, `browser_select`, `browser_scroll`, `browser_press_key`, `browser_wait_for`, `browser_eval`, `browser_network`, `browser_select_tab`, `browser_close_tab`).
  - Added pure-stdlib localhost CDP tools (`external_browser_*`) for driving Brave/Chrome/Chromium and opt-in desktop navigation tools (`desktop_*`) via AT-SPI2 and sanctioned input utilities gated by Settings opt-in and per-session consent.
- **Header, message bar & Settings polish:**
  - Anchored the Helios name and packaged symbolic icon flush at the far-left corner of the sidebar header bar.
  - Eliminated the 22 px vertical offset in the message composer (caused by Adwaita's vertical scrollbar minimum height), matched placeholder and text-view origins, removed fixed-width gaps in `ChatToolbar`, vertically centered all toolbar items, aligned the context ring with the Send button, and stacked `ChangesPane`'s commit message field above its action buttons.
  - Consolidated **Settings → Providers** into a single collapsible provider list with one refresh button and a clean **Model picker** section (fixing main-thread freezes on Muse key apply, Kimi model preservation on Codex apply, and adding OpenRouter key removal), and rebuilt **Settings → Tools** around actionable **Browser and OS automation** controls with lazy-loaded collapsible per-provider MCP rows.
- **Classic `core26` Snap packaging & host-env isolation:** Added `snap/snapcraft.yaml` (`base: core26`, `confinement: classic`), runtime relocation for bundled GTK4/libadwaita/WebKitGTK 6.0/VTE 3.91, cross-distro Snap CI verification, and host-environment restoration for child CLIs and interactive terminals.

### Fixes
- **Stuck dock icon notification badge:** Added a persistent `NotificationLedger` (`backend/notifications.py`) that tracks and automatically withdraws `helios-finish-*`, `helios-question-*`, and `helios-mission-gate-*` desktop notifications on session open, window focus, message send, archive/delete, gate resolution, clean close, and startup, plus a one-time legacy sweep to clear stale tray notifications from earlier releases.
- **Privacy ingress scanner false positives:** Spaced decimal SVG arc coordinates in `helios-brand-symbolic.svg`, renamed the internal legacy-sweep ui-state constant in `backend/notifications.py`, and aliased repeated `expected_group_token` pass-throughs in `backend/process/child_registry.py`.

## 0.126.0 — 2026-11-27

### Changes
- **Agents no longer open windows on your desktop.** Builds, tests and previews that an agent ran inherited Helios's display, so their windows appeared on the desktop, often for a moment before the test closed them. Every agent and helper process now gets `WAYLAND_DISPLAY=helios-no-desktop`, a socket that does not exist, and no `DISPLAY` or `XAUTHORITY`. A GUI program an agent starts directly fails to open a display instead; headless displays such as `xvfb-run` keep working. Only the sign-in terminal still opens on the desktop. Launches through the session bus or `systemd-run --user` are not covered.

## 0.125.2 — 2026-11-27

### Fixes
- **Agent child processes no longer survive Helios exiting or crashing.**
  - Closing the window previously relied on asynchronous `GLib.timeout_add` timers and daemon threads for `SIGKILL` escalation, which exited with the application before firing; stopped (`T`/`t`-state) process groups ignored `SIGTERM` until woken; `CodexAppServer.stop()` stopped escalating once its leader exited even if descendants remained; and independently exited/forgotten drivers left surviving descendants outside shutdown tracking. `_on_close_request`, `DriverManager.stop_all()`, and `CodexAppServer.stop()` now synchronously reap all tracked, tearing-down, and registry-owned child process groups within a bounded deadline (waking stopped groups with `SIGCONT` and escalating survivors to `SIGKILL`).
  - Helios now durably records verified spawned agent child process groups across all CLI/serve/ACP/App-Server drivers in `$HELIOS_STATE_DIR/live-children.json` (`0600`, `O_NOFOLLOW`, deadline-bounded thread and `flock` locks) keyed by kernel boot ID, Linux `/proc/<pid>/stat` start ticks, a per-launch `HELIOS_CHILD_GROUP` env marker, and snapshotted descendant identities. Recycled leaderless PGIDs and stale pre-reboot entries are never signalled. If durable registration fails on a newly spawned child, Helios immediately terminates that child and rejects launch.
  - After an abrupt crash, startup reaps verified dead-owner orphan process groups before releasing orphaned Work execution lanes while leaving children of still-live Helios instances untouched. If orphan cleanup fails, times out, or leaves surviving/unresolved entries, Helios keeps orphaned attempts and new agent execution blocked (including through conversation reconciliation) until a retry confirms cleanup succeeded.
  - `MuseServeDriver` and `KimiAcpDriver` now terminate their freshly spawned subprocess if initial handshake submission fails.

## 0.125.1 — 2026-11-27

### Fixes
- **Gemini turns are no longer closed while they are still working.** Since 0.118.0 Helios ended a Google turn itself after 45 seconds of stdout silence whenever Antigravity's summary index (`conversation_summaries.db`) read `CASCADE_RUN_STATUS_IDLE`. That row is rewritten in batches. It routinely trails the conversation by tens of steps, even after the conversation finishes, and it reads idle in the middle of a long generation and while a subagent works. So Helios stopped live turns mid-answer. The reply was lost, the turn was recorded as completed, and the chat showed as stuck in the sidebar until the prompt was resent. Ending a turn now needs Antigravity's trajectory (`conversations/<id>.db`) to agree:
  - its newest step must be this turn's finished response, and Helios must have watched that response finish and hold its text;
  - nothing in the conversation, or in any subagent it started, may still be running or have written in the last minute;
  - `agy` must hold no conversation open;
  - the summary row, now only a veto, must also read idle.

  Trajectory and subagent writes count as progress, so long reasoning steps and subagent work are no longer treated as silence. Helios looks after 90 quiet seconds instead of 45. The 20-minute stall notice now appears only when nothing at all has moved, and it shows its message with an amber icon instead of reading "Using waiting".
- **Crash recovery no longer marks an unfinished Gemini turn as completed.** The post-exit probe that settles a turn left running by a driver that exited used the same summary row. It now applies the same trajectory evidence, so a turn that died mid-answer stays open for you to confirm.

## 0.125.0 — 2026-11-25

### Removed
- **Helios Router (Smart Routing).** The optional delegation broker never dispatched any work, so it is gone, with no replacement. That covers:
  - the separate system service (`helios.router_service`), its installer and its unit template, and the Router MCP server with its launcher, which is no longer installed;
  - the router's client, tools, policy and promotion code, and the router-only OpenRouter gateway, profiles and models;
  - the Settings "OpenRouter · Smart Routing" group and the Tools page's "Helios Router" row;
  - the Router MCP that Claude sessions got through `--mcp-config`;
  - Codex's dynamic-tool delegation (a dynamic-tool call is now refused with "Helios offers no dynamic tools");
  - the main window's five-minute dispatch check, and the `HELIOS_ROUTER_SOCKET` variable.

  The OpenRouter **chat provider** (its key, catalog, picker list, routes and budgets) is unchanged. An installed broker is not removed by upgrading Helios. Remove it with `systemctl disable --now helios-router`, then delete `/etc/systemd/system/helios-router.service`, `/opt/helios-router`, `/etc/helios-router`, `/var/lib/helios-router` and the `helios-router` user and group. Its OpenRouter key is separate from the chat key; revoke it in the OpenRouter dashboard.

## 0.124.0 — 2026-11-25

### Model picker
- **Older models hidden by default:** a new Settings → Providers → Model picker → *Show older models* switch (off by default) decides whether each provider's *More … models* list appears. Off, the picker is just your list; the filter box still searches every model, editing your list still shows them to add from, and a chat running on an older model still sees it, marked.
- **A pinned twin no longer unfolds More:** a chat on `claude-opus-5-5` while the `opus[1m]` row is "Opus 5.5" opened the picker with *More Claude models* unfolded to show the pin. The alias row is now marked as the selection.

### Fixes
- **Context popover flicker:** usage arrives once per API request, Claude's measured split once per turn, and every usage update replaced the coloured bar with one band in the tool-output colour, so hovering during a turn flickered between the two. The last split is kept, stretched to the new total, until the next one arrives. An empty transcript estimate no longer clears a measured split (that dropped the ring to one accent arc), the band shown before any split is neutral, and the legend rows are rebuilt only when the window size actually changes.
- **Save chat defaults stays in reach:** the button floats over the Settings page's bottom-left corner (above the page switcher in a narrow window) instead of sitting at the end of the page.
- **Helios Router wording:** "Broker connected · evaluation hold" now names the actual reason nothing is delegated: no profile has passed evaluation, Smart Routing is off, the credential needs attention, or the broker is holding dispatch.

## 0.123.0 — 2026-11-25

### Context meter
- **Colours by category:** the toolbar ring is drawn in the colours of what fills the window, matching the popover's bar and legend. Claude's measured categories (system prompt, system tools, MCP tools, MCP server instructions, custom agents, memory files, skills, messages) had no colour of their own and all rendered the same grey; each now has one from a palette checked for colour-blind and normal-vision separation in both themes, with messages, usually the largest slice, in blue. The 80% and 95% alarms move to the ring's number. The autocompact reserve is hatched at the end of the bar, where compaction fires, and kept out of the ring.
- **Less text in the popover:** the usage sentence is the bar's own scale (`127.2k / 350k · 36%`); the "measured by the provider" note, the parts paragraph and the model line are gone (provenance is on the title's tooltip, the parts list on the legend's, estimated values are marked ≈); legend shares are of the window, like the bar; the empty-limits explanations, link labels and compaction line are one short line each. The ring no longer shows a tooltip over its own popover.

## 0.122.0 — 2026-11-25

### Model picker
- **Condensed provider sections:** one header per provider and compact rows. The Claude section no longer draws a header and divider for every family (four headers for four rows), and the "Other" group is gone.
- **Two tiers per provider:** *your list* up front (the newest model of each Claude family, every model Codex, Gemini, Muse and Kimi report up to the first eight, the OpenRouter shortlist) and a folded *More <provider> models (N)* holding older versions, hidden models and the settings sentinel. The disclosure holding the current selection opens on its own; the filter box searches both tiers. Rules live GTK-free in `backend/model_picker.py`.
- **Curate from the dropdown:** hover a row to hide it (it moves to More) or add it from More; the pencil button switches to edit mode with drag handles, ↑/↓ buttons and a per-provider *Reset*. Order persists in the new `model_order` ui-state key beside `hidden_models`.
- **"Claude Code default":** the empty-id row formerly labelled "Default (from Claude settings)" — easily read as Helios's own Settings default — is renamed, explains that it omits `--model`, and closes Claude's More list.
- **OpenRouter:** its list is exactly the Settings shortlist, kept in step with picker edits. With nothing ticked the catalog stays under More instead of filling the list with several hundred rows.
- **Settings:** Providers → *Model picker · Shown models* (a second checklist with different semantics) is replaced by *Model picker*, which explains what each list shows and resets every provider's curation.

## 0.121.3 — 2026-11-25

### Fixes
- **A model you switch away from can't take the chat back:** switching a chat from Claude to another provider left the Claude process running. When one of its background tasks finished, the Claude CLI started a turn by itself and Helios recorded it as the conversation's next model leg: the chat flipped back to Claude with no user action, and that turn could edit files the new model had just written. A turn Helios did not send, from a provider that is not leading the conversation, is no longer recorded as a leg; a self-started Claude turn like that is stopped, with a toast saying so; and switching away from a Claude process that still has background tasks stops it at once (the switch toast says its tasks were stopped). An idle Claude process with nothing pending is still kept for a cheap switch back.
- **The Settings default model sticks:** a saved GPT, Gemini, Muse or Kimi default was replaced with the first row (Fable) as soon as another provider's model list loaded before its own, and the next Save wrote Fable. The saved default now stays, shown as a placeholder row until its own list arrives. Choosing a model under Settings → Defaults now saves it immediately, like the working directory beside it; it used to wait for the Save chat defaults button at the bottom of the page and was lost when the dialog closed without it.
- **No Codex deprecation pop-up on resume:** Codex 0.172 sends "Full-history hydration is deprecated for paginated threads" for every resume that asks for the full history, which Helios showed as a toast after each restart. Helios reads only the thread id from a resume, so it now resumes with `excludeTurns`.

## 0.121.2 — 2026-11-24

### Fixes
- **A conversation keeps its own model:** selecting a session only adopted its provider, so the header showed the model last used with that provider anywhere, and the next send applied it as a picker change. Using one Claude model in a chat silently switched every other Claude conversation to it on its next message. Selection now restores the conversation's own model first: the live driver's requested model, else the model recorded on its Work binding, with the provider's last-used model only as the fallback. A conversation opened before its provider's catalog has loaded is restored when the catalog lands (a send in that window waits, as it already did for a provider still loading). A switch queued for the conversation still owns the header, and now repairs it before sending its queued messages if a reselection moved it.
- **Composer text area:** the message box drew an opaque square box inside its rounded card, because the text view's own node paints the view background and the stylesheet cleared only its `text` child. The node is now cleared for the composer and the Shared Context detail body, with a stylesheet guard for future text views. The busy hint is ellipsized so it stops at the text area in a narrow window.

## 0.121.1 — 2026-11-24

### Fixes
- **Sidebar pool provider chips:** track pool-row provider chip resolution per row (instead of once globally per reload generation) in `widgets/session_list.py`. Pool rows newly revealed by a filter change or delayed pool scan now resolve on the next status tick while already-resolved pool rows keep their once-per-reload stat cadence and restore their chip instantaneously on filter toggles.
- **Shared Context full-entry copy:** added an asynchronous, bounded *Copy full entry* action to `widgets/shared_context_pane.py` (with `scratchpad.format_full_data` and a 16 MB HTTP read cap) so users can copy complete uncapped Unicode/structured payloads without stalling GTK while keeping the 64 KB detail preview cap and surfacing honest recoverable status on missing/expired entries.

## 0.121.0 — 2026-11-23

### Architecture
- **Further `main_window.py` decomposition:** extracted model catalog, provider toggle/memory, OpenRouter credit refresh, and in-place model/provider switching into `window_models.py` (`WindowModelsMixin`), and extracted execution-target resolution, permission/effort/workflow controls, and durable execution attempt accounting into `window_execution.py` (`WindowExecutionMixin`). Reduces `main_window.py` by ~3,150 additional lines (~10,659 to ~7,507 lines) while preserving MRO compatibility and test monkeypatch hooks.

## 0.120.0 — 2026-11-23

### Reliability
- **Provider-backed execution attempt reconciliation without replay:** added a read-only native state reconciler (`backend/attempt_reconciler.py`) that probes durable provider evidence after a driver exits with a lingering running attempt. Pre-dispatch exits close cleanly as local aborts; Codex (`openai`) correlates exact `task_complete` / `turn_aborted` rollout events by `accepted_turn_id`; Claude (`anthropic`) correlates native CLI transcripts by SHA-256 `prompt_digest` and non-sidechain terminal `stop_reason` while rejecting Helios synthetic mirrors and mid-`tool_use` states; Google (`google`) reuses Antigravity's read-only `CASCADE_RUN_STATUS_IDLE` quiet-window check; and OpenRouter (`openrouter`) reports forensic local history while always requiring explicit operator confirmation without replay.
- **Approval dialog dismissal crash fix:** guarded `Adw.Dialog` `closed` signal handling in `widgets/question_dialog.py` so dismissing an approval dialog via Escape or window close no longer calls `dlg.close()` re-entrantly (which could abort libadwaita via `adw_dialog_force_close`).
- **Forensic recovery dialog & automatic verified settlement:** post-exit probes run off the GTK main loop, automatically settling only authoritatively proven terminal turns (always discarding held queues rather than replaying) and showing exact provider-state forensic details inside the *Reconcile stuck turn…* confirmation dialog when manual confirmation is required.

## 0.119.0 — 2026-11-23

- **Incremental `MainWindow` modularization:** Extracted three cohesive, behavior-preserving controller mixins out of `main_window.py` following the `GoalWorkMixin` pattern: `WindowBrowserMixin` (`window_browser.py`), `WindowRecoveryMixin` (`window_recovery.py`), and `WindowCheckpointsMixin` (`window_checkpoints.py`), reducing `main_window.py` by over 680 lines with unchanged runtime and test contracts.

## 0.118.1 — 2026-11-23

- **Non-blocking checkpoint persistence & bounded retention:** Moved `checkpoints.json` writes onto a serialized background worker (`checkpoints.record_async` / `forget_many_async` / `flush`), switched to compact JSON with a 150-session recency cap, and pruned checkpoints and title cache entries when sessions are deleted.
- **Shared `WorkStore` in `SessionList` & WAL hygiene:** Injected the window's `WorkStore` into `SessionList` so sidebar reloads no longer reopen `work.db` on the GTK main thread, and added non-blocking passive SQLite WAL checkpointing at startup and close.
- **Bounded WebKit browser panes:** Added `SessionBrowser.close_session`, `shutdown`, and a 4-pane LRU cap for hidden background `BrowserPane` instances (terminating evicted `WebKitWebView` web processes cleanly) wired into session archive, deletion, and window close.
- **Cross-provider continuity transcript resolution:** Resolved non-Claude transcript paths via `SessionList.session_path` during in-place model switches so Codex, Google, Muse, Kimi, and OpenRouter legs seed continuity context accurately.
- **Stale hidden-model pruning:** Pruned obsolete model IDs from `hidden_models` after live authoritative provider catalogs load without touching providers that did not load.

## 0.118.0 — 2026-11-23

- **Gemini silent-turn liveness reconciliation:** Added a read-only Antigravity summary DB watchdog (`google_env.probe_conversation_idle` + `GeminiCliDriver` liveness timer) that reconciles silent turns once Antigravity confirms `CASCADE_RUN_STATUS_IDLE`, flushes streamed assistant text to the transcript and Work ledger, settles the durable execution receipt, and retires the wedged child process so Google session slots are freed cleanly.
- **Automatic Google session-slot retry on eviction:** When starting a Gemini chat evicts an idle background Gemini session, Helios now waits boundedly for the closing slot and dispatches the message automatically instead of forcing a manual resend.
- **In-UI stuck-turn recovery without replay:** Added an explicit confirmation flow (`Adw.Banner` + *Reconcile stuck turn…* menu action + `WorkCoordinator.reconcile_uncertain_attempt`) to unblock conversations left holding an orphaned execution attempt after a provider crash, with immutable operator-confirmed audit logging and zero automatic prompt replay.
- **Codex `thread/closed` reconciliation:** Handled `thread/closed` notifications cleanly in `CodexAppServerDriver` so idle server-closed threads detach without drift warnings and resume transparently on the next send.
- **Approval command detail visibility:** Expanded and padded plain-code tool-approval `Gtk.TextView` details inside the dialog's single outer scroller so command approvals no longer collapse to a 2 px border in GTK4.

## 0.117.1 — 2026-11-23

- Browser tabs, active pages, file previews and pane visibility now stay scoped to the conversation that opened them instead of appearing across every chat in the window. Switching between conversations restores each chat's own browser tabs and visibility, and mid-session model switches keep the conversation's tabs attached across legs of the same Work.
- Agent browser tool tokens bind to the spawning conversation's scope: background chats can load their own local previews without hijacking the visible pane, while screenshots and site-consent dialogs require the owning conversation to be active.

## 0.117.0 — 2026-11-23

- Headless Claude runs that Helios did not start (scripts, scheduled jobs and other agents using `claude -p` or the Agent SDK) no longer flood the session list: they move to a new *Agent-launched* filter and are left out of *All sessions*, *This machine* and the per-folder filters. Helios's own chats, interactive terminal `claude` sessions and other providers' transcripts are never classified, and sending a message in an agent-launched session adopts it into the normal list.
- Settings → Defaults → Model now persists to its own key and every *New chat* entry point opens on it, instead of reopening on the last-used model. Claude picker rows name the version each alias resolves to, the current aliases stay visible, *Older models* no longer holds the newest pinned versions, and the selection tick follows the current model on every popover open.
- Gemini checks its four local session slots before launching a driver, so a starting or closing process still occupies its slot, and the least recently used idle process is retired at capacity; a send refused at capacity returns to the composer instead of being lost. The *Messages* draft also survives the first cross-provider model switch in a fresh chat.

## 0.116.1 — 2026-11-16

- Hardened mid-session model switching across all six providers: enforced per-conversation model immutability across multi-hop Google detours and legacy migrated bindings, normalized explicit `<provider>:<model>` selectors before driver execution, fenced unacknowledged live and cold-resume model changes across Kimi ACP and Muse so prompts never dispatch on a prior or refused model, and retired idle pooled drivers when `set_model` is refused.
- Preserved `ProductBrief` reference images and guardrails across both `ContinuityCapsule` wire payloads and *Inspect context* previews, excluded target-leg turns from both cumulative and delta capsule sections on rewound pre-migration sessions, and unified `@file` attachment reads under a non-following, bounded regular-file reader so rejected image symlinks never fall through to text reads.
- Kept staged zero-turn model switches intact across sidebar navigation, full window restarts, and multi-batch (`> 8`-turn) composite transcript loads without divider interleaving, and expanded human-readable model attribution chips across all provider catalogs.

## 0.116.0 — 2026-11-15

- Switching the toolbar model or provider inside an ongoing conversation now continues in place instead of starting a separate session window: the mounted transcript stays open, the sidebar keeps a single row across all provider legs, and switches selected while a turn is streaming queue cleanly until the active turn finishes.
- Cross-provider and fresh-leg model switches automatically carry over a bounded, secret-scrubbed `ContinuityCapsule` (`<= 28,000` characters) alongside verified image attachments, active `ProductBrief` guardrails, and unacknowledged turns since each binding's last provider-accepted sequence (`WorkStore` schema v13 with verified pre-migration SQLite backups).
- Multi-leg conversations stitch chronological history across bindings with inline handoff dividers (*Inspect context* shows the exact capsule sent) and per-turn model attribution chips when a conversation spans more than one model.

## 0.115.6 — 2026-11-14

- Work items now maintain a revisioned `ProductBrief` (durable outcome, open acceptance criteria, reference-image dispositions, rejected approaches, explicit user stops, and criterion delivery evidence) across turns, model changes, and structured handoffs for all six providers.
- Local title generation (`title_backend="ollama"`) now supports OpenAI-compatible `/v1` inference servers (`/v1/chat/completions`, `/v1/models`, and `/v1/catalog` lists), strips `<think>` blocks from small reasoning models, and supports optional `0600` `~/.helios/title-auth.json` or `HELIOS_TITLE_API_KEY` authentication (`Authorization: Bearer` or a custom header) scrubbed from child agent environments.

## 0.115.5 — 2026-11-11

- OpenAI reasoning defaults now persist non-Ultra levels (`effort_openai`) across fresh GPT conversations instead of dropping new chats to a model's `low` catalog default, while keeping `ultra` scoped to a single staged session.
- Standing provider instructions across Claude, Codex and OpenRouter now direct sessions to execute unblocked phases end-to-end without pausing at preliminary slices or plan sign-offs, run authorized CLI/git/build/test steps directly instead of handing manual chores back to the user, and close temporary verification windows and tabs before finishing a turn.

## 0.115.4 — 2026-11-09

- Helios presents provider question batches one prompt at a time. Answers go back together after the final prompt, and cancelling any prompt cancels the request.
- Kimi Code now reads the individual questions and choices from its ACP form and returns answers using the original field IDs.

## 0.115.3 — 2026-11-09

- Stopping a Muse turn no longer bricks the session. Stop killed the `muse serve` process before Muse's cancellation could be recorded, leaving the chat blocked on an unconfirmed receipt and unable to take another message; it now waits for Muse's cancelled response and frees the session (a second Stop still forces the process to end).
- The Muse context meter no longer shows turn spend as window occupancy (for example 19.1M against a 1M window). It now shows the context actually resident, refreshed at the end of each turn; sessions with an inflated saved reading heal on their next turn.

## 0.115.2 — 2026-11-09

- A Claude turn refused by the API (for example at the weekly usage limit) no longer reads as an instant, empty success. The CLI reports those turns as `subtype: "success"` with `is_error`/`api_error` set and the refusal in its result text; Helios now books the attempt as failed and shows that text as an error in the transcript.

## 0.115.1 — 2026-11-02

- A deleted or archived session no longer comes back as an empty "Session <id>" row. Its stopped `claude` process wrote its exit records into the transcript after Helios had removed it, recreating the file; the sidebar now remembers what was removed, applies the same removal to anything written later, and checks again once the process has certainly exited.

## 0.115.0 — 2026-10-30

- A sidebar row's trash icon no longer opens a confirmation dialog. It morphs in place into a red *Delete* button while *Archive* slides in beside it, swipe-to-delete style; Escape, a click elsewhere in the list or moving the pointer away folds it back. A confirmed row fades and collapses out of the list.
- *Archive* moves that session's transcript to `~/.helios/session-archive/` immediately, the same move the four-day housekeeping pass makes, and keeps its execution settings and Work binding. Right-click *Delete session…* opens the same inline pair; bulk delete in select mode still confirms in a dialog.

## 0.114.4 — 2026-10-29

- New sessions appear in the sidebar immediately (staged fresh chat, then the started session under its real provider id) instead of waiting for the transcript file, so several sessions can be launched in quick succession.
- Restored sessions show their own model, execution settings and context window on fresh boot without waiting for the catalog worker or sending a message; Muse and Gemini mirrors now record turn usage so their context survives restart.

## 0.114.3 — 2026-10-28

- Close settled questions and approvals across Muse, Claude, GPT and OpenRouter, including cancellation, terminal events and late delivery, while preserving background-agent prompt ownership.
- Use model-specific reasoning levels, defaults and mandatory-reasoning metadata; validate restored/live settings and model changes without creating implicit Ultra leases.
- Show accurate Gemini headless permission choices and omit unadvertised High effort. Refresh reasoning capabilities in the background while keeping UI/send paths cached-only.

## 0.114.2 — 2026-10-28

- Remove internal roadmap references and comment markers from release sources, and use documented example identifiers in tests so the Muse reliability package passes archive ingress checks.

## 0.114.1 — 2026-10-28

- Muse background continuations now stream and persist their replies, and active workflows, subagents and tools protect their sessions from idle eviction.
- Muse typed question answers use the native free-text field; rejected answers remain available to retry.
- Active Goal instructions ask agents to complete all unblocked steps before yielding.

## 0.114.0 — 2026-10-26

- Native Kimi Code membership provider over ACP: managed sign-in, live model/thinking catalogs, streaming turns and plans, tool approvals, images/resources, MCP forwarding, exact resume/fork, native Compact, durable Work receipts and transcripts, Settings/Accounts integration, and provider-safe session routing. Audio and unsupported ACP methods are not advertised.

## 0.113.0 — 2026-10-22

- *Chat in a Worktree* (new-chat menu): an opt-in git worktree of the current repository on its own `helios/…` branch under `~/.helios/worktrees/`, with a new chat in it. The Changes pane commits, pushes and opens a PR from there, and *Remove worktree* deletes the folder once it is clean, keeping the branch. The automatic redirect removed in 0.66.0 stays removed.

## 0.112.0 — 2026-10-22

- Browser pane: new agent tools `browser_click` (selector or visible text), `browser_type` (replace a field's value the way frameworks notice, optionally submit) and `browser_console` (recent console messages and uncaught errors, captured from document start), under the existing per-site consent. A camera button attaches a screenshot of the current page to your message.
- Terminal pane *Run* menu: starts a configuration from `.claude/launch.json` (Claude desktop's Preview format, JSONC tolerated) or a `package.json` `dev`/`start` script in its own tab, then opens `localhost:PORT` in the browser pane once the port answers.

## 0.111.0 — 2026-10-22

- New **Terminal** workspace pane: tabs of your own shell starting in the chat's folder (VTE; `gir1.2-vte-3.91` is recommended). *Send to chat* puts the selected output into the message box as a code block.
- New **Background** workspace pane: the shells, monitors and agents a Claude chat is running between turns (from `background_tasks_changed`), each with *Stop* (the CLI's `stop_task`) and *Output*, which opens the task's live output file in the side pane.

## 0.110.0 — 2026-10-22

- Each saved message of yours has a ⋮ menu: *Rewind code to before this message* opens Rewind on the checkpoint taken just before it, and *Fork conversation from here* (Claude chats) copies the conversation up to that message into a new chat, opens it and puts the message back in the composer to edit and resend. The source conversation is never modified; the Claude CLI resumes the fork with only the earlier context (verified live).

## 0.109.0 — 2026-10-22

- The Changes pane is now a review pane. Diffs are split into hunks under *Staged* and *Unstaged*, with per-hunk and per-file Stage, Unstage and Discard (discards confirm; untracked files go to the trash). A comment button on each hunk collects notes, and *Send N comments to agent* delivers them to the current chat as one message. A commit bar commits staged changes, pushes the branch (setting upstream the first time) and opens a PR/MR with `gh` or `glab` in a terminal.

## 0.108.0 — 2026-10-22

- Send images to the model. Paste an image from the clipboard, drop an image file, or take a screenshot with the new camera button (desktop screenshot portal; works on Wayland). The image is attached as an editable `@path` reference, shown as a thumbnail above the composer, and sent natively: Claude gets image content blocks, GPT gets Codex `localImage` input, Muse gets MSP `image` input. All three were verified end to end (each named the colours of a test image with its tools off). Gemini and OpenRouter still receive the path as text.
- The message you send shows its images immediately, and saved GPT, Gemini and Muse conversations keep them.
- `gir1.2-xdp-1.0` and `gir1.2-xdpgtk4-1.0` are recommended for screenshots.

## 0.107.0 — 2026-10-22

- Images are visible. The transcript parser kept only text, so every image a tool returned, a screenshot from the browser pane, or a picture you attached was dropped. Images now render as thumbnails under the message (Claude tool results and attachments; Codex `imageView`, `imageGeneration` and MCP image results; Muse tool images). Click opens the full image in the side pane, which also renders PDFs and HTML; right-click copies it.
- Tool cards that touched a file (Read, Write, Edit) have an open button that shows the file in the side pane.
- Inline images are written once to `~/.helios/media/` and provider mirrors (GPT, Gemini, Muse, OpenRouter) store a path, so a reopened chat shows the same images without base64 in the transcript.

## 0.106.0 — 2026-10-22

- Add a tabbed browser pane beside the transcript (Ctrl+Shift+B or the header
  button) built on WebKitGTK 6: back, forward, reload, new tab, open in your
  browser, and an address bar that takes a URL, `localhost:PORT` or a file path
  relative to the chat's folder. It keeps its own persistent profile under
  `~/.helios/browser/`, separate from your browser.
- Let agents drive it through the new `helios-browser-mcp` server
  (`browser_open`, `browser_navigate`, `browser_read`, `browser_screenshot`,
  `browser_tabs`), injected per session for Claude, GPT (Codex thread config),
  Muse (`sessionMcp`) and OpenRouter. Files in the chat's folder are served
  through a contained `helios-file://` scheme that refuses anything outside that
  folder (symlinks and frames included) and serves a folder only to its own tab,
  and loopback servers need no approval; an agent opening, reloading or reading any other
  site, file or popup asks you first (the answer covers that tab while it stays
  there; "Always allow" is remembered per host), and tabs you navigated yourself
  are listed as "(not shared)". Each session's folder is bound to a token
  Helios issues at launch, so nothing else on the session bus can claim one.
  The pane's profile blocks third-party cookies, so a page framing a site you
  are signed in to does not carry the sign-in. Large screenshots are halved to
  stay within every provider's message limit. Gemini
  is not wired: Antigravity has no per-session MCP option.
- The package now depends on `gir1.2-webkit-6.0`; a source checkout without it
  shows an install hint in the pane instead of failing.

## 0.105.4 — 2026-10-22

- Show context fill and the tightest account limit beside the context ring
  (`84.2k / 200k · 5-hour 55%`), so usage is readable without hovering. A
  provider that publishes no window size reads `13.1k used` rather than a guess.
- Feed the context meter from every provider: Muse now uses MSP
  `session/contextUsage` instead of cumulative prompt/output counts (which drew
  a near-full red ring), Google derives the fill from each finished
  Antigravity model call, and OpenRouter updates the ring after every tool round
  and no longer zeroes it when a turn fails before any reported request.
- Report Muse's 5-hour and weekly subscription windows (`usage/changed`, plus a
  `usage/read` at session start) in Account usage limits, and tag OpenRouter
  429 rows with the `openrouter` provider so they are no longer filtered out.
- Keep each session's last context fill and each provider's limit rows across
  session and provider switches, and accept account limits reported by a
  background session.
- Add per-session token totals ("This session: 39.0k in · 4 out") to the
  context popover, cap the popover's wrapped notes so it no longer outgrows the
  window and clips the per-category token counts, label Muse replies "Muse"
  instead of "Claude", and give Muse and Google accurate empty-state text.
- Count what a whole Codex turn consumed (growth of App Server's thread total)
  in its footer and session totals instead of only its final request, count
  Google's cached input toward "in", clear a shown OpenRouter rate limit after
  the next successful request, and show a Google fill in the popover and ring
  tooltip instead of guessing a 1M window.

## 0.105.3 — 2026-10-22

- Claude sessions waiting on background work are no longer shut down. A turn can end while background shells, monitors or subagents keep running (the CLI wakes the session when they finish); the 10-minute idle reaper and the live-session cap treated that session as idle and ended it, killing the work. The driver now tracks `system/background_tasks_changed` and both leave such sessions alone.
- The sidebar dot for a session Helios is running follows the driver: mid-turn or waiting on background work shows as working. Read from the transcript alone, the dot flipped to ready mid-turn whenever the newest record was text, under a "working" caption.

## 0.105.2 — 2026-10-22

- Muse's context meter is real: the driver sent cumulative (prompt, output) token totals as the meter's (used, window), so it read "2k max, 100% used". It now reports Muse's own `session/contextUsage` (`usedTokens` / `windowTokens`, ~1M). Muse manages and compacts its context itself; this was a display bug.
- A provider that reports no context window (Gemini via agy) clears the meter and says so, instead of keeping the previous model's numbers.
- Switching models on a chat with nothing started is silent; the picker already shows the choice. Toasts now always close after their timeout, even with the pointer resting on them (Adw pauses the countdown on hover, and toasts appear where the picker leaves the pointer).

## 0.105.1 — 2026-10-22

- Accounts → Gemini shows the signed-in Google account after an agy `/login`. A fresh agy sign-in keeps its token in the system keyring instead of a file, so the row read as "Not signed in"; Helios now falls back to the account agy records in its own log.

## 0.105.0 — 2026-10-22

- New **Accounts** page, first in Settings: every provider on one list with the signed-in email and plan (Claude via `claude auth status`, GPT via Codex App Server `account/read`, Gemini from agy's sign-in token, Muse via `account/read`), and *Sign in…*, *Sign out* and *Switch account…* buttons that open each CLI's own flow in a terminal. The page re-reads accounts when you return; a changed account refreshes the model pickers. OpenRouter's row opens its key on *Providers*. The Claude-only account block on *Settings* and Muse's separate sign-in row are gone; Claude now has its own group on *Providers*.
- Fix Codex App Server probes hanging until timeout about one call in three: the reader waited on the pipe with `select()` but read through a buffered `readline()`, so a response that arrived in the same chunk as a notification was invisible. Model-catalog discovery shared the bug.

## 0.104.2 — 2026-10-22

- A picked model is no longer silently replaced. Starting a new chat left the previous row selected in the sidebar, and a later re-render (deleting a session, changing the filter) re-selected a row, which re-adopted that row's provider: picking Muse Full and sending spawned Claude. A new chat now clears the sidebar selection, and delete and filter changes keep the current selection instead of auto-selecting the newest row (delete still moves on when the open chat itself was deleted).
- Model changes switch in place instead of restarting: GPT sends `model` on every turn, Muse uses the native `session/setModel`, Claude keeps its control-channel switch. Reasoning changes on Muse are per-turn. A model picked while a turn runs is applied in place before the next turn. Only Gemini (model fixed at spawn) and OpenRouter resume the same conversation on the new model; that costs latency, not extra model tokens, since a new model reads the conversation uncached either way.
- Show Muse reasoning: the driver no longer wipes streamed `summary.n` parts when Muse re-sends an empty summary, falls back to committed raw reasoning text, and separates parts. Gemini (agy headless) carries no thinking text, so it still shows only the activity state.
- New sessions appear in the sidebar once their transcript lands (Gemini/Muse/Codex write it only after the first turn is accepted): a one-second file check for up to 30 s, then a single list rebuild.
- Deleting a session no longer leaves a "Session <id>" ghost: Helios stops its own driver before removing the file, refuses (with an explanation) sessions held by a `claude` process it did not start, and treats an already-missing file as deleted.
- A participant that is still starting or mid-turn counts as executing, so switching providers no longer fails with "This Work is already executing". Switching to a provider with no conversation in the Work says it cannot see the other chat; an unverifiable participant explains the refused send; the "preparing this chat" notice names Muse correctly.
## 0.104.1 — 2026-10-14

- Re-adopt a staged session's provider when the background model catalog finishes loading at startup, and block cross-provider sends while the initial catalog is still probing so resuming a Muse or Google session cannot switch to a stale persisted model or start a fresh contextless session.
- Keep initializing Muse and Google resume drivers (`is_initializing`) bound across sidebar refreshes, session routing, and `DriverManager` lookups before `session-started` arrives, preventing duplicate resume processes.

## 0.104.0 — 2026-10-13

- Ship `helios-router-mcp`, `helios-estate-mcp`, and `setup-codex-estate` in
  `/usr/lib/helios/` for packaged `.deb` installs and resolve the packaged
  launcher path when no source checkout is present.
- Upgrade `setup-codex-estate` to support `--replace-manifest`, `--sync-gemini`,
  and `--sync-muse` so all non-Claude CLI providers can share credential-free
  stdio MCP proxy entries, and surface Muse MCP servers in Settings → Tools.
- Grant the work-tracker token to interactive Google sessions at parity with
  the other interactive providers, and populate Google and Muse tool/MCP
  inventories for the Capabilities pane.
- Default session title generation to `first_message` (no model call), align
  Settings built-in model keys with the local engine, hide the Ollama status
  row unless Ollama is selected, and require an existing `llama-cli` binary
  rather than downloading unverified archives at runtime.
- Route `app.quit` (`Ctrl+Q`) through each window's close-request shutdown path
  before exiting so active drivers and UI timers terminate cleanly.
- Account for tool-schema token overhead during OpenRouter pre-round compaction,
  bound oversized single tool outputs via `ContextArchive`, and honor
  `Retry-After` headers on HTTP 429 responses.
- Bind `HELIOS_STATE_DIR`-backed module path attributes dynamically so runtime
  environment changes redirect all state stores without reloading modules.

## 0.103.3 — 2026-10-13

- Add Muse parity test coverage: native provider identity and routing,
  permission-mode parity, fail-closed discovery without a Muse binary or
  a working `muse serve` probe, and the Muse sidebar provider chip.
  No runtime behavior change.

## 0.103.2 — 2026-10-13

- Give Muse a working shell in Bypass: Bypass now starts `muse serve
  --disable-sandbox`, matching Codex full access. On Ubuntu, Muse rejects
  stock bubblewrap and its embedded copy is denied a user namespace, so
  every sandboxed shell call failed. Ask keeps the sandbox; Plan stays
  read-only. Muse sessions also receive the tracker token like the other
  interactive providers.

## 0.103.1 — 2026-10-13

- Fix Muse sessions being rejected as an "unsafe provider identity" on
  send: the window's provider allowlist missed Muse, so every Muse
  session was torn down unsent. Muse also joins transcript-detach,
  session-handoff labels, and the work-store concurrency lanes at parity
  with the other native providers.

## 0.103.0 — 2026-10-12

- Make model selection navigable: the chat picker always shows its search
  field, the Settings default-model dropdown is searchable, and the current
  model carries a checkmark in the list. Duplicate rows are removed at every
  merge point, Anthropic latest aliases collapse to one row per family (the
  twins and pinned versions stay a disclosure or a search away), and
  Settings → Providers → Shown models can hide any model from all pickers
  and bring it back. The selected model is never hidden.

## 0.102.0 — 2026-10-12

- Add Muse (Meta) as a native provider: Helios drives Muse Code over
  `muse serve` (MSP) with the same streaming, tool cards, subagent/workflow
  dock animations, approvals, and durable accounting as the other native
  providers. Sign in with `muse login` or a Meta API key in
  Settings → Providers; models come from the live `model/list` catalog and
  are selectable only when the CLI proves them. The CLI keeps every
  credential — Helios stores no copy.

## 0.101.5 — 2026-10-12

- Fix Google sessions getting stuck after native acceptance: retain the native
  input-step identity in both acceptance and completion receipts, and normalize
  Google's token counters for durable accounting.
- Keep Google user and queued-message bubbles provisional until the CLI confirms
  receipt. Preserve the next draft during initialization instead of launching a
  competing session.
- Restore Google's activity-clock contract for idle reaping and LRU eviction,
  record the effective model and permissions, and avoid cancellation errors when
  intentionally stopping a completed chat.
- Run native Google driver, window-accounting and checkpoint regressions with
  GTK under Xvfb in the required CI check.

## 0.101.4 — 2026-10-10

### Fixed

- User prompts submitted while the Google CLI driver initializes are buffered as pending rather than rejected, automatically dispatching to the native CLI once native initialization completes.
- Aborted or interrupted Google session startups cleanly release buffered prompt attempts and execution lanes.

## 0.101.3 — 2026-10-10

### Fixed

- Google provider identity is recognized by the session manager and live driver registry so native session starts are accepted rather than rejected as unknown provider identities.
- Google assistant labels and transcript views display the proper provider name and avoid overwriting Claude's tool snapshot.

## 0.101.2 — 2026-10-10

### Fixed

- Google model selection groups reasoning variants (low, medium, high) into base models with the effort level selected through the execution toolbar instead of displaying separate model dropdown entries.
- Google sessions support all standard permission modes (Ask, Accept edits, Auto, Bypass, Plan, Never ask) with appropriate CLI flags (`--dangerously-skip-permissions`, `--mode plan`, `--mode accept-edits`, `--sandbox`).

## 0.101.1 — 2026-10-10

### Fixed

- Google models and labels now come from the live Antigravity catalog, without guessed models or context sizes. Account sign-in is verified through native quota results.
- Google sessions use Antigravity's persistent streaming protocol, native conversation IDs and terminal results, including guarded Work admission and uncertain-delivery handling.
- API/custom provider configurations and AI-credit fallback are refused on the Google account route; the separate Gemini CLI is no longer treated as an interchangeable transport.
- Google Settings shows the actual account/discovery status and refreshes model choices without blocking the main loop.

### Changed

- Google sessions offer Never ask with terminal sandboxing; workspace edits remain possible under the native CLI's policy. Added setup instructions and a separate-worktree trial workflow.

## 0.101.0 — 2026-10-06

### Added

- Native Google subscription support via Gemini CLI / Antigravity (`agy` / `gemini`).
- Unified session model dropdown grouped by provider with direct subscription routing.

### Changed

- Removed the segmented Claude / GPT / OpenRouter provider toggle from the main header bar in favor of per-session model selection.
- OpenRouter catalog strictly excludes models from native subscription providers (Anthropic, OpenAI, Google).

## 0.100.0 — 2026-10-06

### Changed

- Claude usage limits now show native percentages and readable weekly/extra-usage labels; active tool progress shows the CLI's elapsed time.
- Codex hook failures and blocking decisions appear as concise transcript notices, with private context excluded.
- The Codex protocol compatibility manifest now targets CLI 0.160.1.

### Fixed

- Codex quota buckets no longer inherit another bucket's windows or blocked status, and recovered limits and removed windows update correctly.
- Unavailable quota percentages stay unknown, and unchanged quota rows avoid redundant widget rebuilding.

## 0.99.8 — 2026-10-04

### Fixed

- The Release workflow's build artifact is now `helios-debian-candidate` and carries the package with its own `SHA256SUMS.txt`, so a downstream archive can check that the released `.deb` is byte-for-byte the one CI built for the tag.

## 0.99.7 — 2026-10-04

### Changed

- Extra instructions for every session (Claude, GPT and OpenRouter) now come from optional `*.md` files in `$XDG_CONFIG_HOME/helios/system-prompt.d/`, read in name order at startup. Helios no longer ships a built-in work-tracker policy.
- The cross-machine session pool defaults to `$XDG_DATA_HOME/helios/session-pool`; `HELIOS_SESSION_POOL` still overrides it, and the pool stays inert until the directory exists.
- The Shared pane's endpoint and key are read from `HELIOS_SCRATCHPAD_URL` and `HELIOS_SCRATCHPAD_KEY` (renamed; set these if you use the pane). Both are stripped from agent environments.
- `scripts/build-deb.sh` is now `scripts/build.sh`: it builds the `.deb` only and runs `lintian` when installed. Releases are built and published by the repository's Release workflow.
- Development happens in this repository: pull requests are reviewed and squash-merged here.
- CI runs on `ubuntu-24.04`, and the README footer links the whole suite.
- `system-prompt.d` is capped at 64 KiB in total; a file that would pass the cap is skipped with a warning.
- `scripts/install-helios-router-service` takes the client user from `HELIOS_ROUTER_CLIENT_USER` or `SUDO_USER` and no longer has a built-in default.

### Fixed

- The router service installer works from a source checkout: `deploy/helios-router.service.in` is now part of the tree.
