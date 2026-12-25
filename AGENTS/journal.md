# Helios — Session Journal

## 2026-12-25 — Move what pulses with one slow timer

- Replace the eight endless CSS animations with one timer (`widgets/_pulse.py`). GTK works on an endless animation at the full rate of the display, and `steps()` only changes its picture less often.
- Let all pulses share one beat: two seconds with six new pictures, because they fade in three steps and hold still in between. A smooth fade with twelve pictures a second still took 2 % more than nothing. On a Mac a new picture costs about 2 ms of CPU, whatever moves in it and however big the window is, so only fewer pictures help. In a window of 1700 by 1200 with glass, one dot took 6 to 9 % of a core and three as much; now 1.7 % and 1.4 %, with 0.9 % at rest. A running turn went from 10 % to 6.6 %: twelve pictures a second for the spinner, and the change of the word every few seconds.
- Fade the opacity only. The glow around a dot used to grow as the dot faded; it holds still now. `rest_while_hidden` is gone again, because the timer leaves alone what is not mapped, and a test forbids endless CSS animations.
- Measure in the running app, too, and not in its first minute: compiling shaders tripled the price of a picture there.

## 2026-12-25 — Make deleting a chat recoverable

- Move a deleted chat to the trash. Helios unlinked its transcript and its folder. They are the only copy, and Claude's own app uses the same ones, so *Select all* and *Delete* erased the history of every chat in both apps.
- See the chats that are open in Claude's app. Helios refuses to delete or archive a chat that another process runs, but it looked for the id on the command line, and the app starts `claude` with `--args-from-env`. A plain `claude` in a terminal has no id there either. Claude keeps `sessions/<pid>.json` for each process, so Helios reads the id from that too.
- Leave the chats of Claude's app where they are. The archiving after four days and the clean-up of old throwaway projects moved them too, and that app then listed them without their history. Its transcripts say `claude-desktop` in their first `entrypoint`.
- Forget what was removed three seconds later, when the stopped agent has certainly exited. Until Helios closed, it removed a chat again that someone had put back.
- Keep a chat that the trash refuses, and say so. Some network and system drives have no trash.

## 2026-12-24 — Let macOS draw its own sidebar

- Put a real, empty macOS window behind the GTK one: a split view with a sidebar item. Its blur is the system's by construction, for every version and setting, and no longer a glass of ours under a tint. Measured beside a sidebar made only from Apple's parts, at the same place and size, no colour differs by more than 2 of 255: dark, light and unfocused.
- Say in the program that it was built for macOS 27 (`packaging/helios.spec`). PyInstaller's program says 15, and for such a program macOS keeps the look of that time: another sidebar, other menus and dialogs.
- Turn the spinner beside the message box in twelve steps a second. GTK's redraws at the display's rate, 120 times a second on many Macs. It was a third of the work at the start of an answer.
- Lay a streaming answer out once a second while the window is covered, and at once when it shows again. macOS tells which windows are covered. An answer of 3,900 characters in eight seconds took 17 % of a core before, visible or not, and takes 13 % visible and 7 % covered now. What is left is mostly the layout of the growing text.
- Stop endless CSS animations of what is not shown (`rest_while_hidden` in `_motion.py`). GTK runs them behind a closed revealer and on the other pages of a stack, even before they were ever shown. The pulsing dot of the activity line had every active window redrawn 120 times a second on a Mac: 5 % of a core at rest in the test window, 10 to 14 % in the real app, 0.4 % now. An inactive window pauses its animations and hid this in every measurement so far. Measure with `is_active()` true.
- Keep the Mac awake while an agent works. When it fell asleep, the agent stopped. A chat that waits for an answer does not count, nor one that only left a server running.
- Never run foreign code as Helios. The Mac app takes `-ISc CODE` and `-m MODULE` like Python, and macOS gives what the user allowed Helios to whatever runs that way, if somebody opens the app with it. `own_code.py` refuses that. Helios's own modules still run, and so does code from a shell, with the shell's permissions.
- Show on the Dock icon how many chats wait for an answer, as Mail does with new messages.
- Switch off corrections in web pages (`WebAutomaticSpellingCorrectionEnabled` in `webkit_mac.py`). Before macOS 27, the bubble that offers one runs an event loop of its own inside the app. On macOS 26 it put the click that closed it in front of the older movements of the pointer, so GTK gave the click to the page. On macOS 15 the next Command+A had no effect and Helios could not quit. Putting the events back in order helped on 26 only. The click check had failed for this once before, which looked like a slow machine: a window that always redraws rarely left macOS the time to show the bubble.
- Set the limit for open files on a Mac. An app from the Dock gets 256. Started from a shell that allows a million, the terminal pane crashed as it opened: VTE reserves room on the stack for each file that could be open.

## 2026-12-24 — Make the Mac app draw, resize and look right

- Draw every part of a Mac window. GTK moved the tiles of a window when a pane opened or closed, but refreshed only some, so the header showed scraps of an old picture. `mac.py` now gives it nothing to move. `docs/gtk4-gotchas.md` 17 has the details.
- Keep the size macOS gives a window. GTK undid every second change that was not a drag, so tiling and the green button often did nothing.
- Let a chat get as narrow as its window. The folder in its heading could not shorten, and a deep one kept the whole chat 1,400 pixels wide, cut off on the right. Names, addresses and hashes in replies break now, on every system. A window stops where its open panes no longer fit.
- Show all rows of a table with five or more columns. GTK reserved the height of cells that do not wrap. Such a table scrolls sideways now before its cells get too narrow to read.
- Lay out only the turns on screen while the window changes size, and keep the turn someone reads where it is. On a Mac with 140 long turns, resizing went from 29 to 60 frames a second. Open the last 24 turns at first, and use unchanged rows of the session list again instead of building all of them.
- Read a chat from its end. Opening one read and parsed the whole file while the window stood still, to show its last 24 turns: 3.2 seconds for a chat of 950 MB, and a second for 300 MB. `read_last_turns` stops as soon as it has them, so both open in 0.2 seconds or less. *Load earlier* read the whole file too and works the same way now. It no longer says how many turns are left, because nobody counted them. A chat that went from one provider to another still reads all of its files.
- Search a whole chat, not only its first 8 MB, and stop as soon as someone types on.
- Keep what the chat files say about their provider from one start to the next, in `transcript-evidence.json`. Every start read all of them from beginning to end: 11 seconds of one processor core for 6 GB of chats, and 2 seconds now. The rules when to read a file again are the same as while Helios runs. A script compared the answers with a full reading 526,000 times, over random changes and 42,000 restarts, and they always agreed.
- Keep GitHub's Windows 11 machine from offering to install Linux. The offer came back while a check ran, lay over Helios and took its clicks and keys.
- Show the same icons as on Ubuntu. macOS and Windows have no icon theme, so they fell back to Adwaita's, and the globe beside the name was a drawing of our own. `HeliosYaru` has the ones Helios and GTK use, and a test finds a missing one. Linux keeps the theme of its desktop.
- Use the system's glass on the Mac: Liquid Glass from macOS 26 on, and the plainer material before. The old material was plain grey as soon as another window was in front. Its tint is measured against a white and a black desktop.
- Write code in Menlo there. Inside the app, the font that libadwaita asks for turned into Helvetica.

## 2026-12-24 — Sign on an Intel Mac

- Run the signing job on an Intel Mac. GitHub often has no Mac with an Apple chip. It then starts the job again, and every start needs a new approval by the owner; 0.133.0 needed two. Signing runs nothing of the app, so the chip does not matter. Building the app and opening it stay on Apple's chips.
- Before the next tag, start the macOS workflow once by hand with *sign*. A trial signed and packed the app on an Intel Mac, but without the certificate and without Apple's check.

## 2026-12-24 — Wait for the click

- Let the check of clicks and keys wait until the cursor is in the message box. It typed half a second after the click. On a slow machine that was too early: the word went into the page beside it, and the check failed on a Mac and on Windows on the same day.

## 2026-12-24 — Prepare 0.133.0

- Release the signed Mac app and the notice about new versions. It is the first tag that waits for the owner's approval before it publishes anything.
- Take *Open Anyway* out of the README. Version 0.132.0 still needs it, but the README describes the latest release.

## 2026-12-23 — Say when a new version is out, on macOS and Windows

- Ask GitHub for the latest release when a packaged Mac or Windows app starts, at most once a day, and show a notice with a button to the download page. Nothing else brings these two a new version. Linux has APT and the Snap Store, and a run from source has Git, so neither ever asks.
- Send only the name *Helios*. Python would add its version, and GitHub refuses a request without a name.
- Stay silent without a network, at a limit and after an answer that makes no sense. An attempt that failed counts for its day too.
- Keep the notice until it is dismissed, because the next one comes a day later. Notices can have a button now.
- Try it in the installed apps against a stand-in for GitHub. The button opens the real browser there, so that check is the last one.

## 2026-12-23 — Start again when there is no Mac

- Open the Mac app only after it was built. Since the signing job came in between, the check also started when the build had found no Mac. It failed without an app, `again.yml` saw a real failure, and nothing started again by itself.

## 2026-12-23 — Sign the Mac app

- Sign the Mac app with a Developer ID and have Apple check it, so that macOS no longer stops the first start. Only a release does that, or a run of the macOS workflow started by hand with *sign*. The Windows installer stays unsigned.
- Keep the certificate away from the build. The build job installs packages from Homebrew and PyPI, so it has no secrets. A job of its own signs the finished app, with nothing but `packaging/macos.sh` and Apple's tools. Its secrets are in the environment `signing`, which opens only for `main` and version tags and only after the owner has approved the run.
- Test Apple's hardened runtime in every build. An unsigned build gets the same limits, so a pull request shows what they break. They stopped the app from compiling search patterns: searching text took five times as long, and the terminal's search failed. `packaging/entitlements.plist` allows that again.
- Treat the finished app as a stranger's in the signing job. Its file names come from a build with other people's packages, and a name of two lines could hide an option for `codesign` that rewrote the script while the certificate was readable. Such an app is refused now, and the certificate is out of reach before anything touches the app.
- Do not ask the owner a second time after a refusal. `again.yml` starts jobs that never had a machine, and a refused one looks the same.

## 2026-12-23 — Prepare 0.132.0

- Release Helios for macOS and Windows together with the Debian package and the Snap. It is the first tag that builds and publishes all four, or nothing.
- Name all four downloads at the top of the changelog.

## 2026-12-23 — Read only what a chat file gained

- Follow a chat file instead of reading it again. To know whose chat it is, Helios reads the version markers in all of its lines. It did that anew after every change: every two seconds for the sidebar, and once more when a chat was opened or resumed. An active chat of 142 MB took 360 ms each time, and takes less than 0.1 ms now.
- Start over when it is not the same file any more, did not grow, or no longer has the bytes that were read last. The answer has to stay as strict as before: it decides which program gets a chat to resume. A script compared both ways on 42,000 randomly changed files, and they always agreed.
- Read only the first 4 kB of a tool call that is still arriving, for the line above the composer. It parsed the whole call again for every fragment: one second of work for a file of 70 kB, and 0.07 s now. A long command shows how it begins, instead of nothing until it is complete.
- Keep the version markers of the providers in one table. There were two, and a comment asked to change both.

## 2026-12-23 — Remove the Missions window

- Remove the window for the missions of an external `tandem` program. Only its own notification opened it, and only the open window could send that notification, so nobody could get there any more.
- Remove what belonged to it alone: the reader for the mission files, the notification kind, the styles, and the setting `notify_on_mission_gate`, which had already lost its switch in Settings. `HELIOS_TANDEM_BINARY` and `TANDEM_STATE_DIR` have no effect any more.
- Withdraw a notification that an older version left behind at the next start, whatever kind it was. That already worked; a test covers it now.

## 2026-12-22 — Helios for macOS and Windows

- Run the same program on every system. GTK 4 and libadwaita exist for both, so there is one window, one set of drivers and one stylesheet, and a design change reaches all of them. What differs is in few places: `desktop.py`, `mac.py` and `windows.py` for the window, `backend/process/host.py` for processes, `_windows.py` for what Python lacks there.
- Give each its own manners. The Mac has its window buttons, its menu bar, ⌘ shortcuts and a sidebar that lets a little of the desktop through. *Translucent* moves that behind the conversation, as on Linux. Windows has its buttons and its text. Both follow the system's colours and text size.
- Show web pages with the system's engine: WKWebView on the Mac, WebView2 on Windows. `webkit.py` keeps the small part of WebKitGTK that Helios uses, so the browser pane, the previews and the agents' browser tools are the same code everywhere.
- Hold an agent and everything it started together. Linux and macOS have sessions and process groups, Windows has job objects. A process is known by its number and its start, on every system: numbers come back, and on a Mac 1 is the system itself.
- Never ask Windows about a file on another computer because a page or an agent named it. The question alone signs the person in there.
- Take `@C:\…` for what it is. A quoted reference lost its backslashes, and the space that keeps an agent from attaching files was only put before paths with a `/`.
- Start the program behind an npm command, not its `.cmd` file. `cmd.exe` reads the arguments a second time: it drops everything after a line break and runs what follows an `&`. A file Helios cannot read gets no such text. Windows also has no `exec`, so the estate proxy stays and ends with its server.
- Let Claude end its turn by itself when someone presses *Stop*, on Windows too, because that is when it saves the answer so far. There is no SIGINT there, so Helios sends Claude's own interrupt message and closes its input.
- Answer macOS when it asks to quit. GTK does not, and macOS then cancels the logout.
- Close a page the moment its tab closes. Its signals were connected to itself, so it played and computed on until Python next looked for cycles.
- Expect C on Windows to end the app without a word when it gets a date format or a file number it does not know. `%-d` in three date labels did that to every session with a dated message. `_windows.py` turns such a call into an error, as on Linux.
- Name the fonts on Windows. What Pango calls *monospace* there is Courier New, and *Sans* is Tahoma.
- Show notifications on Windows through Windows itself. GLib shows them too, but a click on one of its own does nothing, so *Claude finished* would not lead to the session.
- Open the session when someone clicks *Claude finished*, on Linux too. The call had a name that Python does not know, and the error was swallowed, so the click only brought the window.
- Give Windows' message bus five seconds. All GTK programs of a person share one there, and when another of them started it with a different home folder, GLib waits for an answer for ever. Helios then opens without it and does not notice a second start.
- Name Helios's own icons `helios-…`. GTK prefers a coloured icon of the system's theme over an app's own with the same name, on Linux too.
- Package both with PyInstaller: a disk image for Apple silicon, an installer for one person on Windows. Neither is signed yet.
- Test the installed apps on clean machines. `tests/smoke_native.py` opens them the way a new owner does, then runs each check in an app of its own: an agent turn with a stand-in, the browser pane, real clicks and keys, the folder picker, a notification. Its pictures are attached to every run.
- Give simulated input on a Mac what real input has: a pointer that moves before it clicks, and keys at different times. GTK takes a click at the place the pointer was last, and tells keys apart by the millisecond, so *tree* typed at once arrived as *tttt*.
- Say nothing at the start when Claude Code is not installed, on Linux too. Helios listed what the missing program *cannot do*, which is the first thing someone reads on a new computer. The message on sending now names the remedy.
- Checked live on a Mac, without a window: Kimi Code 2.7.2 and Muse Code 1.4.6 each answered through Helios's driver, and a stopped answer of Kimi's ended at once and left no process.
- Release all four together. One tag builds Debian, Snap, macOS and Windows, and publishes nothing if one of them fails.
- Start a job again that never got a machine. GitHub is short of Macs and gives up after 15 minutes, so a release would often have waited for a person. A job that had a machine and failed stays failed.
- Call only one job *tests*. `main` requires the check of that name, and GitHub takes any job called so for it: a Windows run could stand in for the tests on Linux, and a missing Mac could hold up every merge.
- Known gaps: no terminal inside the window on Windows, desktop control stays on Linux, and the installed apps do not update themselves.

## 2026-12-22 — Remove functions that nothing calls

- Remove 17 functions and methods that no shipped code calls, found by searching the whole tree for each name and checked by hand. Names that are built at run time, such as the browser pane's `_tool_*` methods, were left alone.
- Remove the old Haiku session summary with them. Automatic archiving stopped using it, and nothing else ever passed it in. Archiving still accepts a summarizer from its caller.
- Remove only tests of those functions. Functions that tests use to look at other behaviour stay.
- No behaviour changes.

## 2026-12-22 — Show what an agent checked for a checklist item

- Add `goal_report_check` to the tools that Helios gives every agent. The agent names one item of the user's checklist, what the check showed, and what it did and saw. The goal dialog shows that under the item, and the goal strip counts what waits for the user: *N to review*.
- Keep the decision with the user. A report never ticks an item or takes a tick back, and it cannot add an item. What the user says is wrong with an item makes an earlier check void until there is a new one.
- Name the tool in the goal context of a checklist, so agents use it without being told.
- Answer Muse and Kimi when they ask to use it. It only adds a note in Helios, and a dialog for each report would be noise. Claude already lets Helios's reading tools through, and Codex does not ask for them.
- Keep the 48 newest checks of a brief. It kept the oldest.
- Tell the next model what a check showed. Its record in the shared history was called *Delivery verified*, also for a check that failed.
- Take reports also for a goal that an older version saved or that came with a fork. The brief did not hold its items until the goal was saved again.
- Tell two items with one id apart when a brief is read. Older versions could give two items the same id, and a check of one would have shown under both.
- Checked live in the complete window with Claude Code 2.1.355, Codex 0.179.0, Muse Code 1.4.6 and Kimi Code 2.3.2: each reported a check, no dialog opened for it, and the item stayed open. Claude reported by itself in this small task, the others when the message asked for it.

## 2026-12-22 — Accept or correct one checklist item

- Connect the product brief to the user's decisions in the goal dialog. A tick is the user's acceptance of that item. The brief recorded it as a verified check, so handoffs and shared context went on listing accepted items as open.
- Add a button to each saved item to say what is wrong with it. The words untick the item and go to the chat as a message. The brief keeps them until the user accepts or removes the item, and shared context names the item they are about.
- Keep checks and acceptance apart. A check that an agent reported no longer closes an item, and a tick no longer claims that something was verified.
- Give a new item an id that no other item or check has. After an item was removed, a new one could get the id of another.
- Empty the brief's objective and checklist when the goal is cleared. Shared context went on quoting them. The user's stops stay.
- Show *N to correct* on the goal strip instead of the readiness stage, which said *design only* for any checklist.
- Save the goal in the chat the dialog was opened for. After a notification opened another chat behind it, that chat's goal was overwritten.
- Scroll the goal dialog as one page and fit it to a narrow window. The checklist had its own scroller, which could shrink to a single row.

## 2026-12-22 — Write to one running subagent

- Add a message button to the Agent Dock, next to the stop button. Muse takes the words with `subagent/sendMessage`. Claude Code answers its own request for this only to Anthropic's app, so Helios asks Claude to pass the words on with its `SendMessage` tool, as a visible message of the user's. A background agent reads it before its next step.
- Show the button only where the message arrives in time: for a running Muse agent, and for a Claude agent in the background that accepts messages. Claude waits for a foreground agent, so it would pass the words on after the agent's report. GPT's own subagents are off in Helios.
- Keep Claude's background agents on the dock, with their clocks, when the user writes again. The dock forgot them with every new message although they went on working.
- Leave shell commands out of the dock. Claude Code 2.1.355 sends `task_started` for any command that runs for a few seconds, also inside a subagent, and each one showed up as an agent.
- Show a Muse agent as complete when it has answered (`controlStatus: resultReady`). Muse keeps its item `inProgress` for more work, so a finished agent stayed *Working* and counted as background work. An agent that gets more work after its answer is a new row.
- If the agent finishes while the user still writes, the words go to the composer.
- Checked live in the complete window with Claude Code 2.1.355 and Muse Code 1.4.6: an agent that was told to answer *apple* got the message and answered *banana*.

## 2026-12-22 — Ask before GPT uses an MCP tool

- Show the approval dialog when GPT wants to use an MCP tool that can change something. Codex asks for that with `mcpServer/elicitation/request`, and Helios declined every one of those without a word. GPT was told *user rejected MCP tool call*, so outside Bypass such tools never ran.
- *Allow for this session* covers every use of that tool until the chat's Codex session ends, and is there only if Codex offers it. Codex can also save a lasting rule in its own settings; the dialog does not offer that.
- Keep declining a form that an MCP server sends by itself. Codex marks its own question with `codex_approval_kind`.
- Go by the mode a GPT turn was started with. After a switch to *Bypass*, *Plan* or *Don't ask* during a turn, that turn still asks, and Helios refused all its requests without showing them.
- Checked live with Codex 0.179.0 and a made-up server in the complete window: allowed once, for the session, and refused with typed words.

## 2026-12-22 — One approval dialog for every provider

- Show the approvals of Claude, GPT, Muse, Kimi and OpenRouter in one dialog, built by the new `process/approvals.py`: what the agent wants to do, its reason, the whole command or diff, what a wider answer covers, and the same buttons (*Allow once*, *Allow for this session*, *Deny*). GPT, Muse and OpenRouter still had the old list with a preselected answer and *Submit*.
- Answer every part of a compound command for Muse. It asks about each part of `a; b` in turn and announces the next one with `approval/updated`, which Helios ignored, so the chat waited for good after *Allow once*. *Allow once* now holds for the whole command on screen. A rule that Muse saves covers one part, and its question about the next part appears.
- Let the user say what to do instead, in the dialog, for every provider. Claude, Muse and OpenRouter get the words with the refusal. Claude gets them in Claude Code's own sentence, because with other wording the model took them for one more tool result. GPT and Kimi take no comment, so the turn ends and the words go out as the next message, before anything already queued.
- Show the file changes and the whole command for GPT. Its approval request names only an item, so the dialog now reads the changes from the item that came before. Extra permissions, a requested folder and the network host are listed in full; the list used to stop after 20.
- Name the folder a command runs in only where Helios knows it. Muse can move one call with `workdir`, and that folder is shown. Claude stays where an earlier `cd` went and does not say so, so its dialog names the project folder. GPT names neither a command nor a folder when it asks about a network host.
- Keep a message that is on its way at the head of the queue. A declined mid-turn correction went in front of it, so its receipt did not remove it and GPT got it twice.
- Drop *Cancel turn* from GPT's dialog. *Deny* lets it carry on, and the stop button still ends the turn.
- Do not offer Claude's tool-wide rule for a file change when the CLI itself suggests only *auto-accept edits*.
- Select nothing in advance in a question from any provider. *Submit* waits for a choice, and a stray Enter answers nothing.
- Write GPT's file changes and shell commands in the transcript as the other providers do: a new file is a *Write*, and `/bin/bash -lc '…'` shows the command inside.
- Checked live with Claude Code 2.1.355, Codex 0.179.0, Muse Code 1.4.6 and Kimi Code 2.3.2 in the complete window: an approval, a refusal with words, and for Muse a command of three parts, once and with a saved rule. The OpenRouter dialog was checked with a stand-in answer.

## 2026-12-22 — Remove panes and tools that nothing opened

- Delete the Plan, Shared Context and Capabilities side panes. The workspace drawer has held only Changes, Terminal and Background since 0.127.0, and the window kept branches for panes it never built. Plans stay in the progress strip and the *Execution plan* dialog; project memory and missions stay in their dialogs.
- Delete what only those panes used: the session insight and plan summary readers, the capability inventory, their styles, and the half of the scratchpad client that read entries. Handing a session off still writes to it.
- Delete the specialty tool registry with its schemas, verifiers and metadata. It was written for the Helios Router, which 0.125.0 removed, so nothing could dispatch those tools.
- Delete `provider_identity`. The entry for 0.125.0 kept it as persisted Work identity, but no module ever imported it and nothing it defines was stored. Works keep identifying their provider by the ids in `model_catalog`.
- No behaviour changes. About 5,100 lines of program code and 3,100 lines of tests go. The tests that remain check the progress strip and the agent dock instead of a stand-in for the old pane.
- The Codex driver still emits `diff-updated`; no window listens to it, because Changes reads the working tree.

## 2026-12-22 — Send messages typed after a model change, in order

- Keep messages that were typed after choosing another model during a turn until the provider confirms that model, then send them in order. Claude, Muse and Kimi confirm it in a later frame, and the window refuses a message until then. So the first message came back to the composer while the second went to the provider's queue. Claude then sent the second one first. Muse and Kimi sent neither, and every later message lined up behind it.
- Do the same when switching back to a provider whose process still runs on another model. If that process refuses the model or exits, Helios sends the messages to a new one. Muse exits without an answer, so its messages return to the composer.
- Make the switch only after the driver has let go of the turn and sent what it still had queued. GPT sent the second message while the first waited for its checkpoint, and the first was then lost. OpenRouter reports the end of a turn before it lets go of it, so a switch away from it never ran and later messages waited for good.
- Hold a driver's queue while a message that was typed before it waits for its checkpoint. OpenRouter refused the first of two quick messages because the second was already in its queue, and both came back to the composer. Muse sends its queue as soon as it has resumed, so the second could go first.
- Return all of them to the composer, in order, when the provider refuses the model or exits in its own chat (also during a turn), when the chat is stopped (`Esc` works while they wait, also without a process), when OpenRouter pauses, or when the first of them, or a message before them, is refused for another reason. An error that returns an older message from its checkpoint returns them too, even if the provider is busy with a turn of its own. What is typed after a stop is sent.
- Make the switch as well when no result follows: after a refused message, after an exit in the middle of a turn and after GPT has compacted the chat. It waited for good. Whatever else can end a turn without a result, the next message makes a waiting switch look again.
- End the wait when a model of another provider is chosen, so a provider that never answers cannot hold the messages. Its late answer no longer changes a chat that has moved on. Another model of the same provider follows once the first is answered, because a driver takes one change at a time. Claude's said yes to the model that it was about to leave. A stop before the answer keeps that last choice, and two refusals in a row leave the model in use selected. Only the model that the process has confirmed counts as the one in use.
- Keep waiting messages with their chat. New Chat replaced them with the composer's text, so an empty composer erased them. Emergency Stop could file them with a provider used earlier in the same chat, drop a message that was on its way to GPT, or leave them waiting if no process ran. Both stops now return them before they turn to the drivers. Going back to the first model in a chat without a process erased them as well.
- Checked live in the complete window with Claude Code 2.1.355, Codex 0.179.0, Muse Code 1.4.6, Kimi Code 2.3.2 and the OpenRouter driver, which got a stand-in answer: another model chosen during a turn, then two messages. Also from Kimi to OpenRouter and the other way round, and New Chat with Kimi before the messages were sent. The previous code fails in every case. With Claude, Muse and Kimi, a choice that was reversed before the provider had answered ends on the last one.

## 2026-12-22 — Make Kimi's dialogs and messages read like the others

- Read Kimi's tool frames by contract. The opening frame names the tool, argument frames are cumulative JSON, and later titles are prose for people. Transcripts now show the tool, its readable arguments, a checklist for todos and one *Thinking* row. Reasoning no longer runs into the answer.
- Open approvals and plan reviews as a dialog with one button per answer. Approvals show the whole command, diff or arguments and what a session grant covers, including Kimi's loose matching of a leading `./`, quotes and capital letters. Text that is cut says how much is missing. Nothing is selected in advance, and a stray Space or Enter answers nothing.
- Follow Kimi out of plan mode. Approving or dropping a plan makes the CLI leave plan mode without telling its client. Helios stayed in Plan, so every edit of an approved plan was declined. A plan can also come without a streamed call, from a sub-agent or from a turn that Kimi started by itself. Typed changes to it wait in line and never stop the running turn. Approving it leaves Plan as well, because Ask still asks about every edit.
- Keep that change of mode in its own chat. When a switch to another provider waits for the turn, the next provider's chat took the looser mode over. Claude's plans had the same fault.
- Resume a chat that was in plan mode. Kimi answers a repeated `session/set_mode plan` with an internal error, also after `session/resume`, so Helios enters plan mode from default.
- Send typed plan changes and own-word answers at once. Kimi's ACP form drops values outside its options and its permission answer has no comment. Helios ends that turn and sends the words first, shown as queued until Kimi takes them. A turn that only asked in the background goes on with its work, and the words wait in line. They quote each question in full. Previously they waited until Kimi had finished guessing.
- Complete a waiting switch to another provider only after such words have had their turn. Before, the switch went first. The plan that Kimi then submitted waited in a driver that nobody saw, and held up the chat.
- Build an approval from the arguments Kimi streams before it asks. A sub-agent's request has only a one-line summary, cut at 50 characters. The dialog says so and names no folder, because the command may run elsewhere. The call's card names the action while the dialog is open, not only after the answer.
- Keep an answer tied to what was shown. A fixed label such as *Deny* comes only from an option's kind. A second request under an open ID is refused. The button of an approach reads *Start: …*, because the model may also name one *Deny*, and one that it names *Revise* cannot start the work. An own-words answer quotes the question, but a `@/path` in it attaches nothing: a space goes after the `@`, which holds in the queue, in a draft and for the next provider.
- Close a dialog at the end of a turn only when it held up that turn. Kimi can ask in the background, and an agent can outlive the turn that started it. Helios closed every dialog then, so an answer was lost and an agent waited for ever. A late answer goes out as a message of its own, behind what is already queued. It never stops or answers a later turn, which does other work. Answering the request itself makes Kimi start a turn that its ACP server reports to no client. A finished background command does the same, and a prompt sent meanwhile ends at once without a word. A question from such a turn gets its reply directly, because the turn waits for it and holds up every later message. Helios now reports that turn as failed and keeps the queue, instead of showing nothing.
- Hold a prompt that is sent before Kimi confirms the permission mode. A queued message waits as well and goes out once. Kimi, Muse and Gemini free the reservation of a held first prompt that is refused at the last moment, and return a refused queued message to the composer. Before, the chat refused every later message.
- Redact secrets with one shared function in all three drivers that show arguments. Never cut a Claude command in its approval, which used to drop everything after 20,000 characters without a word.
- Size rows and dialogs after their first layout. A text view measured before it had a width kept that height, which cut off opened tool rows and one-line code blocks for every provider. Release a closed dialog's children, which kept it in memory.
- Name the edited file in the status strip for providers that call it `path`, and show *Asking you* during a question or plan review.
- Leave an agent's own plan draft out of *Files changed*.
- Say why a turn stopped early (response limit, refusal). That error also returns queued messages to the composer. Before, they stayed in the queue and nothing sent them.
- Send typed plan feedback that happens to match a button, such as an approach's name, as words. It never presses that button.
- Return Kimi to its previous mode when it refuses a switch to Plan, because the switch starts by leaving that mode. A prompt sent meanwhile waits.
- Keep Kimi's notices about a compaction out of the answer, also when it is cancelled or blocked. Call one automatic only when Kimi announced it.
- Show the address of remote media in a tool result. Helios does not fetch it, and it was dropped.
- Mark a failed Kimi tool call as failed, also when it has no output. Until now the outcome of the whole turn decided that, and a call without output stayed *running*. A call that its turn left open is closed as unfinished.
- Accept plan entries that call their text `content`, as ACP does. Kimi's checklist stayed empty.
- Checked against Kimi Code 2.3.2 with recorded and live sessions: a typed plan change, a new plan, its approval and both edits, a question answered in own words, and a resumed plan chat. The previous code failed the approval and the resume.

## 2026-12-22 — Prepare 0.131.0

- Align the package version, installation instructions and release notes.
- Include the existing activity observer for local clients that share a profile. The process running a turn retains control.

## 2026-12-19 — Archive every selected session

- Add *Archive* beside *Delete* in select mode. Previously a bulk selection could only be deleted, although each row already offered both.
- Reuse the row's archive path, so drivers stop first, sessions running in another process are refused, and execution settings and Work bindings survive.
- Ask before archiving, because Helios has no unarchive action. The dialog counts selected chats that are mid-turn and will be stopped, and then defaults to *Cancel*.
- Put the two actions on their own row. Four buttons with counts are wider than the 280 px minimum sidebar. With a wide font the labels shorten instead of pushing the sidebar out. `Gtk.Button.set_label()` resets its label's ellipsize mode, so it is set again after every count.

## 2026-12-19 — Pause idle animations and status polling when unfocused or blanked

- Pause CSS keyframe animations via blanket `:backdrop` and `.animations-paused` rules while preserving resting opacity, halos and the question-dot inset ring.
- Add an async, non-blocking `DesktopIdleMonitor` tracking `org.gnome.ScreenSaver` (`ActiveChanged` / `GetActive`) and `org.gnome.Mutter.DisplayConfig` (`PowerSaveMode`) without auto-starting missing services.
- Stop dropping focus-loss updates in `_on_window_active_changed`; track `map`/`unmap`/`notify::is-active` and desktop lock/blanking separately from `.reduced-motion`.
- Pause `SessionList` background polling while locked, blanked or unmapped, back off to 30 s when unfocused but visible, and flush immediately on returning to active.
- Reuse a thread-safe read-only `ViewsReader` SQLite connection (`mode=ro`, `PRAGMA query_only = ON`) across status refreshes, ending each read transaction immediately and reopening on inode change or error.

## 2026-12-18 — Deliver forwarded MCP servers to Kimi

- Send each ACP stdio server with `env` as a list. Kimi requires the list and skips an entry without it, or with an object, while reporting no error. The Helios browser and the reviewed estate servers therefore never started in Kimi sessions.
- Use one shape for new, resumed and forked sessions. Check the whole entry in tests, not only its name.
- Start browser session tokens with a letter. About one in 64 began with a hyphen, which the helper read as an option and exited.
- Keep the built-in browser when a selected server has the same name. Kimi keeps only the last entry of a name.
- Verified with the installed Kimi Code 2.3.2: the previous payload started no server, the new one started every forwarded server, and a tool call still asked for permission first.

## 2026-12-18 — Keep healthy estate servers available when one drifts

- Check each server in the reviewed estate selection on its own. One that was removed from the source, or changed since review, is refused without stopping the others. Previously a single stale entry made the proxy exit for every server, in every client that uses it.
- Say when a selected server is no longer defined in the source. The old message blamed an unsupported transport.
- Name each refused server in OpenRouter capability status, in one combined chat notice, and in the Kimi log. The environment allowlist and all per-server checks are unchanged.
- Keep `load_selected` strict. Installers use it to validate a whole selection before writing one.

## 2026-12-17 — Follow turns owned by other Helios processes

- Match dispatch and current participant bindings to live driver observations. Check the boot, process start time, registered provider child or HTTP worker, and observation age before showing activity.
- Follow progress and questions in the sidebar and open conversation. Keep drafts editable while the owning process controls delivery. Protect that process from startup and manual orphan recovery.
- Cover concurrent offline transports for all six providers, stale ownership, unanswered messages and terminal receipts. Exercise automatic transitions with a separate backend and the GTK refresh timer.

## 2026-12-12 — Prepare release 0.130.1

- Align the package version, installation guide and release notes for the chat activity, provider output and resource use fixes.
- The tagged release workflow tests the Debian and Snap packages before publishing them alongside the source and checksums.

## 2026-12-12 — Keep quiet turns visible and reduce repeated work

- Preserve live activity and waiting explanations across chat switches. Show prolonged silence without ending a turn or replaying a prompt. Restore the pending Antigravity response when its background work keeps the turn open.
- Keep Claude's output readers draining after malformed frames. Share buffered reads, checked input writes and common process state across the three drivers that require native delivery acknowledgment.
- Cache bounded sidebar facts by transcript revision, refresh provider evidence and keep archival checks uncached. Prefer the live driver's current state when the transcript tail is stale.
- Let GTK release retired rows, messages and rich content while preserving lazy tool expansion and theme changes. Avoid wrapping very long Shared Context lines and keep full-entry copying intact.

## 2026-12-11 — Prepare release 0.130.0

- Bump the package version to `0.130.0` and document the rich inline chat surfaces, inline media/lightbox, SVG/Mermaid/Cairo visualizations, browser prompt windows, and file browser open links.
- Publish through the tagged Release workflow (`v0.130.0`), which verifies and packages the Debian and Snap candidates from the release commit.

## 2026-12-11 — Rich inline chat surfaces for all models

- Add a provider-neutral rich chat parser (`backend/rich_chat.py`) and native GTK4/libadwaita surfaces (`widgets/rich_media.py`, `widgets/rich_charts.py`, `widgets/rich_cards.py`) so every model can present rich content directly inside chat bubbles without provider-specific APIs.
- Render standalone Markdown images (`![caption](path)`) as framed inline media cards and responsive multi-image galleries with an in-app `Adw.Dialog` lightbox viewer (zoom, gallery navigation, copy, open in browser pane, reveal in Files). Remote and missing images render as compact link cards without unsolicited network fetches.
- Render inline `svg` vector illustrations with `Preview`/`Source` crossfade and an Auto/Light/Dark canvas toggle, native Cairo `mermaid` flowchart and sequence diagrams, and animated theme-aware Cairo data charts (`hbar`, `bar`, `line`, `progress`) that honor reduced motion.
- Add structured `helios-*` fenced cards: browser open prompt windows (`helios-browser`) with Helios Browser, External Browser, Show in Files, and a lazy sandboxed inline preview drawer; file/folder browser cards (`helios-files`) with live disk metadata and native `Gtk.FileLauncher` open/reveal actions; plus `helios-metrics`, `helios-steps`, `helios-tabs`, `helios-actions`, `helios-html`, `helios-callout`, and extensible `helios-card` blocks.
- Upgrade standard Markdown formatting with GitHub-style callouts (`> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`, `> [!CAUTION]`), smooth `Gtk.Revealer` `<details>` disclosures, task checklists, nested lists, strikethrough, `<kbd>` keys, wide-table horizontal scrolling, clickable directory links routed to the system file browser, and a one-click Preview button on `html` code blocks.

## 2026-12-10 — Recover release publication after an ambiguous GitHub response

- Create and resume a draft by exact tag and commit. Confirm draft creation, asset uploads and publication by reading GitHub's state, even when a write returns an error.
- Check SHA-256 digests before and after publication. A rerun accepts an identical published release and fails on unexpected or mismatched assets.

## 2026-12-10 — Prepare release 0.129.6

- Bump the package version and document the Accounts refresh, notice presentation, browser and MCP startup, and provider context-limit fixes.
- Publish through the tagged Release workflow, which verifies and packages the Debian and Snap candidates from the release commit.

## 2026-12-10 — Context limits follow the provider and selected model

- Codex uses the default window and effective percentage from its model cache until App Server reports the session's budget. Claude Code distinguishes verified pinned model variants from aliases that resolve in the CLI.
- Muse and OpenRouter use their per-model catalogs and live session or route limits. Kimi uses its live ACP budget for membership-dependent models, and Antigravity shows usage without a guessed denominator.
- Restored context occupancy no longer creates a 1M window. Clearing or changing a model clears stale limits, and the context popover keeps the exact token count.

## 2026-12-10 — Start browser and MCP resources when used

- Opening Helios and listing an unused chat's tabs no longer create a WebKit context or network session. The browser MCP helper also serves discovery before opening its D-Bus connection.
- OpenRouter connects only to the MCP server named in a targeted tool search and reuses verified clients for the turn. Browser registrations owned by an OpenRouter turn are revoked on exit.
- The browser bridge logs provider, operation, outcome, and elapsed time for authenticated tool calls. URLs, commands, page data, and browser registration tokens are excluded.

## 2026-12-10 — Quieter in-window messages and inline provider errors

- In-window feedback now uses a compact notice above the conversation, with a dismiss button, semantic icons and a short GTK fade. It does not take typing focus or cover the composer or conversation header. A new notice replaces the current one.
- A provider failure in the current conversation stays inline, with selectable plain text and a copy button. The app no longer repeats the same provider message in a transient notice.

## 2026-12-10 — Accounts refreshes when the provider finishes

- Account actions opened from Settings now refresh the affected provider as soon as its CLI command completes. Returning focus while sign-in is still running no longer consumes the refresh.
- The terminal signals completion before waiting for Enter. The refresh button remains available for account changes made outside Helios.

## 2026-12-06 — Model switches are logged, and a steer no longer repeats a capsule

- **Why:** a review of model-switch efficiency found two gaps.
  - `helios.log` had no line for any switch, so nobody could tell afterwards which path a switch took, how long it took, or what the new model's first reply cost. A model's prompt cache is its own: Opus's first reply after a switch from Sonnet wrote about 75K cache tokens on an 88K-token chat.
  - A GPT chat received the same ContinuityCapsule delta twice. On 2026-11-27, a steer at 15:41 and the next send at 15:55 both carried a capsule from `baseline_acked_seq` 16.
- **Cause of the repeat:** a capsule's cursor commits only through `record_execution_dispatch(pending_capsule=…)` followed by the attempt's acceptance. `PreparedPrompt.on_sent` is deliberately `None` for capsule prompts. A `turn/steer` joins a turn that is already running and has no attempt of its own, so `_finish_steer_accepted`'s `prepared.mark_sent()` committed nothing. In this case the running attempt then ended `orphaned.helios_exited`, and the next send delivered the delta again.
- **Change:**
  - New `backend/switch_telemetry.py`. `SwitchTelemetry.begin/settled` writes one INFO line per switch: from, to, path (`live`, `rebound`, `resumed` or `fresh`), result and elapsed ms. A failure carries its detail. `first_reply` writes one line for the next turn on that Work: input, cache-write, cache-read and output tokens. It prefers Codex's whole-turn `turn_usage` over the last request's `usage`. Probes are keyed by Work, because a staged switch has no driver until the next send; without a Work they are keyed by driver. Only model names and counts are logged.
  - The probes are wired into `_try_live_model_change`, all exits of `_execute_in_place_model_switch` and `MainWindow._on_turn_result`.
  - `CodexAppServerDriver._finish_steer_accepted` exposes the steer's `pending_capsule` while it emits `prompt-accepted`. `MainWindow._on_native_prompt_accepted` takes it (`take_accepted_steer_capsule`) and calls the new `WorkCoordinator.acknowledge_steer_capsule`. That method calls the new `WorkStore.advance_continuity_cursor`, which only moves the binding's `acked_event_seq` forward. Ordinary sends still commit with their attempt, and a commit failure only logs, which is the old behaviour.
  - A steer whose prepared prompt has carry-over images is declined, so the message goes through the queue as its own turn. `turn/steer` takes text only, and committing its capsule would mark the images seen without sending them.
  - A result counts as a switch's first reply only when all of these hold:
    - the probe is armed, meaning the Work admitted its next execution attempt after the switch (`_start_execution_attempt_for_driver` calls `arm`). A Work runs one attempt at a time, so a turn that was already running when the switch happened can't be taken for the reply. Gemini emits `error` before that turn's `result`, and the error handler can complete a queued switch in between. The probe is registered when the switch begins, not when it settles, because Claude's `set_model` answers asynchronously and the next send can be admitted first. A failed switch removes it;
    - its provider is the switch target;
    - it is not a background wake-up (`is_background_wakeup`, a finished Claude task). The chat does not need to be visible. A present `turn_usage` is used even when empty, because Gemini sends `{}` when it can't separate this turn from the session total in `usage`. The turn-result hook can't raise.
- **Gotcha:** `acknowledge_continuity_prompt` is the wrong tool for a steer. It also writes the capsule's model to the binding, replaces its manifest, and can open a Work leg. A steer's acceptance can arrive after a queued same-provider model switch has already run, and the cross-model review reproduced that rolling the chat back to the old model (old → new → old). Five review passes also found the image loss and the first-reply attribution cases above.
- **Evidence:**
  - `tests/test_switch_observability.py`, 14 tests:
    - telemetry lines, timing, whole-turn usage, a failure, a reply with no usage, and the keys;
    - a committed steer capsule is not delivered again;
    - without the commit, the same baseline and delta are re-sent, which reproduces the bug;
    - untagged drivers and missing capsules are ignored;
    - a steer accepted after a model switch leaves the binding model and legs alone, which fails against the full acknowledge;
    - an old provider's late result does not count as the first reply;
    - an empty `turn_usage` is not replaced by session totals;
    - the turn already running when the switch happened is not the reply;
    - a send admitted before a live switch settles is the reply.
  - `tests/test_codex_app_driver.py`:
    - an accepted steer hands its capsule to a `prompt-accepted` handler exactly once;
    - a steer carrying images is declined and sends no `turn/steer`.
  - The full backend and native GTK suites pass.

## 2026-12-06 — Resumed Muse sessions survive a host turn at startup

- **Bug:** after Helios restarted, sending to a Muse chat whose background command had been stopped by the restart failed with "Muse refused to start: session … is already in use". On resume, Muse drains its inbox and can start a host turn before it answers `session/resume`. The driver took that `turn/started` as acceptance of the prompt it was still holding. The session was not bound yet, so recording acceptance failed and the driver held an accounting failure. Its `muse serve` stayed alive and kept the session lock, and the window no longer counted the driver as usable. The next send spawned a second server, and Muse refused it.
- **Change:** only a turn whose prompt was dispatched (`_execution_dispatch_recorded`) can accept the user's attempt or settle it. A prompt held for startup stays in `_startup_pending_text` until it is sent. `_advance_startup()` applies a model switch requested before the restart and then sends the prompt, but only when no host turn and no switch is running. The end of each host turn and each switch calls it again. If Stop is pressed or the host turn fails, the prompt is not sent. The driver settles the attempt as restored and raises one error while idle, and the window returns the prompt to the composer. Stop while the prompt waits for the model switch returns it the same way and lets the switch finish. A send while the prompt is held is refused. Host turns that finish before `session/resume` binds the transcript mirror are written once it does.
- **Tests:** driver tests replay each case: host turn before and after the resume reply, Stop that interrupts or loses the race, host failure, the model switch with and without a cancel, Stop and a second host turn during the switch, an unbound host turn, and a second send while the prompt is held. Window tests run a real Muse driver through `_on_driver_error` and check the composer. All fail on the previous driver.

- **Known limitation (pre-existing):** if Muse starts a host turn after Helios has sent `turn/start` and before Muse acknowledges it, the driver still treats that host turn as the user's. The resume trace above starts the host turn before the resume reply, so this fix covers it. A live probe of `muse serve` 1.4.6 showed that `turn/started` echoes the `commandId` of the `turn/start` that caused it, and that client turns use it as their `turnId`. A follow-up can match turns on that id once Muse's `queued` and `steered` dispositions for `turn/start` during a running turn are probed.

## 2026-12-06 — Share provider delivery handling

- Muse, Gemini and Kimi share the queue flush, pre-dispatch cleanup and stdout reader they previously defined separately. Each still decides how its provider confirms delivery.
- All 131 driver and queue tests pass on both trees in a private Weston session. The live Muse probe completed a direct turn, delivered a queued turn once, and resumed the same provider session. Live Gemini and Kimi delivery still needs an isolated authenticated session.

## 2026-12-06 — Transcript previews and browser recovery

- Markdown links to workspace paths, file URLs, and web pages use the same
  browser action as attachments. Markdown image references and bare web
  addresses are clickable. The browser gives agents the original file URL
  for links that can be reopened after a restart.
- Each tab tracks its current navigation through WebKit's commit and finish
  signals. Replaced requests finish separately. Timeouts, HTTP errors and
  renderer exits leave a retry action in the pane. Closing a tab releases
  its view without terminating a renderer shared by another tab.
- Native tests cover rapid navigation, timeout and late completion, and
  closing a related tab. The Debian smoke opens a transcript mockup with a
  relative script through the installed app. The Snap smoke opens a file
  through the same window action.

## 2026-12-06 — One Claude model switch no longer counts as two

- **Bug:** switching a Claude chat from Sonnet to Opus made the session list say "3 models", and the transcript showed a second switch divider. The model picker records the switch with the alias the user picked (`opus[1m]`). When Claude Code then started on that model, it reported the id it had resolved the alias to (`claude-opus-5-5`). `bind_work_leg_session` passed that to `append_work_leg`, which only reuses the tail leg when the model strings are equal, so it opened another leg. Every Claude-to-Claude switch did this. The capsule-commit path (`_apply_continuity_commit_conn`) compared models the same way.
- **Change:**
  - New `backend/model_identity.py` with `reported_model_matches()`. It has no dependencies. It ignores `[1m]` and a `<provider>:` prefix, and lets a Claude alias match any pinned id of its family. Two pinned ids, or two aliases, must still be equal.
  - `append_work_leg(..., reported_model=True)` uses it. `WorkCoordinator.bind_work_leg_session` passes the flag, and the commit path uses the helper too. An explicit switch from the picker still compares exactly, so moving from `opus[1m]` to an older pinned Opus is still recorded as a switch.
  - Existing stores are repaired on every open by `_collapse_reported_model_legs_conn()`, which runs inside the schema transaction. A leg is folded into the one before it only when all of these hold:
    - it has the same provider and native session as that leg;
    - its `started_turn_index` is 0;
    - that leg is a Claude alias, and this leg is the exact pinned id that alias names today;
    - its manifest has no `mode: same_session` marker.
  - "Names today" comes from `model_catalog.current_claude_twins()`. It reads the discovery cache only, using the same alias/pin twin rule the picker uses to show them as one row. It returns None, and nothing is folded, in any of these cases:
    - there is no cache;
    - the cache's policy revision is old;
    - the CLI changed since the cache was written;
    - a cached row is malformed;
    - the cached entries are the built-in fallback list, which a scan that found nothing (a launcher wrapper, say) caches as though discovered.

    The fallback list names older models, so trusting it would pair an alias with the wrong pin. `WorkStore(claude_twins=...)` injects the mapping, and tests pass a fixed one.
  - The surviving leg takes the folded leg's pinned model. A reopened chat resumes on its tail leg's model (`main_window.py` ~2461). Repaired chats therefore resume exactly as before, and an alias, which floats to the next release, never replaces a pin that might have been the user's. New switches no longer write the pinned leg at all, so they resume on the alias the user picked.
  - The repair deletes the folded leg and renumbers the later legs. `handoff_from_leg_seq` references to it, in later legs and in uncommitted `execution_attempts.pending_capsule_json`, now point at the leg it continued, so `leg_seq == len(legs)` still holds for `window_models`. A store with nothing to fold is untouched. There is no schema bump, so a downgrade still opens the store.
- **Gotcha:** nothing in a leg row on its own proves the CLI reported the model:
  - `_count_existing_turns()` returns 0 when a transcript can't be read, so an explicit switch can carry turn index 0.
  - The resumed-session fallback switch (`window_models.py` ~1493) writes no `same_session` marker.
  - A capsule commit replaces the leg's whole manifest, marker included.
  - Two cross-model review passes reproduced each of these against heuristic versions of the repair. Requiring the exact twin means the repair can only fold an alias into the very model it resolves to, never a switch to a different model. A third pass found that putting the alias back in place of a pin would unpin a chat on resume, which is why the pin is kept. A fourth found the cached-fallback case.
- **Evidence:**
  - Opening a copy of a real `work.db` (22 legs) with the real discovery cache folded exactly the 4 phantom legs: every `opus[1m]` → `claude-opus-5-5` pair at turn 0. The chat that prompted this went from `sonnet[1m] → opus[1m] → claude-opus-5-5` ("3 models") to `sonnet[1m] → claude-opus-5-5` ("2 models"). It kept every real switch (turn indices 2, 53, 68, 79 and 266) and every cross-provider leg. A second run folded nothing.
  - `tests/test_reported_model_legs.py` (34 tests) covers:
    - the matcher;
    - the bind path;
    - an explicit switch from an alias to an older pin;
    - a report from a different model family;
    - the repair:
      - renumbering, and handoff references in legs and pending capsules;
      - idempotence;
      - a real same-session switch it must keep;
      - an explicit switch with an unreadable transcript, with a marker, without one, and after a commit replaced its manifest;
      - a pinned leg followed by its alias;
      - a fold keeping the chat pinned after the alias advances;
      - no, empty, wrong or failing twin mapping;
    - `current_claude_twins()`, including a stale, missing, malformed or fallback cache.
  - Each review-finding test fails against the version it caught.

## 2026-12-05 — Mouse-wheel scrolling glides

- **Why:** GTK 4 moves a scrolled view a whole wheel step (`page_size ** 2/3` px) the instant a detent arrives, so mouse-wheel scrolling jumped while a touchpad glided. GTK 4.22 and libadwaita 1.9 offer no setting for it.
- **Change:** `widgets/smooth_scroll.py`. `HeliosApplication` installs one capture-phase `Gtk.EventControllerScroll` on every application window (`window-added`). The Turn changes window, which is not an application window, installs its own. For a vertical wheel event (`Gdk.ScrollUnit.WHEEL`, no modifiers), the controller picks the widget under the pointer, walks up to the innermost scrolled window that can scroll vertically, and eases that window's adjustment to the destination GTK would have jumped to. The glide is 160 ms, ease-out cubic, on the frame clock. Further notches during a glide add to its target.
  - Left to GTK:
    - touchpads, tablets and kinetic flings (`SURFACE` unit);
    - horizontal wheels and Shift, Ctrl, Alt or Super with the wheel;
    - scales, spin buttons, carousels, tab bars, VTE and WebKit;
    - horizontal scrollbars and popovers;
    - a wheel at an edge with no glide running, so GTK's edge effect still shows;
    - everything when `gtk-enable-animations` is off.
  - A glide stops as soon as anything else moves the adjustment: a scrollbar drag, the keyboard, a touchpad or code.
  - Transcript:
    - *Jump to latest* glides for 280 ms. From more than two pages back it first cuts to two pages above the end. It follows the end while a reply streams in, and the view stays pinned throughout.
    - The pin ignores only the jump's own frames (`is_jump_frame`). A scrollbar drag, key or touchpad move during the jump ends it and is judged like any other scroll. A wheel notch during the jump steers from where the view is.
    - The sticky-bottom follow skips while a glide runs, so streamed content no longer snaps back a wheel turn mid-glide.
    - The landing scroll and shutdown cancel any glide.
- **Gotchas** (now `docs/gtk4-gotchas.md` §16):
  - Scroll events carry no position, so the widget under the pointer comes from `Gdk.Surface.get_device_position()` on the seat's pointer. The event's own device raised a fatal `XI_BadDevice` on X11.
  - An open `Adw.Dialog` keeps wheel events from reaching the window's capture phase, so each dialog gets the controller through `notify::visible-dialog`. Found when the Settings dialog still jumped.
  - On Wayland the frame clock reads ahead outside a frame. Glides therefore start one frame in on their first tick; before that, a fast spin stalled for one frame per notch.
- **Evidence:**
  - `tests/test_smooth_scroll.py` (24 tests, real GTK, driven by a fake frame clock): curve, step distance, accumulation, the no-stall retarget, edges, yielding, jump cut and growth, target picking, dialog install, and the transcript pin.
  - Real wheel input, traced per frame in a probe window. On Xvfb with xdotool and on headless GNOME Shell with Mutter RemoteDesktop `NotifyPointerAxisDiscrete`, one notch lands exactly on GTK's step after about 10 frames, and five notches land on five steps. With animations off, the trace is GTK's own instant steps.
  - The real app on Xvfb: the Settings dialog scrolls five notches to exactly 5 × 70.66 px over 19 frames, with no warnings or tracebacks.
  - A cross-model review before merge found two bugs, both now covered by tests that fail without the fix:
    - A notch up during a jump was measured from the bottom, so early in the jump it scrolled down.
    - The pin skipped every value change during a jump, so a mid-jump scrollbar drag stayed pinned, and the next streamed chunk dragged the view back down.
  - Its second pass found two ordering bugs, also covered by tests now:
    - A sticky-bottom follow queued during a jump could run after the user had scrolled away. `_follow_end` now rechecks the pin when it runs; the follow idle never did before.
    - A notch arriving after an outside move but before the next frame took the glide's stale target. `wheel()` now drops a displaced glide first.

## 2026-12-05 — The header brand is a symbolic globe, not the app logo

- **Supersedes the entry below:** the globe wanted in the header is the plain symbolic one shown before the brand moved, not the full-colour app logo.
- **Fix:** `build_brand_lockup()` uses `network-workgroup-symbolic` at 18 px again. Yaru draws it as a globe, recoloured to the text colour. Other icon themes draw their own glyph for that name.

## 2026-12-05 — The header brand shows the app icon again

- **Bug:** the brand lockup moved to the top-left corner with a new `helios-brand-symbolic` glyph (a ring and dot), not the globe that is Helios's app icon.
- **Fix:** `build_brand_lockup()` in `main_window.py` shows the `APP_ID` icon at 24 px, the same mark as the launcher, dock and About dialog. The unused symbolic glyph is removed.
- **Note:** the icon comes from the installed hicolor theme (package, snap or `scripts/install-desktop.sh`).

## 2026-12-04 — Any test whose exception reaches `sys.excepthook` now fails

- **Why:** #102 fixed one test whose GObject `result` handler raised `AttributeError`. PyGObject printed the exception, handed it to `sys.excepthook` and carried on, so the test passed while the rest of the code it covered never ran. Nothing stopped the next test from doing the same.
- **Change:** `tests/conftest.py` gains an autouse fixture, `fail_on_swallowed_exception`. For each test it swaps `sys.excepthook` for a recorder. If anything reached the recorder, it fails the test with the first traceback, then restores the previous hook. `test_log.py` installs and calls Helios's own hook inside its test, so the recorder never sees those calls.
- **Evidence:** a throwaway test whose signal handler raises passes without the fixture and fails with it. The whole suite still passes with the fixture, both with `gi` hidden and with real GTK on a headless display. So no current test hides a handler exception.

## 2026-12-03 — The round-pause test no longer swallows its own failure

- **Bug:** `test_round_pause_returns_queued_drafts_before_the_next_send` runs `MainWindow._on_turn_result` inside the driver's `result` signal handler. The stub `_chat_toolbar` had `set_busy` but not `set_session_tokens`, so in the three `visible` cases `_on_turn_result` raised `AttributeError` partway through. PyGObject prints an exception raised in a signal handler and carries on, so the test passed. The rest of `_on_turn_result` never ran, and a failing assertion inside the handler could not have failed the test either. The exception still reached `sys.excepthook`, where Ubuntu's Apport recorded each run as a crash of `/usr/bin/pytest`.
- **Fix:** the stub gains `set_session_tokens`. The handler keeps any exception, `pytest.fail` included, and the test re-raises it once the turn returns.
- **Lesson:** an assertion or a window call made inside a GObject signal handler cannot fail a test by itself. Either record the payload and assert after the emit (the usual pattern in these tests), or keep and re-raise the handler's exception as this test now does.
- **Tests:** without the new stub, the three `visible` cases now fail with the `AttributeError`. With it, all 13 cases pass and no test in the file reaches `sys.excepthook`.

## 2026-12-03 — GPT chats OpenAI stops as a precaution get a way forward

- **Bug:** OpenAI's misalignment monitor can fail a Codex turn with `codexErrorInfo: misalignmentPolicyViolation` ("This request was blocked by our safety systems. Reason: Potentially unintended activity."). Helios printed the message, twice (App Server's `error` notification and `turn/completed` each produced a line), then sent every retry, and every queued row, into the same thread, which OpenAI blocks again. The only way out was abandoning the chat. App Server attaches the block's public findings (`TurnError.misalignment`: `detailedExplanation`, `steer.message`) to the live notification only, because Codex never writes them to rollout storage, and Helios discarded them.
- **Fix:**
  - `backend/process/codex_misalignment.py` parses the block with upstream's bounds (explanation ≤ 64 KiB, steer ≤ 1 KiB, both measured in bytes; review needs a thread and turn) and builds the continuation metadata.
  - `CodexAppServerDriver` latches it: `misalignment_block` and the `misalignment-blocked` and `misalignment-cleared` signals. It refuses ordinary sends and queue flushes into the thread. `continue_after_misalignment()` sends only OpenAI's steer, with `responsesapiClientMetadata.misalignment_override = {"timestamp":<ms>}`, as Codex's own client does (`tui/src/app/misalignment_policy.rs`). The latch clears when a later turn starts.
  - `WindowPrecautionMixin` renders `widgets/precaution_card.py`:
    - *Review and continue…* appears only when OpenAI offered findings. The findings are shown expanded, and continuing needs an explicit confirmation. The steer is staged as the pending native turn, so `prompt-accepted` records it, and a refusal never lands in the composer.
    - *Continue in a new thread* calls `_execute_in_place_model_switch(fresh_thread=True)`. The provider and model stay the same, a fresh native binding is forced, and the continuity capsule carries the context.
    - *New chat* opens an empty chat in the same folder.
  - The duplicate error line is suppressed. Queued rows go back to the composer. A typed send to the blocked chat is refused before the pre-turn checkpoint. The card returns when you reopen the chat, and it is deferred until the history finishes batching in.
- **Tests:**
  - `tests/test_codex_misalignment.py` (backend lane): parsing, bounds, merge rule, metadata shape.
  - `tests/test_codex_app_driver.py`: latch, refusal, kept queue, the exact continuation `turn/start`, stale and unoffered reviews, other failures left alone.
  - `tests/test_precaution_window.py`: card lifecycle, echo suppression in `_on_driver_error`, continuation staging and refusal, fresh-thread arguments, new chat.
  - `tests/test_precaution_card.py`: real widget, button sets, resolved and busy states, deferral during bulk load.
- **Review:** a cross-model review found three timing gaps, all now fixed, each with a test that fails without its fix:
  - Queued rows go back from the terminal result, not an idle callback that could fire while the turn was still busy.
  - A late `error` notification for a turn whose block was already retired is ignored, and a later successful turn clears any stale latch.
  - A continuation whose dispatch fails asynchronously is discarded by both native recovery helpers instead of coming back as a draft.
- **Re-review:** a second pass found two more gaps, also fixed and tested:
  - Stop during the continuation's `turn/start` staged the steer as FIRST of a recovery anchor. Discarding the steer now retires that anchor and releases only the user's drafts, and `_restore_native_recovery_anchor_text` never re-inserts a staged steer.
  - `show_live_session` and `set_session(None)` abandoned a running history render without clearing `_bulk_loading`, which would have parked a later card forever.
- **Validation:** see the pull request.

## 2026-12-03 — Agent Dock no longer carries one chat's subagents into the next

- **Bug:** after 0.127.0 a new chat (and any chat switched to) kept showing the previous chat's subagent strip. #96 stopped building `PlanPane`, so `MainWindow` has no `_plan`, but `_reset_observed_agent_activity`, `_begin_observed_agent_scope` and `_sync_visible_agent_activity` still required one and returned before touching the dock. `_on_native_agents_updated` kept painting the dock, so nothing ever cleared it: not `_show_fresh_chat_ui` → `_bind_visible_driver(None)`, not a sidebar switch, not a new root turn, not the visible driver exiting.
- **Fix:** one `_project_agent_activity` seam paints the dock and, only if it exists, the plan pane; the three helpers and `_on_native_agents_updated` go through it, gated on the model and dock alone.
- **Tests:** `tests/test_agent_dock_window.py` gains four cases built on a window with no `_plan` (as production is): new chat clears, switching shows only the new chat's agents, a new root turn clears, an unowned snapshot clears. All four failed before the fix (dock still held the old chat's `child`). The older fakes all supplied `_plan`, which is why they missed it.
- **Validation:** `ruff check .` clean; backend lane `2060 passed, 151 skipped`; native lane on a private headless X display (WebKit's own sandbox disabled, as bwrap requires) `3823 passed`.

## 2026-12-02 — Streamlined 3-tab resizable right workspace drawer

- **Focused workspace drawer (`Changes` · `Terminal` · `Background`):**
  - Replaced the 8-tab right-pane dropdown with a 3-segment switcher (`Changes`, `Terminal`, `Background`) styled cleanly for any drawer width, with a live running-task count indicator on the `Background` tab button and the header toggle.
  - Stopped eagerly constructing retired low-use panels (`PlanPane`, `MissionPane`, `CapabilitiesPane`, `SharedContextPane`, `ContextPane`) in `MainWindow.__init__`, eliminating their startup widget trees, background loader threads, `GFileMonitor`s, and per-turn update fan-out.
- **User-resizable width with compact-mode overlay:**
  - Mounted the right workspace column in a user-resizable `Gtk.Paned` (`_workspace_paned`) in wide desktop mode with persisted pixel width (`right_pane_width`, default 360 px, clamped 280–720 px, applied via `notify::max-position` so initial allocation always lands cleanly without timers).
  - Kept narrow-window (`<= 1000 px`) responsiveness by seamlessly reparenting the column into `_outer` (`Adw.OverlaySplitView`) as a scrim overlay drawer and back when widened.
  - Stacked `ChangesPane`'s commit message entry above its action buttons (and kept `Remove worktree` hidden until a worktree is detected) so the commit entry stays full-width and the drawer shrinks smoothly to 280 px.
- **Preserved actions on demand:**
  - Clicking `PlanProgressStrip` now opens a focused `Execution plan` `Adw.Dialog` showing durable task progress and step statuses.
  - Decoupled header `WorkIndicator` session handoff from `SharedContextPane` (`_handoff_target` on `MainWindow`) and added `Project memory…` (lazy `ContextPane` dialog) and `Hand off session…` to the main window menu; `app.focus-missions` opens `MissionPane` lazily in a dialog.
  - Removed the orphaned `Notify when a tandem mission is gated` toggle from Settings → Behavior.
- **Validation:**
  - `ruff check .` clean.
  - Backend lane (`gi` hidden): `2060 passed, 0 failed`.
  - Full native GTK4/WebKit/Xvfb lane: `3819 passed, 0 failed`.
  - Headless Weston visual verification confirmed default 356 px drawer width, smooth resize to 496 px, clean 3-tab switcher, stacked `ChangesPane` commit bar, and the on-demand Execution plan dialog with zero GTK/Adwaita warnings.

## 2026-12-02 — UI alignment, Settings streamlining, notification hygiene, right-pane laziness, and phantom-cursor agent navigation

- **Message bar & left header alignment:**
  - Moved the Helios brand lockup to `sidebar_header.pack_start(...)` with `set_show_title(False)` and a dedicated packaged symbolic icon (`helios-brand-symbolic.svg`) so it anchors flush at the far-left corner above "Sessions".
  - Fixed the 22 px vertical offset in `Composer` caused by Adwaita's 58 px vertical scrollbar minimum height (`.helios-composer-scroller`), matched `_placeholder` origin `(x=6, y=9)` to `Gtk.TextView`, and fixed `set_read_only()` to disable `_shot_btn`.
  - Removed fixed `width_chars` dead voids in `ChatToolbar`, vertically centered every toolbar item, replaced the double-padded separator dot with a hairline vertical divider, aligned the context ring with the Send button, and fixed `_build_workflow_row()` to use `descriptor.label`.
- **Settings `Providers` & `Tools` cleanup:**
  - Consolidated `Providers` from 8 stacked groups into one compact collapsible provider list with a single refresh button and a clean `Model picker` group (tucking the OpenRouter shortlist behind an expander). Fixed `_on_muse_key_apply` blocking the GTK main thread, `_apply_codex` dropping Kimi models, `_or_icon` CSS state, and added OpenRouter key removal.
  - Refocused `Tools` around actionable controls first (`Browser and OS automation`: phantom cursor toggle, opt-in desktop OS navigation toggle, trusted browser host revocation, and external browser CDP scanner), followed by lazy-loaded unified collapsible per-provider MCP rows and a collapsed Claude built-in tools section.
- **Desktop notification lifecycle & stuck icon badge fix:**
  - Added GTK-free `backend/notifications.py` (`NotificationLedger`) persisted in `ui_state` and wired automatic withdrawal of `helios-finish-*`, `helios-question-*`, and `helios-mission-gate-*` notifications on session open, window focus, message send, archive/delete, gate resolution, clean close, and startup (plus a one-time legacy sweep so stale tray notifications from prior runs clear immediately).
- **Right-hand pane efficiency & mixin extraction:**
  - Extracted `window_workspace.py` (`WindowWorkspaceMixin`) to gate `ChangesPane`, `ContextPane`, `PlanPane`, and `CapabilitiesPane` updates on visibility/active tab (eliminating hidden git subprocesses, disk scans, file monitors, and per-delta rebuilds), defaulted the right pane to `Changes` with tab persistence, added `TerminalPane.shutdown()`, surfaced running background tasks on the workspace toggle, and updated `CapabilitiesPane` to use `model_catalog.PROVIDER_LABELS`.
- **Agent browser & OS navigation capabilities:**
  - Added shared `backend/browser_scripts.py` powering a closed Shadow DOM Helios phantom cursor (animated pointer, target highlight box, click ripple, optional Set-of-Mark ref badges, reduced-motion support) plus Shadow DOM and same-origin iframe-piercing `browser_snapshot` with stable `data-helios-ref` (`e1`, `e2`, ...) refs.
  - Upgraded `BrowserPane` with a floating GTK4 Agent HUD (with Pause/Resume human-takeover toggle), fast smart settlement replacing 500 ms sleeps, non-blocking `script-dialog` capture, `web-process-terminated` settlement, off-thread PNG downscaling, timer cleanup, token eviction on session close, and new tools (`browser_snapshot`, `browser_hover`, `browser_select`, `browser_scroll`, `browser_press_key`, `browser_wait_for`, `browser_eval`, `browser_network`, `browser_select_tab`, `browser_close_tab`, plus `full_page`/`annotate` screenshots).
  - Added `backend/external_browser.py` (stdlib-only localhost CDP HTTP + RFC 6455 WebSocket bridge for Brave/Chrome/Chromium with shared phantom cursor & `@e` snapshots) and opt-in `backend/os_navigator.py` (AT-SPI2 inspection/semantic actions + sanctioned user input tools behind Settings opt-in and per-session consent), routed through `window_browser.py`.
  - Allowed read-only `helios_browser` tools cleanly in Claude's `can_use_tool` gate (avoiding double-prompting while Helios enforces origin/OS consent) and lifted OpenRouter's `EstateSearchTools` cap to 16 for `helios_browser`.
- **Validation:**
  - `ruff check .` clean.
  - Backend lane (`gi` hidden): `2060 passed, 151 skipped`.
  - Full native GTK4/WebKit/Xvfb lane: `3815 passed, 0 failed`.
  - Headless Weston visual verification screenshots confirmed zero GTK/Adwaita warnings across main window, phantom-cursor browser pane, right pane, and redesigned Settings tabs.

## 2026-12-01 — Classic core26 Snap packaging, host-env isolation and cross-distro CI

- **Goal:** Ship a classic `core26` Snap package for Helios alongside the Debian release so users on other Linux distributions get the full Ubuntu 26.04 GTK4/libadwaita/GtkSourceView 5/WebKitGTK 6.0/VTE 3.91 stack without polluting host CLIs or interactive terminals.
- **Packaging & runtime relocation:**
  - Added `snap/snapcraft.yaml` (`base: core26`, `confinement: classic`, `adopt-info: helios`, `build-attributes: [enable-patchelf]`) bundling Python, PyGObject, GTK4, libadwaita, GtkSourceView 5, WebKitGTK 6.0, VTE 3.91, libportal, Mesa, Glycin loaders, Fontconfig, icons and CA certificates.
  - Added `snap/local/relocate_classic_runtime.py` to create an exact-byte-length relative symlink (`lib/wk600000000000` → `../usr/lib/<arch>/webkitgtk-6.0`) and patch both compiled-in WebKitGTK 6.0 paths in `libwebkitgtk-6.0.so.4`, rewrite Glycin loader `Exec=` paths, generate a relocated `gdk-pixbuf` `loaders.cache`, and materialize `etc/fonts/helios-snap-fonts.conf`.
  - Added `snap/local/helios-launcher` (snapshots 25 runtime variables into `HELIOS_SNAP_ORIG_*`, leaves host `PATH` intact, launches bundled `python3 -s -m helios`) and `snap/local/helios-snap-python` (allows `helios-browser-mcp` to run with bundled PyGObject under `env -i`).
- **Host-environment isolation:**
  - Added `src/helios/backend/process/snap_env.py` (gated on `HELIOS_SNAP_ACTIVE=1` and non-empty `SNAP`) and wired host-env restoration into `env_scrub` (`scrubbed_child_env`, `scrub_helios_env`, `import_workload_identity`), `terminal_pane` (`Vte.SPAWN_NO_PARENT_ENVV`), `checkpoints`, `git_changes`, `git_review`, and `estate_config`.
  - Wired read-only `$SNAP` and `/snap/core26/current` sandbox path registration into `browser_pane._BrowserEngine`, and `$SNAP/usr/lib/helios` helper resolution into `browser_tools`, `estate_setup`, `scripts/helios-browser-mcp`, and `scripts/helios-estate-mcp`.
- **CI & release:**
  - Added `.github/workflows/snap.yml` (pure-shell LXD + Snapcraft 9 build, static `unsquashfs` audit, and cross-distro `ubuntu-24.04` install + `tests/smoke_snap.py` launch verification) and wired `helios-snap-candidate` into `.github/workflows/release.yml` without altering `helios-debian-candidate`.

## 2026-11-27 — Stop agents opening windows on the desktop (0.126.0)

- **Symptom:** windows from an agent's builds, tests and previews appeared on the desktop, often for a moment before the test closed them.
- **Root cause:** every agent and helper child inherited Helios's `WAYLAND_DISPLAY`, `DISPLAY` and `XAUTHORITY`. Removing `WAYLAND_DISPLAY` alone is not enough: libwayland falls back to `$XDG_RUNTIME_DIR/wayland-0`.
- **Fix:** `env_scrub` now drops `DISPLAY`, `XAUTHORITY` and `WAYLAND_SOCKET` and sets `WAYLAND_DISPLAY=helios-no-desktop`, a socket that does not exist. A GUI program an agent starts directly fails to open a display; headless displays such as `xvfb-run` keep working. Only the sign-in terminal keeps the desktop (`desktop=True`).
- **Not covered:** launches through the session bus or `systemd-run --user`.
- **Validation:** CI `tests`, `native`, `backend (3.11)` and `backend (3.13)` green on PR #92.

## 2026-11-27 — Reap surviving agent child process groups on shutdown and crash recovery (0.125.2)

- **Symptom:** After an abrupt crash or window close while sessions were busy, live and stopped (`T`-state) child agent process groups survived under the desktop session manager. Reopening Helios released the orphaned `running` Work attempts assuming no child survived, so resuming a chat spawned a second live agent editing the same transcript and workspace concurrently while stopped orphans held idle MCP servers indefinitely.
- **Root cause:**
  - `CliDriver.stop(interrupt=False)` and `CodexCliDriver.stop(interrupt=False)` scheduled `SIGKILL` escalation on `GLib.timeout_add`, and `GeminiCliDriver`, `MuseServeDriver`, and `KimiAcpDriver` scheduled `wait(5) -> SIGKILL` in `daemon=True` threads. On window close, the GLib loop and Python interpreter exited immediately before any `SIGKILL` backstop ran; stopped (`T`/`t`) process groups ignored `SIGTERM` without `SIGCONT`; `CodexAppServer.stop()` stopped escalating once its leader exited even if descendants remained; and independently exited/forgotten drivers left surviving descendants outside shutdown tracking.
  - On an abrupt crash, `_on_close_request` never ran at all, and startup `_reclaim_orphaned_execution_lanes()` had no record of spawned child process groups to reap before releasing lanes.
- **Fix:**
  - Added `backend/process/child_registry.py` (`$HELIOS_STATE_DIR/live-children.json`, `0600`, `O_NOFOLLOW`, deadline-bounded thread and nonblocking `flock` locks) recording kernel-verified `(boot_id, owner_pid, owner_start_ticks, child_pid, child_pgid, child_start_ticks, own_group, group_token, descendants)` across all six subprocess drivers (`CliDriver`, `CodexCliDriver`, `CodexAppServer`, `GeminiCliDriver`, `MuseServeDriver`, `KimiAcpDriver`) with a per-launch `HELIOS_CHILD_GROUP` marker (scrubbed from Helios's own env via `env_scrub.HELIOS_INTERNAL_ENV`). Leaderless PGIDs require positive proof (recorded descendant identity or matching `HELIOS_CHILD_GROUP`) and recycled or pre-reboot entries are never signalled.
  - Enforced strict durable registration: if `register_child()` fails for a real spawned child (lock timeout, full disk, symlink/corrupt registry), every spawn caller immediately terminates the child via `abort_unregistered_child()` and rejects launch; `CodexCliDriver` waits for `setsid` PGID formation before registering.
  - Wired bounded parallel `reap_process_trees()` (`SIGTERM` + `SIGCONT` -> shared deadline -> `SIGKILL`) into `DriverManager.stop_all(..., wait_timeout=1.5)` (including `_tearing_down` drivers and `owned_child_targets()` for forgotten drivers), `CodexAppServer.stop()` (continuing to reap verified descendants after leader exit), and `MainWindow._on_close_request()` (plus shared Codex hub shutdown and a final owned-target sweep).
  - Wired `reap_orphaned_children()` (`OrphanReapOutcome`) into `WindowRecoveryMixin._reclaim_orphaned_execution_lanes()` ahead of Work lane release. When orphan cleanup fails, times out, or leaves remaining/unresolved entries, `_orphan_cleanup_block_reason` blocks both conversation reconciliation (`_reconcile_orphaned_attempts_confirmed`, `_apply_orphaned_attempt_probes`, `_on_reconcile_stuck_turn`) and global Work/driver admission (`_work_execution_block_reason`, `_ensure_driver`) until a retry succeeds.
  - Stopped freshly spawned `muse` and `kimi` processes if `initialize` submission fails in `start()`.
- **Validation:**
  - `ruff check .` clean.
  - Backend lane (`gi` hidden, isolated `HOME`/`HELIOS_STATE_DIR`): 2037 passed, 147 skipped.
  - Native GTK4/Xvfb lane (isolated `HOME`/`HELIOS_STATE_DIR`): 3785 passed, 0 failed.

## 2026-11-27 — 0.125.1 released; final validation (supersedes the line below)

- The entry below shipped with an unfilled `NATIVE_RESULT` placeholder and a
  backend count from before its last commit. The final numbers for the merged
  head are:
  - backend lane (`gi` hidden): 1996 passed, 142 skipped;
  - native lane under Xvfb with isolated state: 3733 passed, none failed;
  - `ruff check .` clean;
  - CI `tests`, `native`, `backend (3.11)` and `backend (3.13)` green.

  A third cross-model review pass over the final diff found nothing further.
- Released as `v0.125.1` from the squash merge of #89.

## 2026-11-27 — Gemini silent-turn recovery no longer closes live turns (0.125.1)

- **Symptom:** two Gemini chats in one morning showed the blinking amber
  "stuck" dot (last message unanswered, nothing running). In both, Helios had
  closed a turn that was still working: the log showed `Reconciling silent
  Gemini turn … from Antigravity summary DB (status=CASCADE_RUN_STATUS_IDLE
  step_count=10 user_step=-1)`. The Work ledger recorded both attempts as
  `completed / provider_result.reconciled_idle`. One chat recovered only
  when its prompt was resent. Neither got its answer.
- **Root cause:** `_apply_idle_probe` trusted the summary index row. That row is
  a batched index. At the moment of the first kill it said 10 idle steps while
  the trajectory (`conversations/<id>.db`) held 86, the newest a planner
  response in `GENERATING`. The second kill left a planner response
  `CANCELED` at the step where Helios stopped it. An audit of 504 finished
  local conversations found the row's `step_count` behind the trajectory in
  282 of them, so the row is not trustworthy even at rest. A later
  20-minute turn on the same day rested its parent trajectory on a `DONE`
  planner response while a subagent generated. Its parent row read `IDLE`,
  and only `not_fully_idle=1` kept it alive. Before this fix the watchdog had
  fired twice in this install's history (logs back to June), and both were
  false.
- **Fix:** `google_env.assess_turn_completion` is the shared evidence rule for
  the live watchdog and the post-exit orphan probe. A turn is finished only
  when every one of these holds:
  - the trajectory's newest step is a `DONE` planner response after this
    turn's accepted `user_input` index;
  - no subagent trajectory touched since the turn began (found through
    summary parent links, depth 3) is in progress or was written within the
    quiet window;
  - the trajectory has been quiet for 60 s;
  - the summary row (now a veto only) reads idle, postdates the turn and is
    quiet.

  The driver also requires that it saw that final response finish on stdout,
  that it holds the text, and that agy holds no `conversations/*.db` open (`/proc/<pid>/fd`).
  During the subagent phase the agy process held the subagent's DB open, and
  once idle it held none. Trajectory writes newer than the last stdout record
  restart the quiet clock. The silence threshold went from 45 s to 90 s.
  Enum values (CortexStepType 14/15, CortexStepStatus 3/6/8…) were read
  from the descriptors compiled into agy 1.5.18. Stdout `step_index`
  matches trajectory `idx` (an accepted `user_input/44` is trajectory step 44).
- **Reads stay side-effect-light:** stat before connecting, and ignore a
  zero-length `-wal`, because a read-only SQLite reader can create one.
- **Review:** two cross-model review rounds found seven gaps. All were
  fixed, with tests, before merge.
  - Round one:
    - An unreadable subagent trajectory was treated as settled.
    - The subagent list was silently cut at 64. It now covers the whole tree
      and refuses past 4096.
    - Earlier narration could stand in for a final response that had no text
      of its own. Text is now tracked per step.
    - The 20-minute stall notice was judged before the probe applied
      progress. It is now judged after.
  - Round two:
    - A subagent whose trajectory could not even be statted still counted as
      settled. It is now unproven unless its own summary row predates the
      turn.
    - The stall notice never reached the status line: its text sat in a
      field the strip ignores, so it read "Using waiting". A `stalled` state
      now shows it with an amber icon.
    - Stdout progress after a stall left the notice switched off for the
      rest of the turn. It is now retracted and re-armed.

  Separately, a probe that raises can no longer leave the watchdog stuck
  in flight.
- **Validation:** new `tests/test_google_turn_evidence.py` (backend) and
  `tests/test_gemini_silent_turn.py` (native). The driver regressions and the
  orphan regression fail on 0.125.0. The driver ones fail while logging the
  production warning line. Two existing tests were updated to the trajectory
  rule. Backend lane: 1995 passed, 142 skipped. Native lane under Xvfb:
  NATIVE_RESULT. `ruff check .` is clean.

## 2026-11-25 — Helios Router removed (0.125.0)

- Spencer: remove the router entirely; it was never used and only confused.
  On the reporting host it was off, its own OpenRouter key showed $0 used
  of a $1 limit, and 0 of 3 profiles were dispatchable. Codex delegation was
  already hard-disabled (`_delegation_enabled = False`).
- Deleted: `router_service.py`, `router_mcp.py`, `backend/router_client.py`,
  `router_tools.py`, `router_policy.py`, `router_promotion.py`,
  `backend/openrouter/{gateway,profiles,models}.py` (router-only), the
  installer, unit template and MCP launcher, and their tests.
- Kept for the OpenRouter chat provider: `CancellationToken` moved to
  `backend/openrouter/cancellation.py`, `CHAT_COMPLETIONS_URL` to `chat.py`;
  `routes.py`, `transport.py` and the rest untouched. `browser_mcp.py` got
  its own copies of the JSON-RPC stdio helpers it borrowed from
  `router_mcp.py`. `provider_identity` keeps its `openrouter-gateway`
  descriptor and `RouteProfileRef` schema: they are persisted Work identity,
  not router code.
- Codex driver: the router turn authorization (lock, generation, suppressed
  flag, per-request worker pool) and the dispatch flags are gone;
  `item/tool/call` is refused with "Helios offers no dynamic tools".
  Claude driver: no Router MCP in `--mcp-config` (only the browser pane's).
  Main window: no five-minute dispatch probe.
- The host's installed service was archived to the encrypted backup vault
  and removed (unit, `/opt`, `/etc`, `/var/lib`, user and group). The
  packaged `/usr/lib/helios/helios-router-mcp` goes with the 0.125.0
  package.
- Tests: router suites deleted; `test_dynamic_tool_calls_are_refused`;
  Claude MCP tests now assert the browser pane is the only Helios server.
  Native 3691 passed, backend 1965 passed / 141 skipped.

## 2026-11-25 — Picker older-models switch, pinned twin, context flicker, floating Save (0.124.0)

- Reported after 0.123.0: (1) Settings' Save button needed a scroll to the
  bottom; (2) "Helios Router … evaluation hold" was unexplained; (3) a chat on
  `claude-opus-5-5` opened the picker with *More Claude models* unfolded
  (dozens of rows) though Opus 5.5 is the alias row up top; (4) hovering the
  context ring during a Claude turn flickered between one orange band and
  the coloured split.
- (3) Cause: `model_picker.sections` lists a pinned alias twin in More when
  it is the selection, and `_fill_model_rows` unfolds More when it holds the
  selection. `model_catalog.claude_twin_alias` maps the pin to its alias, and
  `_picker_selected_id` returns the alias. New `picker_show_more` (off by
  default) hides More outside edit mode; the selection is always drawn.
- (4) Cause: `_ContextPopover.set_usage` called `_bar.set_plain` (key
  `tools`, terracotta) on every usage update, which arrives once per API
  request, while `get_context_usage` repaints the split once per turn; and
  `set_breakdown(None)` cleared a measured legend before checking
  `_legend_measured`. Now: the last split rescaled (`_rescaled`, reserve
  kept), the None guard after the measured check, a neutral `unsplit` key,
  and the legend rebuilt in `set_window` only when the window changes.
- (1) `SettingsDialog._install_floating_save` reparents the dialog content
  (an `AdwToastOverlay` on libadwaita 1.9) into a `Gtk.Overlay` and pins the
  button bottom-left, visible only on the Settings page; a 40 px spacer
  group keeps the last row clear. Falls back to the old placement if the
  dialog has no child.
- (2) The router is the optional OpenRouter delegation broker. On the
  reporting host it was off, with a healthy credential and 0 of 3 profiles
  dispatchable (1 manual_evaluation, 2 quarantined), so "evaluation hold"
  only meant nothing is delegated. The wording now says so.
- Cross-model review (2 minor, both fixed): the overlay spans the narrow
  bottom-sheet layout's page-switcher bar, so the button now lifts above any
  revealed `Adw.ViewSwitcherBar`; and "not dispatching" has several causes
  (credential, no eligible profile, routing off, broker hold), so
  `_router_tool_state` names the real one instead of always blaming
  evaluation.
- Tests: `tests/test_model_picker_tiers.py` (fixture turns More on; new
  default-off, older-selection, edit-mode and pinned-twin cases),
  `tests/test_context_ring_legend.py` (flicker cases),
  `tests/test_settings_dialog.py` (floating Save, router wording).

## 2026-11-25 — Context ring by category; popover text cut (0.123.0)

- Asked for: the ring and popover to show what fills the window as colours,
  and the hover text that restated the visuals cut. Found: Claude's measured
  categories are keyed by their names ("system prompt", "mcp tools", …) and
  `_segment_rgb` knew only the estimate's five keys, so the whole measured
  bar and every swatch fell back to one grey; the ring was a single accent
  arc. A headless render with real `get_context_usage` figures (claude
  2.1.332: nine in-window categories) showed half the popover's height was
  the "measured by the provider" note, the details paragraph and a model line.
- Palette: the eight-slot categorical palette, assigned to Claude's fixed
  report order by searching all orders with messages pinned to blue for ones
  whose adjacent pairs pass the dataviz validator in both themes (16 pass;
  chosen: worst CVD ΔE 11.8 light / 10.1 dark, red on skills). Red next to
  green failed deutan in dark (ΔE 4.7), which is why the order is not
  arbitrary. Unknown categories fold to a neutral "other", the autocompact
  reserve is hatched. Light-mode steps under 3:1 are relieved by the
  labelled legend.
- Ring: `_ContextMeter.set_segments` from the legend's own segments
  (`_ContextPopover.ring_segments`), so a late estimate never repaints a
  measured ring and a reset clears it; butt-capped arcs with hairline gaps;
  alarm tiers colour the number. Its tooltip became the accessible label
  (`summary_text`), since hovering opens the popover anyway.
- Popover: usage on the bar's scale label; provenance and deferred schema
  tokens on the title tooltip; the parts list on the legend tooltip; ≈ on
  estimated values; legend shares are of the window and are rebuilt on a
  window change (cross-model review finding: they went stale after a model
  switch). Height with the same data: 835 → 559 px.
- Tests: `tests/test_context_ring_legend.py`; the tooltip test in
  `tests/test_ui_nuances.py` now reads the accessible summary.

## 2026-11-25 — main (0.121.3) merged into the model picker branch (0.122.0)

- Conflict in `SettingsDialog._set_model_choices`: this branch had dropped
  the Shown-models list refill (curation moved to the dropdown) while 0.121.3
  replaced the "reset a saved native default to row 0" branch with
  `_with_saved_default_row`. Resolution keeps both: the placeholder row, no
  refill. The `default_model` row added to the ui-state table in 0.121.3 is
  kept beside this branch's `Claude Code default` wording. Versions stay
  0.122.0; the 0.122.0 changelog date moves to its release day.

## 2026-11-24 — Model picker follow-up: real Gemini/Muse/Kimi catalogs

- The first before/after preview drew one placeholder row each for Gemini,
  Muse and Kimi, which read as "these providers cannot show or hide other
  models". The rules already covered them; the real catalogs (8 / 5 / 6
  models) list in full and curate like any other. Lesson: render previews
  from the app's own discovery, never hand-written rows.
- Real data exposed one flaw: edit-mode rows cut "Orchestrator (Neon)",
  "(Carbon)" and "(Argon)" to the same text. Rows are wider
  (`_PICK_ROW_WIDTH` 252, `_EDIT_ROW_WIDTH` 316) and every row's tooltip now
  leads with the full name.
- New parametrized test curates real id shapes (`gemini-*`, `muse-*`,
  `kimi-code/*`) and checks Kimi's slash ids never touch OpenRouter's list.
- Not changed, recorded for a decision: `agy models` also lists
  `claude-opus-5-5`, `claude-sonnet-5-5` and `gpt-oss-120b`.
  `google_env._MODEL_ID` drops every non-`gemini-` id and
  `gemini_driver` refuses to start one, so Helios shows 8 of Antigravity's
  11 models. Lifting that means `google:`-prefixed ids (the bare Claude ids
  collide with the Anthropic catalog) through the driver and model memory.
- Backend lane 2129 passed; native Xvfb suite 3827 passed.

## 2026-11-24 — Model picker: two tiers, curation from the dropdown (0.122.0)

- Problem: the Claude section drew a header + divider per family (four
  headers for four rows) and an "Other" group whose only row was the empty-id
  settings sentinel, labelled "Default (from Claude settings)" — easily read
  as Helios's own Settings default. Curation lived in a Settings checklist
  ("Shown models") whose tick meant "not hidden", not "shown up front".
- New GTK-free `backend/model_picker.py` owns the rules: per provider, *your
  list* (Claude `Latest` aliases; first 8 for Codex/Gemini/Muse/Kimi; exactly
  the OpenRouter shortlist) then *More* (everything else; Claude alias twins
  dropped unless selected; `""` last). Curation = `hidden_models` (defaults
  moved to More) + new `model_order` (presence promotes, position orders;
  first curation of a provider materializes its whole list there).
- OpenRouter's list is now exactly the shortlist — an empty shortlist lists
  none up front (was: the whole catalog), because hiding the last shortlisted
  model otherwise dumped several hundred rows into the list. Picker edits and
  Settings ticks are kept in step (`sync_openrouter_shortlist`).
- Toolbar: one header per provider, ~26px rows, lazy-built "More <provider>
  models (N)" expanders (open when holding the selection), hover hide/add,
  pencil → edit mode (drag handle, ↑/↓, per-provider Reset; names are labels
  so a stray click cannot switch model). Rebuilds go through idle so a
  clicked control is never destroyed inside its own signal.
- Settings → Providers → "Model picker" replaces the checklist with an
  explanation + reset-all. `prune_model_order` keeps `""`.
- Cross-engine review (GPT) caught two: `_save` dropped placed ids the
  current catalog lacked (curating under the fallback list lost them for
  good) — now kept until reset/prune; and `.helios-model-more > title` never
  matched because GTK4 nests `expander-widget > box > title` (the old
  "Older models" rule had the same dead selector).
- Tests: `test_model_picker_layout.py` (backend rules), rewritten
  `test_model_picker_tiers.py` (widget). Backend lane 2126 passed; native
  Xvfb suite 3823 passed.
## 2026-11-25 — A switched-away model can't take the chat back; Settings default sticks; Codex resume notice (0.121.3)

- Reported: a Fable chat switched to GPT "said it switched", then answered as
  Fable and was back on Fable with no trace. Evidence from the Work store and
  both native transcripts: the GPT attempt ran and completed (about four
  minutes, real tool calls). Two seconds after it finished, the Claude process
  Helios had left running woke on a `<task-notification>` (a background wait
  Fable had started three seconds *after* the switch, inside a turn it had
  begun on its own). Its `system/init` reached `_on_session_started`, which
  called `bind_work_leg_session` for a continuity Work: the tail leg became
  Anthropic/Fable, so the next selection restored Fable. That self-started
  turn then rewrote files GPT had just produced.
- Fix: `WindowModelsMixin._provider_leads_work` (Work `lead_provider` is
  selected at every send in `_ensure_target_work` and on a switch) gates
  leg binding. A `ClaudeCliDriver` that starts a turn while not busy (Helios
  sent nothing) and not leading a continuity Work is torn down inside the
  `session-started` handler (`_stop_unsolicited_turn`), which then returns,
  and the user gets a toast saying why. Synchronous on purpose, like an
  identity rejection: the cross-engine review showed a `GLib.idle_add` stop
  runs below the stdout reader's priority, so a buffered tool request could
  be processed (and auto-approved in Bypass) first. At switch time,
  `_retire_switched_away_driver` tears down the outgoing driver only when it
  `has_background_work`; an idle one with nothing pending stays for a cheap
  switch back. Switch-time alone would have missed the reported case (no
  task was pending at the moment of the switch), hence the init-time guard.
- Settings default: `SettingsDialog._set_model_choices` replaced a saved
  GPT/Gemini/Muse/Kimi default with row 0 (Fable) whenever any list lacking it
  arrived; Google/Muse/Kimi/OpenRouter land before Codex, so the next Save
  wrote `fable[1m]`. It now keeps a placeholder row that only means "keep the
  saved default" (`_with_saved_default_row`; never a selectable GPT row), and
  programmatic list refreshes no longer run the change handler
  (`_applying_model_choices`). A pick in Defaults → Model emits
  `default-model-changed`, saved at once by `_on_default_model_changed`; it
  used to wait for the Save button at the bottom of the page.
  `Adw.ComboRow` cannot show "no selection" (INVALID_LIST_POSITION reads back
  as 0), which is why it is a placeholder row.
- Codex: 0.172 sends `deprecationNotice` "Full-history hydration is
  deprecated for paginated threads" on every `thread/resume` without
  `excludeTurns`; reproduced against an isolated app-server with a copied
  rollout, and gone with `excludeTurns: true`. Helios reads only
  `thread.id` from resume. `thread/fork` is unchanged (its turn count is
  used).
- Not changed: an alias and its resolved id (`opus[1m]` then
  `claude-opus-5-5`) still record as two legs for one model.
- Tests: cases in `tests/test_seamless_model_switch_gtk.py` (the reported
  wake-up through the real `_on_session_started` and a real WorkStore,
  dispatched and leading controls, switch-time retirement with and without
  background work; the wake-up and retirement cases fail on the old code),
  three in `tests/test_settings_dialog.py`, one in
  `tests/test_default_model_for_new_chats.py`, and the resume params in
  `tests/test_codex_app_contract.py`.

## 2026-11-24 — A conversation keeps its own model; composer text area (0.121.2)

- Reported: a live Opus chat "went to Fable". Evidence from the Work store:
  attempt 1 `opus[1m]`, attempt 2 `fable[1m]`, with a `/model fable[1m]` in
  the native transcript and no picker use in that chat.
- Cause: `_on_session_selected` called `_adopt_session_provider(provider)`,
  which applies `_provider_models[provider]` (last model used with that
  provider anywhere; another chat had moved it to Fable) or returns early
  when the provider already matches. `_driver_model_is_stale` then compared
  the header against `driver._helios_requested_model` and `_ensure_driver`
  issued the live `set_model`. `resolve_native_work(..., model=self._model)`
  also stamped the header's model into participant metadata on every
  selection. Only multi-leg Works restored `tail_leg.model`.
- Fix: `WindowModelsMixin._restore_conversation_model` (live driver's
  requested model → active binding's `model` → leave the adopted one) runs
  right after adoption and before the Work lookup, and again after the two
  late-catalog adoptions (`_apply_model_catalog`, send-time). Non-Claude cold
  models must still be in the catalog; a `_pending_model_switch` for the same
  Work keeps the header.
- Composer: GtkTextView's own node carries `view` and paints
  `@view_bg_color`; libadwaita already clears `textview > text`, so
  `.helios-composer-text text { background: transparent }` did nothing and
  the box showed inside the card. Same latent rule on `.helios-shared-data`.
  Both now clear the node; `test_css_invariants.py` guards the pattern.
  Placeholder label ellipsizes.
- Cross-engine review (GPT) found two gaps, both closed: a cold non-Claude
  conversation opened on the provider already on screen before its catalog
  lands left no pending adoption, so it was never restored
  (`_deferred_conversation_model` + `_retry_deferred_conversation_model`,
  retried in `_apply_model_catalog` and awaited at send time); and a queued
  cross-provider switch whose header a reselection had reverted sent its
  queued texts under the source provider
  (`_complete_pending_model_switch_if_ready` now re-applies
  `pending.to_model` first). Not changed: the header still shows the source
  model between that reselection and the switch landing.
- Tests: `tests/test_conversation_keeps_its_model.py` (unit + the reported
  sequence through `_on_session_selected`, fails without the fix).

## 2026-11-23 — Release 0.117.0: agent-launched filter plus the live host fixes

- Integrates the four local-only commits that were already running on the
  maintainer's host (Messages draft, Gemini slot admission, model picker
  versions/default model, Claude catalog visibility) on top of #74 (the
  Agent-launched session filter), so a release built from `main` no longer
  regresses the installed package. Supersedes the "local only / GitHub auth
  missing" note in the model-picker entry below: these commits are now on
  GitHub via this PR.
- Version 0.116.1 → 0.117.0 in `pyproject.toml`, `src/helios/__init__.py`,
  `llms.txt` and `docs/agent-setup.md`; CHANGELOG entry added.

## 2026-11-23 — Keep the Claude catalog and new-chat defaults consistent

- Stop filtering the current Claude aliases from the main window. Group
  current Claude models by family and keep their picker labels free of context
  suffixes. Keep earlier versions under Older models and preserve selected
  pinned versions and saved aliases.
- Add a Claude catalog summary to Settings → Providers. Preserve the chosen
  default when Settings refreshes its model list asynchronously.
- Apply the saved default to generic new chats and the matching provider
  shortcut. A different provider shortcut uses that provider. Distinguish
  Claude Code's own default from an unset Helios preference and leave saved
  conversations on their existing models.

## 2026-11-23 — Model picker: real Claude versions, working default model

- Settings → Defaults → Model was a no-op: it wrote the same `model` key the
  toolbar picker overwrites on every pick, and New chat never consulted it,
  so a new chat reopened on whatever was used last. New
  `ui_state.DEFAULT_MODEL_KEY` (`default_model`) owns new chats: every
  New-chat entry point (header button, Ctrl+N, worktree, Ctrl+Shift+N folder)
  applies it via `MainWindow._apply_default_model_for_new_chat`; the
  provider-specific "New GPT chat" style entries still win. Unconfigured keeps
  the old last-used behaviour. Saving Settings switches only a fresh, unbound
  chat — a running conversation keeps its model.
- Claude rows now name the version they resolve to ("Fable 5.2",
  "Opus 5.5", "Sonnet 5.5", "Haiku 5.5") instead of "Fable (latest · 1M
  context)"; the id is still `fable[1m]` etc. The plain-alias twin is no
  longer emitted where a `[1m]` twin exists (same 1M model on 5.x — see
  `_LATEST_1M_ALIASES`). Catalog policy rev 2 → 3 forces a rescan; the cache
  row gains the description column. Versions come from the newest pinned id
  per family in the binary scan, the same source the pinned rows already use.
- "Older models" no longer holds the newest models: the pinned twin of each
  up-front row is dropped from the disclosure (still found by search).
- The ✓ marker was baked in at popover build time, so it stuck on the model
  selected when the rows were built while the chip showed another. Rows now
  rebuild on every popover open; a persisted plain alias (`opus`) ticks and
  labels its `[1m]` row.
- Verified with a headless probe rendering the picker from a copy of the real
  `~/.helios` state. Built on the unpushed `codex/helios-gemini-draft-fix`
  commits; GitHub auth still missing on the Linux workstation, so branch
  `claude/model-picker-fixes` is local only.

## 2026-11-23 — Honor Gemini session capacity before starting a driver

- The background cache's soft limit counted only bound sessions and
  requested eviction without waiting for EOF to take effect. Gemini now
  checks its four local slots before a new launch. A starting or closing
  process occupies a slot until its exit is observable.
- At capacity, retire the least recently used idle Gemini background
  process. Leave active, starting and queued work alone. A refused send
  returns to the composer while a slot becomes available. Bound the EOF
  wait for idle Antigravity children and surface pre-init error results
  without treating the first prompt as sent.

## 2026-11-23 — Keep the Messages draft when changing models

- The first cross-provider pick in a fresh chat resolves a Work ID. Move the
  visible draft to that ID when restaging the same Work so the composer
  keeps its buffer, cursor and undo history.
- Resolve the Work before restoring drafts from the sidebar. Native
  participants of the same Work share one draft, and a deliberate New Chat
  or another Work gets its own draft.
- The native composer regression reproduces the empty buffer on the first
  provider pick and checks repeated switches and New Chat isolation.

## 2026-11-23 — Agent-launched Claude sessions get their own sidebar filter

- Symptom: the sidebar filled with hundreds of rows the user never started.
  A headless `claude -p` batch in `$HOME` wrote one
  transcript per call; the cwd-based Temporary rule (`/tmp`, `_tmp_*`) cannot
  catch `$HOME`, and agent scratch has since moved out of `$HOME`.
- Transcript metadata alone cannot separate them: Helios's own Claude chats
  are also `entrypoint: sdk-cli` / `promptSource: sdk`. A Work binding is not
  proof of ownership either — `resolve_native_work` lazily binds any transcript
  the user merely *opens* (3 batch rows on the dev host had bindings, zero turns).
- New `backend/session_origin.py`: a local transcript is agent-launched when
  its first `entrypoint` starts with `sdk` and no Work Helios has *driven*
  (an `execution_attempts` row or a `user.message` event) binds it. Read-only
  SQLite, ~2.5 ms warm; the entrypoint scan is bounded (64 lines / 256 KB) and
  cached once found. It fails open: an unreadable store hides nothing; live,
  selected and pending sessions are never classified; pool rows are skipped.
- Session list: new **Agent-launched** filter (shown only when non-empty),
  excluded from All, This machine and per-cwd choices; agent-only cwds mint
  no filter entry; `reveal_session` falls back to it. Sending a message in
  one from Helios adopts it into the normal list.
- Dry run against a real `~/.claude/projects` + `work.db`: 146 rows →
  7 visible (exactly the user's own chats), 139 behind Agent-launched.

## 2026-11-09 — Muse Stop no longer bricks the session; context meter fixed

- `MuseServeDriver.stop()` sent `turn/interrupt` and immediately SIGTERM'd
  the `muse serve` process group, racing Muse's cancelled terminal. The
  terminal was lost, so Helios reported an unconfirmed terminal receipt and
  the execution attempt stayed `running` forever — the chat could never take
  another message (observed live: the stuck session's Muse log shows a
  clean `cancelled` terminal that Helios never recorded).
- Fix: an explicit Stop during a turn now only sends `turn/interrupt` and
  lets the cancelled terminal finish the attempt and free the session for
  the next message (the Codex pattern); a second Stop for the same turn
  escalates to the kill. Teardown (`interrupt=False`), idle stop and
  protocol failure still kill the process, and a refused interrupt no longer
  surfaces as a user-facing error. Cancelled turns now also flush messages
  typed while the cancellation was in flight.
- Context meter: the mirror transcript stored turn spend (every step's
  full-context input summed, plus cache reads that input already includes),
  and the restore path read it as resident occupancy — one live session
  showed 19.1M against its 1M window. The mirror and result `usage` now
  carry occupancy (Muse's counted-once `contextUsage` when sent, else the
  last step's input) and each turn ends with a `usage-updated` refresh;
  turn spend remains in `turn_usage` for the footer and receipt. Sessions
  with an inflated record heal on their next turn.
- The stuck live attempt was released by hand via
  `reclaim_orphaned_execution_attempts([attempt_id])`; no app version or
  changelog changes.
- Validation: new stop and context tests in tests/test_muse_driver.py fail
  on the old code and pass after; full suite and ruff clean.

## 2026-11-04 — claude — Reasoning overview carried onto main

- **Branch:** `claude/reasoning-overview`. Cherry-picked the 2026-10-29 compact reasoning overview (`a86797f`) onto current main; the rest of its original branch (pending sidebar sessions, reliability) had already landed through PR #52 and the 0.114 train, so the old PR was closed as superseded.
- **Change:** Multiple public reasoning summaries share one surface with a three-line latest-summary preview and one counted, expandable full history (live and reloaded transcripts).
- **Validation:** message-bubble tests on merged main; ruff clean.

## 2026-11-03 — Bound CI status checks and superseded PR work

Bound the final CI status job to five minutes while retaining every required upstream result. Cancel superseded pull-request runs by PR number; give non-PR and reusable workflow runs separate groups so they can finish independently. Validation: actionlint, workflow structure checks and the required native pull-request checks.

## 2026-11-02 — Deleted sessions no longer return as ghost rows (0.115.1)

- Spencer deleted a session and the row came back as "Session 82f94fae". The
  file on disk held only `last-prompt`, `atis-latch` and `cost-state`: the
  exit trailer the claude CLI writes on SIGTERM. `_teardown_driver` only
  *starts* the stop (SIGTERM now, SIGKILL backstop at 1.6 s), the unlink runs
  immediately, and the dying process recreates `<id>.jsonl` afterwards. A
  fresh no-content stub sits inside `_SIDECAR_DISPLAY_GRACE_S`, so the next
  reload listed it. Archive had the same race.
- Fix: `SessionList._removed_sessions` records each id removed this run and
  how (delete/archive). `projects.purge_removed_sessions` runs on every
  `reload()`: it re-applies the same removal to a late-written file and never
  lists that id again, even if the late write has real content (an in-flight
  turn). A one-shot recheck 3 s after the removal clears the file from disk
  without waiting for some other reload. Read-only pool rows are never touched.
- Not covered: if Helios quits within the stop window, a contentless stub can
  flash for up to 15 s on the next launch; the orphan sweep archives it after
  10 minutes.
- Validation: tests/test_deleted_session_ghost.py (6 helper tests plus 3 that
  go through the real SessionList delete/archive path; those 3 fail on main
  with `{'doomed', 'kept'} == {'kept'}`), full suite, ruff.

## 2026-10-30 — Inline Archive/Delete confirm on sidebar rows (0.115.0)

- Spencer asked for no pop-up on a row's delete: the trash icon now crossfades
  (Gtk.Stack, interpolated width) into *Delete* while *Archive* slides in from
  the right (Gtk.Revealer SLIDE_LEFT), all in `_SessionRow`. One row open at a
  time (`SessionList._confirming_id`, reopened without animation across a list
  rebuild); Escape, a capture-phase press elsewhere in the list, or 1.5 s off
  the row folds it back.
- A confirmed row folds (child revealer SLIDE_UP plus `.helios-row-removing`,
  which also collapses libadwaita's sidebar-row min-height; without it an empty
  36 px pill sat there until the rebuild), then runs the action exactly once
  with a timeout backstop.
- Archive = `session_archiver.archive_session` (same move as the 4-day pass).
  It emits `sessions-deleting` (drivers stop first) then a new
  `sessions-archived`, NOT `sessions-deleted`: that handler wipes conversation
  settings and Work bindings, and an archived transcript still exists.
- GPT review (gpt-6.1-sol) caught a retired row's leave timer clearing the
  rebuilt row's ownership; `_on_row_confirm_changed` now ignores any row not
  currently in `_rows_by_id`.
- Validation: tests/test_session_row_inline_confirm.py (8), full suite green,
  frames captured on a private Xvfb with the real stylesheet.

## 2026-10-29 — Show real app interactions with short GIFs

- Replace the README's static hero with an app-action loop; add Git review,
  conversation switching and project-file references.
- Keep fictional project data and staged provider replies explicit. Provide
  reduced-motion stills and link the narrated full tour and hosted guide.
- Use reviewed recordings of the current app; preserve the application version
  and runtime. Validate decoded motion, media sizes/hashes and documentation
  links, then run the required repository CI checks.

## 2026-10-29 — Complete the hosted user guide and refresh reference details

- Link the searchable website guide from the README and assistant index.
- Correct title-generation defaults, app-state relocation and native provider
  capability details in the source reference guides. Keep the application
  version and runtime behaviour unchanged.
- Document current image routes, reasoning controls, Kimi permission mapping
  and the scope of native settings. Add concise contributor guidance.
- Validation: documentation links and fragments, release consistency and
  existing CI acceptance checks; no provider request is needed for this change.

## 2026-10-29 — Refresh public documentation and first-run guidance

- Rework the README around the six provider integrations, the project workspace and a clear first chat. Add a quickstart and links to the feature, provider and demonstration guides.
- Distinguish the current release package from the stable APT channel, verify downloaded package checksums before installation, and complete the source dependencies for browser, terminal and screenshots.
- Align account setup, Google permission labels, provider capability descriptions and project URLs. Preserve the application version and runtime behaviour.
- Validation: local documentation links and headings, shell-example syntax, metadata parsing and diff checks; no application code changed.

## 2026-10-29 — muse — Instant sidebar rows and faithful session restore

- **Branch:** `claude/session-sidebar-restore` (from GitHub `main` f1a358f).
- **Change:** Sidebar gains optimistic pending rows: the staged fresh chat shows on New Chat, the first send titles it with the prompt, and `session-started` shows the real provider row in the same turn instead of after the 400ms + file-poll path (now reconciliation only; background starts included). Restored sessions adopt their remembered provider model immediately (catalog revalidates on arrival; sends stay fail-closed), context fill is sized/re-requested under the adopted model, and Muse/Gemini mirrors persist turn usage so context restores after restart.
- **Review:** GPT cross-review (gpt-6.1-sol via tandem) found background `session-started` events returned before the pending row was created; fixed and regression-tested at window level.
- **Validation:** focused sidebar/restore/Muse/Gemini/catalog suites pass in the shipping worktree; full suite same five pre-existing failures as clean HEAD noted during development; Ruff clean.
- **Version:** 0.114.3 → 0.114.4 (patch: correctness fixes, no new capability surface).


## 2026-10-28 — Require native and installed-package runtime acceptance

- **Branch:** `test/installed-runtime-acceptance`.
- **Checks:** Require backend compatibility on Python3.11/3.13, the complete native GTK/WebKit/VTE suite on Ubuntu26.04, and a built/installed Debian candidate launched outside the checkout. Verify the executable, resources, real main window, composer, WebKit page, About dialog and normal exit. Failed or skipped lanes fail the existing `tests` aggregate; tagged releases consume the tested package.
- **Defect found:** The installed application exited139 during C++ teardown of WebKit's process-wide context, after Python had finalized its URI handler. Register the handler on a pane-owned context and bind new views to it instead. The unchanged installed package reproduces139; the corrected package loads a real document and exits0.
- **Validation:** Complete native suite3593passed; installed candidate startup/browser/quit check passes; Ruff, workflow lint and diff checks pass. No provider session or paid request was started.



## 2026-10-28 — codex — Release capability and interaction fixes (0.114.3)

- Prepare the merged model-capability and interaction-lifetime fixes for the normal signed package release. Update version metadata, changelog and installation documentation together; preserve earlier immutable tags.
- Source validation already passed3593 isolated native tests with exact-head CI. Release-source checks, artifact provenance, archive admission and installed-package verification are recorded with the release. No provider session is interrupted by package preparation.


## 2026-10-28 — codex — Align effort and headless permission capabilities

- **Branch:** `codex/capability-alignment`.
- **Changed:** OpenRouter uses per-model reasoning levels, defaults and mandatory reasoning; minimal/xhigh/max retain their exact wire values. Background catalog discovery migrates old capability caches and refreshes after24hours; UI/send reads remain cached-only. Missing/malformed effort declarations do not invent controls.
- **Native policy:** shared catalog snapshots validate staged/live GPT, Muse and Google choices, repair incompatible restored/model-switch choices, and never implicitly select an Ultra lease. Muse rejects arbitrary values; live GPT/Muse/OpenRouter changes require model capabilities. Claude distinguishes unknown metadata from explicit no-effort support, disables explicitly unsupported controls, and preserves newly advertised levels rather than filtering through static constants. Kimi retains native config acknowledgement.
- **Google:** omit the unadvertised High startup default. Expose only distinct native permission modes; use Sandboxed/Read only labels and explain that headless approvals cannot be answered. Existing Auto/Don't ask aliases resolve to the same sandboxed native behavior they previously invoked.
- **Validation:** seven new initial regressions fail on unchanged release source. First full isolated GTK run on the Linux workstation passed 3,567 tests; final cache/default edge cases and integrated validation follow. Ruff and diff checks pass. No installed package, live provider or paid model request was changed.

## 2026-10-28 — codex — Qualify Muse reliability package ingress (v0.114.2)

- The 0.114.1 signed-archive scan found pre-existing comment markers, internal roadmap references and synthetic test identifiers. Removed the markers/references and used documentation-range addresses and a standard example username; no scanner exception or runtime behavior change. Preserve immutable v0.114.1 and publish the same reliability fixes as v0.114.2.


## 2026-10-28 — codex — Cross-provider question and approval lifetime audit

- **Branch:** `codex/provider-interaction-audit`, extending the pending dialog-cleanup PR47.
- **Reproduced/fixed:** OpenRouter Stop and permission changes left approval dialogs alive; permission changes did not wake the worker. Deferred presentations now check current approval state, permissions and cancellation. Invalidations dismiss dialogs and wake workers without reviving consent.
- **Claude:** a root terminal left root questions/tool/plan approvals answerable. Clear root prompts on terminal, preserve background child prompts even before actor projection, and clear every prompt on process exit. No synthetic answers are sent after terminal evidence.
- **GPT:** terminal results did not retire pending interactive requests; a delayed delivery could prompt for an ended turn. Resolve only matching-turn interactions and keep bounded completed-turn IDs to ignore late questions. Other turns and stale terminal events remain isolated.
- **Google/Gemini:** current Antigravity headless adapter explicitly lacks interactive questions/approvals. Inspected receipt correlation, duplicate results, cancellation, failed persistence, unknown exits and queue handling; its existing regressions pass, with no matching defect reproduced.
- **Validation:** four new regression cases failed before implementation; expanded focused suite **477 passed**. Full native and final integrated checks follow. Provider-specific signal-wiring coverage now includes all six native/provider paths. No provider process, paid API, installed package or live session was touched.

## 2026-10-28 — codex — Close settled Muse questions and approvals

- **Branch:** `codex/muse-question-cleanup`, based on the separate Muse reliability release PR46.
- **Reproduced:** `userInput/settled` cleared driver state while leaving the active/retried dialog open, blocking queued questions. `approval/resolved` was ignored, and terminal turns retained pending approvals.
- **Fix:** emit the existing `interaction-resolved` window signal for exact presentation IDs, invalidate callbacks before closing dialogs, and clear approvals when a turn ends. Keep native session matching and stale-answer fencing. Add the real window queue and catalog-worker tests to native CI; isolate worker tests from installed provider CLIs.
- **Validation:** the Linux workstation's development tree passed all **3,546** isolated GTK tests after correcting intentional caret/motion expectations. The follow-up release tree is separately validated, retaining upstream Kimi and the release PR's additional lifecycle fixes. New queue tests cover original/retried prompts, timeout/turn cancellation, foreign-session settlement, late clicks, and external/terminal approval resolution.
- **Deployment:** review branch only; no installed package or running app modified. Version remains the parent release's 0.114.1 until landing.

## 2026-10-28 — codex — Release Muse session reliability (v0.114.1)

- Reconciled the two local Muse hotfix commits onto GitHub main in an independent worktree. The Linux workstation's original main and its unrelated UI commits remain preserved on `preserve/lifecycle-import-20261028`; its obsolete GitLab tracking branch explains the misleading ahead/behind count.
- Host continuations stream and persist, background work protects drivers from eviction, native goals and busy state reach the window, and active Goal envelopes request all unblocked steps before yielding. Typed answers and rejected-question retry retain native IDs and stale-dialog fencing.
- Additional release checks fence stale turn terminals, retain workflow IDs across partial updates, and fail closed when a continuation transcript cannot be saved. No automatic goal retry loop or changed concurrency/budget policy is introduced.
- Validation: 192 focused native GTK, question, driver-manager, Goal and Work-store tests pass; Ruff passes. Release checks and deployment evidence are recorded in the tracker and shared project status.
- The running packaged Helios process is preserved while the migration's XNote session finishes. Installing a package does not load these changes into an already-running process.


## 2026-10-28 — agy — Muse background continuation turns, background task tracking, and end-to-end execution

- **Report:** Sessions stopped or appeared finished before work was complete compared to macOS agent apps. Investigation identified four compounding causes: (1) `MuseServeDriver` dropped host-initiated continuation turns when a background `workflow`, `subagent`, `monitor`, or background `toolCall` completed because `_finish_turn` exited early whenever `_execution_attempt_id` was `None` and `turn/started` only allocated `StreamingAssistant` inside `send_user_text`; (2) `MuseServeDriver` lacked `has_background_work`, so `DriverManager._is_working` treated Muse sessions with running background workflows/subagents/tools as idle (exposing them to the 4-driver LRU cache and 30-minute idle reaper) and never populated `BackgroundPane`; (3) `MainWindow._on_native_turn_status` only cleared busy state on terminal statuses and never set busy on `inProgress` for host-initiated turns, nor did `MainWindow` wire `background-tasks-changed` or `native-goal-updated` for `MuseServeDriver`; (4) Goal envelopes and global `AGENTS.md` / `CLAUDE.md` lacked explicit instructions against stopping after one slice of a multi-step request.
- **Fix:**
  - `backend/process/muse_driver.py`: initialize `StreamingAssistant` and `_is_busy = True` on host-initiated `turn/started`, handle `turn/foregroundCompleted` and `session/goalChanged` (`native-goal-updated`), persist and emit `turn-appended` + `result` for host-initiated continuation turns in `_finish_turn`, preserve active background `subagent`/`workflow` and open `toolCall` entries across turn boundaries (`has_background_work`, `background_task_rows`, `background-tasks-changed`, `stop_background_task`), and process background item settlements before the stale-turn `turnId` filter in `_on_item`.
  - `main_window.py` & `widgets/background_pane.py`: wire `background-tasks-changed` and `native-goal-updated` on `MuseServeDriver`, set composer/toolbar busy state on `turn-status-updated` (`inProgress`), and add `subagent`/`workflow` labels to `BackgroundPane`.
  - `backend/session_goals.py` & global instruction files (`~/.helios/AGENTS.md`, `~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`): instruct agents to execute all unblocked phases/items in a turn rather than stopping after one slice to ask for confirmation.
- **Validation:** 64 focused tests (`test_muse_driver.py`, `test_muse_questions.py`, `test_driver_manager.py`, `test_session_goals.py`) and `ruff check .` pass.

## 2026-10-28 — codex — Muse typed answers and pending-question recovery (local hotfix)

- **Branch:** `codex/muse-question-answers`. An ops server's retained Muse receipt proves the defect: a typed URL was sent as `selectedLabel` although it was not one of the offered labels; MSP rejected it with `-32057 userInputAnswerInvalid`. The driver also removed the pending question before acknowledgement, leaving the turn waiting without an answer surface.
- **Fix:** GTK-free `backend/process/muse_questions.py` maps native IDs through the dialog, uses `freeText` for typed answers, and preserves multiple selections plus typed Other text as choices + `note`. Both text fields enforce the native 500-character limit without truncating or silently cancelling. The driver retains pending questions until native acknowledgement/settlement and re-presents definite validation rejections. Retries get fresh UI presentation IDs bound to the same native prompt, passing the window's deduplication while fencing old-dialog callbacks; duplicate submissions and late rejections after settlement are also fenced.
- **Contract/evidence:** exported the installed Muse Code 1.4.6 MSP schema offline. A real isolated native session accepted the translated free-text answer, emitted `userInput/settled` with the text intact and completed the turn. Native memory-only (`--no-session-log`) probes do not offer `request_user_input`; the successful probe used a disposable XDG data directory. No real session was resumed or answered by the probe.
- **Four sessions:** the existing Work admission policy caps Muse at four concurrently running attempts, including turns waiting for answers. This is independent of the four-driver idle-cache eviction target and is not a cap on saved chats. Neither policy was changed; no live admission rows were edited.
- **Validation:** **168** focused Muse/question/Work-store regressions pass, including the real window queue's retry and stale-callback handling; full native GTK suite: **3,534 passed, five failures**, all reproduced on unchanged HEAD: two streaming-paragraph tests, two catalog-refresh tests that reach the local agy binary, and the reduced-motion CSS expectation. Ruff and diff checks pass.
- **Installed locally:** the packaged Muse driver was byte-identical to the patch base. Installed only the changed driver and its new helper into the existing package; verified imports and exact file equality. This is a local patch, not an apt release, and a future package upgrade may replace it. The running app and its active sessions were left untouched. Restart Helios when safe to load the fix; the unanswered ops-server question must be answered again after native resume presents it.


## 2026-10-26 — kimi — Native Kimi Code membership provider (v0.114.0)

- `backend/kimi_{binary,env}.py` discovers the official CLI and performs bounded, tool-free managed-auth/model probes. `process/kimi_driver.py` implements ACP models, thinking, modes, streaming, tools, questions/approvals, images/resources, MCP, usage, compact/fork, cancellation and native identity. The account probe has no tracker credential; interactive sessions receive only the standard grant.
- Provider identity, model picker, Settings/Accounts/Tools, Work admission/receipts, mirrored transcripts, exact resume, provider chips and native command palette are wired. Docs: `docs/kimi-subscription.md`. ACP audio, quota windows and unsupported/undocumented methods are honestly absent.
- **Validation:** focused Kimi/provider tests and the real macOS managed-account ACP catalog probe pass (six models, K3.1 Pro default). Full macOS suite has only the two known `/private` path-prefix failures. Full Ubuntu GTK suite, Ruff F rules, compileall, gitleaks and diff checks pass. Live acceptance on the Linux workstation passed a real Work receipt, real-window turn, exact resume/fork context, dynamic settings, tool approval/denial, 64×64 vision, text resource, cancellation and native compact.

## 2026-10-22 — claude — Opt-in worktrees (v0.113.0)

- **Roadmap Phase 3e.** `backend/worktrees.py`: `create` (`git worktree add -b helios/<repo>-<time> state_dir()/worktrees/<name> HEAD`), `is_helios_worktree`, `remove` (refuses foreign folders and dirty trees; runs from the common dir; keeps the branch). New-chat popover entry → `_start_new_chat_in_worktree` (thread, then `_show_fresh_chat_ui`); Changes pane shows *Remove worktree* only for Helios worktrees.
- **Not the v0.66.0 lease/redirect:** nothing happens unless the entry is picked; no admission or write-collision logic was added (see the "NO write-collision guard" note in AGENTS.md).
- **Validation:** real-repo tests; on Xvfb the new chat's cwd was the worktree and the pane offered removal.

## 2026-10-22 — claude — Browser actions and run configs (v0.112.0)

- **Roadmap Phase 3c/3d.** `browser_click`/`browser_type` run in the isolated `helios` world (DOM is shared; typing uses the prototype's native value setter + input/change so React sees it); `browser_console` reads a buffer that `_CONSOLE_CAPTURE` (a document-start `UserScript` in the page world) fills — page-controlled data, like page text. All three go through `_consent_for_view`. *Add to chat* snapshots the visible tab into `state_dir()/media` and the window attaches it.
- `backend/run_configs.py` reads `.claude/launch.json` (`configurations[].{name, runtimeExecutable, runtimeArgs, port, cwd, env}` — schema per third-party docs, no official page found) or package.json scripts; `TerminalPane.run` types the command into a new tab and polls the port (500 ms, 2 min) before emitting `preview`.
- **Validation:** on Xvfb against a local form: typed, clicked by text, read "Hello, Spencer!", console returned log/log/warn in order, bad selector explained, Add to chat wrote a PNG. A launch.json `python3 -m http.server 8765` config ran and fired the preview. Tests added.

## 2026-10-22 — claude — Terminal and Background panes (v0.111.0)

- **Roadmap Phase 3a/3b.** `widgets/terminal_pane.py`: Adw.TabView of `Vte.Terminal`, shell spawned lazily on first map in the chat's cwd (falls back to `$HOME`), `set_size(40, 10)` so the default 80x24 request does not push the pane past the window, `send-to-chat` → `_on_terminal_send` appends a fenced block to the composer (never auto-sends). PyGObject's `spawn_async` needs BOTH `child_setup` and its data argument despite the docstring (measured, VTE 0.84). Workspace pages appended at the end so saved pane indexes keep their meaning.
- `ClaudeCliDriver.background_task_rows` + Claude-only `background-tasks-changed` signal (wired in the `isinstance(ClaudeCliDriver)` branch), `stop_background_task` (`stop_task`) and `task_output_path` (`<tmp>/claude-<uid>/<encoded cwd>/<session>/tasks/<id>.output`, the path this session's own background jobs used). `widgets/background_pane.py` renders them; `_bind_visible_driver` refreshes it on chat switch.
- **Validation:** terminal driven on Xvfb (opened in the chat folder, ran a command, Send to chat filled the composer); new tests. Suite green apart from the 2 pre-existing local failures. The `AdwToastOverlay exceeds … width` warning at 1500 px pre-exists on main.

## 2026-10-22 — claude — Rewind and fork from a message (v0.110.0)

- **Roadmap Phase 2c (Claude).** `backend/transcript_fork.fork_before(path, uuid)` copies the JSONL records before a user message under a new session id (rewriting `sessionId`, dropping torn lines, atomic write) and returns the message text. Verified with the real CLI: a conversation that set codeword PELICAN then BADGER, forked before the second message, resumed answering PELICAN while the source answered BADGER.
- **UI:** user bubbles with a uuid and timestamp get a ⋮ menu wired to `win.rewind-before(s ts)` (Rewind narrowed to the latest checkpoint at or before the message, +5 s skew) and `win.fork-from(s uuid)` (provider must resolve to anthropic; settings cloned; fork revealed and the text put in the composer).
- **Not done:** fork from a message for GPT (Codex `thread/fork` has no cut point), Muse (`session/fork` source cut cursor untried) and OpenRouter (history file copy). GPT keeps its head fork in the command palette.

## 2026-10-22 — claude — Review pane (v0.109.0)

- **Roadmap Phase 2a + 2b.** `backend/git_review.py` holds every repository WRITE (hunk apply via `git apply [--cached] [-R]` from stdin, file stage/unstage/restore, commit, push with `-u origin <branch>` when there is no upstream, `gh`/`glab` PR command); `git_changes` stays the bounded read-only side. Untracked files are trashed with `Gio.File.trash`, never deleted.
- **UI:** `ChangesPane` renders one card per hunk (GtkSource diff view, Stage/Unstage/Discard, comment toggle), keeps comments across refreshes, and emits `feedback(str)`; the window sends it through `_on_composer_send` so it queues like a typed message. Writes run on a thread and refresh afterwards.
- **Validation:** `tests/test_git_review.py` runs against real temporary repositories; the pane tests were rewritten for hunk cards. Driven on Xvfb against a scratch repo: clicking a hunk's Stage staged exactly that hunk.

## 2026-10-22 — claude — Image input (v0.108.0)

- **Roadmap Phase 1b.** Attachments stay `@path` text (queue, drafts and recovery untouched); drivers convert image references at the wire via `backend/attachments.py`: Claude `anthropic_blocks` (stream-json image blocks), Codex `codex_inputs` (`localImage {path}`), Muse `muse_inputs` (`{type:image, mediaType, base64Data}` — shape probed against `muse serve`'s validator). 5 MB cap per image; larger stays a path. Bare `@path` references drop trailing prose punctuation.
- **Composer:** clipboard image paste (only when the clipboard offers no text), portal screenshot button (Xdp/XdpGtk4, imported lazily), thumbnail row for referenced images. The sent user bubble carries `Turn.images`; `CodexTranscriptWriter._write_user` stores path-backed image blocks.
- **Verified live:** Claude Haiku (`--tools ""`) answered "Blue background, yellow rectangle."; Muse Spark "Blue and yellow."; Codex App Server turn "Blue and yellow." with no commands — all from the image alone. Composer thumbnail checked on Xvfb.
- **Not done:** OpenRouter (history replay assumes text content; needs a careful change) and Gemini (agy headless has no image input) keep text paths. No downscaling of large images.

## 2026-10-22 — claude — Images in the transcript (v0.107.0)

- **Roadmap Phase 1a** (`docs/PARITY-ROADMAP-2026-10.md`).
- **Model:** `transcript.ImageRef(media_type, data|path)`; `ToolResult.images`, `Turn.images` (added to `__slots__`). `image_ref()` reads Anthropic blocks (base64 or `path` source); `images_in()` also reads MCP `{type:image,data,mimeType}` and nested `content`. Codex `imageView`/`imageGeneration`/`mcpToolCall` and Muse `toolCall` results carry images.
- **Storage:** `backend/media.py` writes base64 once to `state_dir()/media/<sha256[:24]>.<ext>`; `CodexTranscriptWriter` stores path-backed image blocks (never inline data), so mirrors stay small and reload the images.
- **UI:** `widgets/image_strip.py` thumbnails (scaled with GdkPixbuf to 140 px — a Gtk.Picture grows to its paintable's natural size) appended to the bubble body, not the collapsed activity group; `win.open-media(s)` opens a path in the browser pane (WebKit renders images, PDF via PDF.js, HTML) or falls back to `Gtk.FileLauncher`. Tool cards get an open button for an existing absolute `file_path`/`path`.
- **Validation:** real window on Xvfb: a chat with a screenshot tool result shows the thumbnail; clicking opens it full size in the pane. Tests in `tests/test_transcript_images.py`.
- **Not done:** OpenRouter's tool loop flattens MCP results to text, so its images are still dropped (needs the tool message to carry image parts too). Image *input* is Phase 1b.

## 2026-10-22 — claude — Land the browser pane (v0.106.0)

- **What:** cherry-picked the four `claude/browser-pane` commits (2026-10-16) onto 0.105.4 as Phase 0 of `docs/PARITY-ROADMAP-2026-10.md`; only bookkeeping conflicted. Its 2026-10-16 entry below records the Xvfb validation and GPT review.
- **Known gap carried into Phase 1:** `browser_screenshot` returns MCP image content to the agent, but the transcript parser still drops image blocks, so the person does not see it yet.

## 2026-10-16 — claude — Browser pane for agents (v0.106.0)

- **Branch:** `claude/browser-pane` (stacked on `claude/usage-stats`)
- **Why:** parity with the Claude desktop browser pane and the ChatGPT/Codex
  built-in browser: agents should show HTML reports and dev servers in-app.
- **What changed:** `widgets/browser_pane.py` (Adw.TabView of WebKit 6
  WebViews, persistent NetworkSession under `state_dir()/browser`, UTF-8
  default charset, per-host consent dialog for non-local reads);
  `backend/browser_target.py` (address resolution + `is_local`);
  `backend/browser_tools.py` (tool schemas, D-Bus names, `publish`/`server_entry`);
  `browser_mcp.py` + `scripts/helios-browser-mcp` (stdio MCP → session-bus
  `Call`); window: `Gtk.Paned` [main stack | pane], header toggle,
  `win.toggle-browser` Ctrl+Shift+B, `register_object_with_closures2`.
  Injection: Claude `--mcp-config` (merged with the Router), Codex thread
  `config.mcp_servers` with `default_tools_approval_mode="approve"`, Muse
  `requestedCapabilities: ["sessionMcp"]` + `config.mcpServers` (optional),
  OpenRouter `EstateMcp(extra=...)`.
- **Validation (real app on Xvfb, private bus + state dir):** every tool via
  the real launcher (open/navigate/back/read/screenshot/tabs, refusals); the
  approval dialog (Allow once → read, then Deny → error); a Claude Haiku
  session opened and read `report.html` (first guessed `target` because Claude
  defers MCP schemas — the error now names `url`); a resumed Muse session read
  `details.html`; `codex exec` with the same server config read it (fails with
  "requires approval" unless `approve`); a raw App Server `thread/start` with
  the Helios thread config reported `helios_browser` `ready`.
- **GPT review (gpt-6.1-sol) — fixed:** consent applied to a stale host;
  every `file://` path was "local" (an agent could read `~/.codex/auth.json`);
  agent `browser_open` of any remote URL was ungated (an egress path even under
  a no-network Codex sandbox, since the tool is pre-approved); `browser_tabs`
  leaked titles/URLs of pages the person opened; `about:blank` popups inherit
  their opener's origin; deferred steps could raise without replying;
  screenshot race; timed-out waiters leaked; `register_object_with_closures2`
  is GLib 2.84+ (24.04 has 2.80); PNGs over 1 MiB broke OpenRouter's MCP client;
  Codex's 60 s tool timeout vs the consent dialog.
- **Second GPT pass — fixed by design, not patches:** a free `file://` page
  could frame any file (screenshot showed it); a symlink flip + reload loaded
  outside content; `http://evil.com\@localhost` was "localhost" to urlsplit
  but evil.com to WebKit; dialogs outlived their call. Project/temp files now
  load as `helios-file://<random root key>/…`, served by a handler that checks
  the file it actually opened (`/proc/self/fd`) is inside the root — WebKit
  refuses `file:` frames from that origin (verified by snapshot). `file://` is
  never free; history moves and reloads re-ask; backslashes/control chars are
  refused; the dialog expires at 170 s and a late answer does nothing; grants
  clear when the tab leaves their scope; a folder containing `$HOME` frees
  nothing.
- **Third GPT pass — fixed:** another chat could learn a root key from
  `browser_tabs` and frame/script that project (now: the handler serves a root
  only when the requesting tab's own URL is on that key, and helios-file URLs
  are always redacted); remote frames/fetches from free pages carried the
  pane's cookies (now: ITP on the persistent session — measured, the framed
  and `credentials:include` requests went from `sid=SIGNEDIN` to no cookie);
  `.log`/README/source files failed as octet-stream (UTF-8 sniff →
  text/plain); the caller-supplied `_cwd` (now a per-spawn token →
  `(cwd, agent)` registry in `browser_tools`; unknown tokens are refused, never
  widened to the selected chat); NUL paths raised ValueError unanswered; the
  64 MiB cap is enforced on the read; fragments/queries kept; "Open in your
  browser" maps back via `delocalize`; `/tmp` is no longer a free root (it
  holds other agents' transcripts).
- **Not done:** click/type/eval tools; Gemini; clear-browsing-data UI; GPT
  inside the GUI rig (Codex credentials are in the GNOME keyring); remote
  subresources embedded in a local page load without asking.

## 2026-10-22 — claude — Land the usage-stats branch (v0.105.4)

- **What:** cherry-picked `claude/usage-stats` (2026-10-16, two commits, GPT-reviewed twice) onto 0.105.3 as Phase 0 of `docs/PARITY-ROADMAP-2026-10.md`. Its own entry below still says v0.105.0; that number shipped first as the Accounts page, so it releases as **0.105.4**.
- **Overlap resolved:** 0.105.2 had independently fixed the Muse meter inline; the branch's `_emit_context_usage` (falls back to the catalog window when `windowTokens` is absent) replaced it. Both Muse meter tests kept. 0.105.2's `set_window(0)` reset and tooltip coexist with the branch's "N used" caption for Gemini.
- **Validation:** suite green apart from the 2 pre-existing local failures; the branch's own Xvfb verification is in its entry.

## 2026-10-22 — claude — Keep sessions with background work alive; driver-truth dots (v0.105.3)

- **Reported:** a Claude session "randomly stopped"; another showed a green dot while its caption said working.
- **Stopped:** `reaping idle background driver c43124fc` at 08:43 (10 min after its turn). Measured on claude 2.1.308 with a backgrounded `sleep 20`: `result` arrives first, then `system/background_tasks_changed {tasks:[…]}`, `task_started`, later `task_notification` and a wake-up turn. `ClaudeCliDriver` ignored `background_tasks_changed`, so `reap_idle`/`evict_for_cap` saw `is_busy=False` and EOF'd it. Now `has_background_work` gates both via `driver_manager._is_working`.
- **Dot:** `session_state._scan_tail` reads READY when a bound session's newest record is assistant text, which happens mid-turn because the CLI writes text, thinking and tool_use records separately. `SessionList` now takes a working-ids provider (`driver_manager.working_session_ids`) and forces WORKING for Helios-driven sessions that are busy or have background work; other rows keep the tail heuristic.
- **Validation:** `tests/test_background_work_keeps_session.py` (driver parsing, reaper/cap, dot override). Suite green apart from the 2 pre-existing local failures.

## 2026-10-22 — claude — Muse context meter, quiet model switches (v0.105.2)

- **Muse meter:** `session/tokenUsage` emitted `usage-updated(cumulative promptTokens, cumulative outputTokens)`; the signal contract is `(used, window)` (see `openrouter_driver` docstring), so the meter showed the output total as the window. `session/contextUsage` (`usedTokens`, `windowTokens`) — previously routed to `activity-updated` and read by nothing — now drives it. Claude, Codex and OpenRouter already emitted `(used, window)`; Gemini emits none (agy reports no window), and `set_window(0)` now clears the meter instead of being ignored.
- **Toasts:** `_apply_model_choice` stays silent on a provider switch when there was no resume target and no running driver. `_toast` adds a GLib timer that dismisses after `timeout` because Adw's countdown pauses under the pointer.
- **Validation:** new Muse meter test; switch-toast test models the real staging sequence. Suite green apart from the 2 pre-existing local `test_model_catalog_refresh.py` failures.

## 2026-10-22 — claude — Gemini account after a keyring sign-in (v0.105.1)

- **Symptom:** after switching agy accounts with `/logout` + `/login`, Accounts showed Gemini as not signed in.
- **Cause:** a fresh agy sign-in stores its token in the system keyring; `antigravity-oauth-token` disappeared, and `signed_in_email` read only that file.
- **Fix:** fall back to the newest `applyAuthResult: email=` line in agy's own logs (`~/.gemini/antigravity-cli/log/`), which agy writes on every authenticated start. Test added.
- **Outcome for the user:** the second Google account lists Gemini 4 Argon; the first did not.

## 2026-10-22 — claude — Accounts page, Codex probe hang (v0.105.0)

- **Asked:** Settings split Claude's account from the other providers, showed no email for most, and offered no way to change any of them.
- **What changed:** `backend/accounts.py` reads every provider's identity (Claude `auth status`, Codex `account/read` via a new `codex_env.fetch_account`, Gemini `google_env.signed_in_email` from the id_token claim only, Muse `account/read` label, OpenRouter key presence) and launches each CLI's own sign-in/out/switch in a terminal (agy has no login subcommand: its TUI `/logout` + `/login`). Settings gains a first *Accounts* page; it re-reads on window re-activation after a launch and calls the credentials-changed hook (forced catalog refresh) when an identity changes. Removed the Settings-page Claude account group and the Muse sign-in row; the Claude binary row moved to a Providers group.
- **Bug found on the way:** `codex_env._read_rpc_response` select()ed the fd but read via buffered `readline()`; a response sharing a chunk with a notification sat in the Python buffer until timeout (~1 in 3 `account/read` calls, intermittent model-catalog failures). Now raw `os.read` with a per-process line buffer; 8/8 probes pass in ~1 s.
- **Verified:** rendered the real dialog on Xvfb with live accounts — all five rows correct (Gemini showed the older Google account, which is why a model was missing).
- **Validation:** suite green except the 2 pre-existing `test_model_catalog_refresh.py` failures (real `agy` on PATH). New `tests/test_accounts.py`.

## 2026-10-22 — claude — Session UX fixes: Muse reasoning, sidebar rows, deletes, model switches (v0.104.2)

- **Branch:** `claude/session-ux-fixes`
- **Reported:** Muse/Gemini "Thinking" with nothing to expand; new sessions missing from the sidebar until they post; deleted sessions lingering as "Session <id>"; errors switching models on new and existing sessions; Gemini 4 Argon missing from the picker.
- **Root causes / changes:**
  - Muse `_on_item` overwrote streamed `summary.n` deltas with an empty `summary` list on every item update and ignored raw `text` when the list was empty. Fixed in `muse_driver.py`. Gemini: agy headless `step_update` has no thinking field, only a `thinking_tokens` count, so nothing can be shown.
  - `_refresh_sidebar_for_live` was a single 400 ms shot; non-Claude providers write their mirror only after the first turn is accepted. Now retries ~1 s apart up to 30 times; background rows appear without selection.
  - Ghost rows: the file was unlinked before the driver was stopped, and sessions run by an external `claude` (e.g. a local launcher script) were deleted and immediately rewritten. New `sessions-deleting` signal tears down Helios drivers first; externally held sessions are refused with a dialog; `unlink(missing_ok=True)`.
  - Only `ClaudeCliDriver` has `set_model`/`set_effort`; other drivers kept the old model forever and Gemini/Muse reasoning changes raised `AttributeError`. `_retire_for_respawn` ends input on an idle driver so the next send resumes on the new setting; `_helios_requested_model` + `_driver_model_is_stale` catch a busy one at send time.
  - `_work_is_executing` now counts busy/initializing Work drivers (a Gemini/Muse resume runs before its attempt row exists).
- **Follow-up (same day): picked model silently replaced.** Spencer picked Muse Full and the session spawned `claude --model opus`. Reproduced on the real window (Xvfb + private state dir, drivers stubbed; a local repro harness): `_show_fresh_chat_ui` left the old row selected; the delete handler's non-preserving `reload` re-selected row 0 → `_on_session_selected` → `_adopt_session_provider` → `_apply_model_choice('opus', quiet=True)`. Unmodified `main` reproduces it; this branch keeps Muse. Fix: `SessionList.clear_selection()` (handler-blocked) on fresh chat; delete/filter reloads preserve selection.
- **Follow-up: no respawns for model changes.** The first cut ended the driver and resumed; replaced with in-place switches: `CodexCliDriver.set_model` (per-turn field), `MuseServeDriver.set_model` → MSP `session/setModel {sessionId, commandId, model:{modelId}}` (probed live: `accepted` + `session/modelChanged`), Muse `set_effort` per-turn. `_helios_requested_model` + `_driver_model_is_stale` apply a mid-turn pick in place at the next send; only Gemini/OpenRouter still resume.
- **Not changed, by design:** a cross-provider switch inside a `single` Work still starts without the other provider's history (collaboration is explicit; see AGENTS.md); the toast now says so. The quiet GPT→Claude fallback when the OpenAI catalog is unverified is pinned by tests as silent; left alone and raised with Spencer.
- **Argon:** not a Helios bug. Google's `fetchAvailableModels` stopped returning Gemini 4 Argon for the account after 2026-10-18 ~22:00; `agy --model gemini-4-argon-medium` now fails "not recognized" in agy 1.4.5.
- **Validation:** 3427 passed; the 2 failures in `test_model_catalog_refresh.py` pre-exist on `main` (they reach the real `agy` on PATH; CI has none). New tests: `test_model_switch_respawn.py`, `test_sidebar_session_lifecycle.py`, Muse reasoning test (fails without the fix).
## 2026-10-16 — claude — Usage stats visible for every provider (v0.105.0)

- **Branch:** `claude/usage-stats`
- **Symptom:** "none of our models show context or usage stats". The ring and
  hover popover existed, but: Muse emitted cumulative `(prompt, output)` as
  `(used, window)` and dropped MSP `session/contextUsage` into an activity
  event; Google never emitted `usage-updated` (window 0 → permanent "·");
  OpenRouter 429 rows carried the upstream name as `provider` and were always
  filtered out, and a failed turn zeroed the ring; switching to a live session
  reset the meter to 0 because the transcript re-read defers to live drivers;
  nothing was readable without hovering.
- **What changed:** Muse uses `session/contextUsage` and maps `usage/changed` /
  `usage/read` (`SubscriptionUsage`) to limit rows (`rate_limits.muse_rate_limit_rows`;
  `humanize_window_mins` moved there from `codex_app_contract`). Google emits
  the fill from each DONE `step_update.usage` (measured: per model call, input
  excludes `cache_read_tokens`; agy publishes no window, so it stays 0 and the
  caption reads "N used"). OpenRouter emits per round and skips zero fills.
  The window caches `drv._helios_last_usage` / `_helios_session_tokens` and
  restores them on switch; limit rows are filed per provider in the popover and
  no longer gated on the visible driver (quotas are account-wide). New
  `usage_caption` label beside the ring; popover gains "This session" totals and
  `set_max_width_chars(46)` on wrapped notes (it outgrew the window and clipped
  the legend numbers). Transcript assistant names now come from one table that
  includes Muse.
- **Validation:** worktree Helios run on Xvfb `:99` under `dbus-run-session`
  with a private `HELIOS_STATE_DIR`: Gemini `13.8k used`, Muse
  `49.8k / 1.008M · 5-hour 6%`, Claude `37.2k / 1M` with legend values and
  "This session". GPT could not be exercised there (Codex credentials sit in the
  GNOME keyring, unreachable from the private bus). Full suite green except the
  two `test_model_catalog_refresh` failures that also fail on `main`.
- **GPT review (gpt-6.1-sol, two passes) — fixed:** a 429 row never cleared
  (now removed after the next reported round); Google fill missing from the
  popover/tooltip; Codex footer/totals counted only the last request (now the
  delta of `tokenUsage.total`, seeded `{}` for a new thread, unknown for the
  first turn after a resume); Gemini "in" ignored `cache_read_tokens` — the old
  test claiming agy input already includes cache was contradicted by the
  measurement and was corrected; background Claude `get_context_usage` was not
  cached; `_apply_context_fill` guessed 1M for an unknown Google window.
- **Not done:** Muse/Gemini transcripts store no usage, so reopening an idle
  session of theirs shows 0 until its next turn.


## 2026-10-14 — Fix startup provider adoption race and in-flight resume driver tracking

- **Branch:** `fix/session-resume-provider-and-startup-race`
- **Symptom:** Resuming a Muse or Google session right after startup could switch the Work lead to the persisted model from `ui-state.json`, clear the transcript pane to a fresh chat, and spawn a contextless session on another provider; additionally, selecting/refreshing the sidebar while a large `session/resume` was still initializing unbound the starting driver and allowed duplicate resume processes.
- **Root cause:**
  1. `_adopt_session_provider` ran during startup session selection before the background model catalog worker populated `_catalog_entries_by_id` / `_openai_entries`, so `_model_for_provider` returned `""` and `_apply_model_catalog` never re-adopted the staged session's provider on completion. `_on_session_selected` also passed the un-adopted `self._model` into `resolve_native_work`.
  2. `DriverManager.driver_for_session`, `DriverManager.driver_for_work_participant`, `route_session_selection`, `_on_session_selected`, and `_ensure_driver` only matched drivers with `is_accepting_input=True` and populated `session_id`, missing `MuseServeDriver` and `GeminiCliDriver` instances while `is_initializing=True` during `session/resume`.
- **What changed:**
  - Record `_pending_session_provider_adoption` when `_adopt_session_provider` runs before catalog readiness, re-adopt on `_apply_model_catalog` completion (unless the user explicitly changed the model), guard `_ensure_driver` against cross-provider hijacking while the startup catalog is still loading, and only pass `self._model` to `resolve_native_work` when its provider matches `session_provider`.
  - Recognize `is_initializing` drivers and their `_helios_expected_resume_id` across `DriverManager`, `route_session_selection`, `_on_session_selected`, `_ensure_driver`, and `_on_composer_send`.
- **Tests:** Added unit coverage in `tests/test_model_catalog_refresh.py`, `tests/test_driver_manager.py`, `tests/test_session_router.py`, and `tests/test_work_participant_switch_window.py`.


## 2026-10-13 — muse — Muse parity audit, complementary tests, 0.103.3

- **What changed:** a Muse session running under Helios audited its own
  parity against Claude/GPT/Gemini, found the canonical checkout was a
  detached v0.101.5 tree with no Muse provider while `main` (0.103.2)
  already ships the complete Muse integration, and verified the ported
  tree byte-identical to `main` for every production file. This change
  lands only what was genuinely missing upstream: complementary
  `test_muse_env.py` coverage (provider identity/registry, model routing
  incl. OpenRouter exclusion, permission-mode parity, fail-closed
  discovery) and the Muse row in the sidebar-chip test.
- **Validation:** full suite green in this worktree (see PR); live
  `muse_env.fetch_auth_status` probe returns `accountLogin` with the
  4-model `muse-serve` catalog.
- **Release:** 0.103.3 (patch — tests and release bookkeeping only).

## 2026-10-13 — claude — Muse Bypass shell + tracker grant (v0.103.2)

- **What changed:** #17 — Bypass spawns `muse serve --disable-sandbox`;
  interactive Muse gets `NORVI_TRACKER_ENV` (Infisical stays Claude-only).
- **Why:** Muse requires bwrap `--ro-bind-symlink` (absent in Ubuntu's
  0.11.1), falls back to its embedded arm64 bwrap under qemu-user, and
  AppArmor's `apparmor_restrict_unprivileged_userns` denies the namespace.
- **Still open:** importing the workstation's MCP servers into Muse settings; Ask-mode sandbox on
  Ubuntu; a native x86_64 Muse binary if one exists.

## 2026-10-13 — Fix Muse "unsafe provider" send rejection

- **Branch:** `muse/fix-unsafe-provider`
- **Symptom:** on the Linux workstation (0.103.0), Spark 1.2 showed in the picker but every
  Muse send failed with "Helios rejected an unsafe provider identity";
  log: `session … came from unknown provider ''`.
- **Root cause:** `MainWindow._driver_provider` allowlist never learned
  `muse`, so the identity fence in `_on_session_started` rejected every
  Muse session. Headless driver probes bypassed the window fence, which
  is why they passed. Sibling parity gaps fixed in the same change:
  `work_coordinator.detach_native`, `session_handoff` labels, and the
  work-store concurrency lanes (`muse: 4`).
- **Tests:** `test_driver_provider_resolves_muse` +
  `test_session_started_confirms_muse_runtime_identity` — both fail on
  0.103.0 code and pass with the fix (stash-proven).
- **Release:** 0.103.1 patch.

## 2026-10-12 — Model picker navigation, duplicates, customization

- **Branch:** `muse/model-picker`
- **What changed:** shared picker hygiene in `model_catalog` (`dedupe_entries`,
  `visible_entries`, `collapse_latest_twins`) applied at the window catalog,
  chat toolbar, and Settings choices; chat picker search is always present
  (was gated above 25 total rows) with a checkmark on the current model;
  Settings default-model combo is searchable; new Settings → Providers →
  Shown models list hides any model from all pickers (selected model exempt,
  restore by re-ticking, stored as `hidden_models`).
- **Validation:** ruff clean; GTK-hidden suite 1,891 passed / 90 skipped;
  picker + Settings tests pass on the GTK lane, including hidden-until-selected
  rendering. Note: a selected-row `set_icon_name` would have erased the
  button label — the marker is a `✓` label prefix + CSS class instead.
- **Release:** 0.103.0 prepared after 0.102.0 (Muse provider) shipped.

## 2026-10-12 — Muse native provider (MSP)

- **Branch:** `muse/native-provider`
- **What changed:** new `muse` native provider driving `muse serve` (MSP v1):
  binary discovery (`HELIOS_MUSE_BINARY` > PATH > `~/.local/bin`), account and
  catalog probes via `account/read` + `model/list`, MSP driver with streaming,
  tool cards, subagent/workflow dock parity, approvals and user-input through
  the existing question dialog, durable execution receipts and transcript
  mirroring (`helios-muse`), Settings → Providers group with terminal sign-in
  and stdin-only API-key storage, and live-proven-only model selection.
- **Evidence:** live `muse serve --provider meta` probes proved the catalog
  (wonder/spark, 1,007,997 context), experimental `account/read` states, and a
  full driver turn (`pong`, success receipt with real token usage) on macOS.
- **Validation:** ruff clean; full GTK-hidden suite 1,891 passed / 90 skipped;
  native driver + signal-contract tests passed; new `test_muse_env.py` and
  `test_muse_driver.py` cover catalog parsing, fail-closed auth, tool
  normalization, agent lifecycle, and approval decisions.
- **Release:** 0.102.0 prepared for GitHub review and tag-driven publication.
- **Known gaps:** GTK visuals not exercised on Ubuntu from this host; Linux
  `muse` binary availability for apt users is detect-only (install guidance
  shown when missing); OpenRouter high-context and broader Settings work from
  the same review remain follow-up releases.

## 2026-10-12 — gekleos — Google native accounting and lifecycle repair

- **Branch:** `codex/google-native-integration`
- **What changed:** retain native Google input-step identity across acceptance
  and completion receipts; normalize token counters for the durable Work store;
  promote direct and queued messages only after native acceptance; preserve a
  second startup submission as a draft; restore the common activity clock and
  effective execution properties; suppress expected intentional-stop errors.
- **Evidence:** a real window reproduced the missing accepted-turn identifier
  and unsupported usage-field failures, plus a duplicate startup process. The
  repaired window completed Flash chat/continuity/resume and Pro file-edit,
  command-validation and queued-follow-up checks using the native subscription
  CLI. The changed file passed an independent Python check.
- **Validation:** 3,366 native GTK tests passed, including regressions using
  the real Work store and window accounting adapters. Ruff, compileall,
  whitespace and source secret scanning passed. Native Google regressions now
  run under Xvfb in the required CI check.
- **Release:** 0.101.5 prepared for GitHub review and tag-driven publication.
- **Status file updated:** separate private operating record tracks source,
  installation and running-app activation.

## 2026-10-10 — gekleos — buffer startup prompts in Google CLI driver

- **Branch:** `antigravity/buffer-google-startup-prompt`
- **What changed:** buffer user prompts submitted while the native Google CLI initializes, dispatching them automatically upon native init verification and properly releasing buffered attempts on early aborts.
- **Validation:** focused unit tests passed in `test_gemini_driver.py` and `test_execution_settings_window.py`; full test suite on the Linux workstation; Ruff, compileall, whitespace and version agreement clean.
- **Release:** 0.101.4 prepared for the pull request and tag-driven release.
- **Next step:** submit pull request on GitHub and verify CI.
- **Status file updated:** separate operating record tracks rollout.

## 2026-10-10 — gekleos — recognize Google provider in session manager

- **Branch:** `antigravity/fix-google-session-identity`
- **What changed:** recognized `google` provider in `_driver_provider`, `_adopt_session_provider`, and `_on_session_started`, preventing native Google sessions from being rejected as unknown provider identities; updated assistant and transcript labels; avoided tool snapshot clobbering.
- **Validation:** focused unit tests passed in `test_execution_settings_window.py`; 3,356 tests passed on the Linux workstation; Ruff, compileall, whitespace and version agreement clean.
- **Release:** 0.101.3 prepared for the pull request and tag-driven release.
- **Next step:** submit pull request on GitHub and verify CI.
- **Status file updated:** separate operating record tracks rollout.

## 2026-10-10 — gekleos — Google model effort grouping and permissions integration

- **Branch:** `antigravity/google-effort-and-permissions`
- **What changed:** Google model discovery groups reasoning variants into base models with selectable effort in the execution toolbar; full permission mode selection enabled for Google sessions with corresponding CLI flags.
- **Validation:** 3,354 tests passed on the Linux workstation; Ruff, compileall, and diff whitespace checks clean.
- **Release:** 0.101.2 prepared for the pull request and tag-driven release.
- **Next step:** submit pull request on GitHub and verify CI.
- **Status file updated:** separate operating record tracks rollout.

## 2026-10-10 — gekleos — Google subscription transport repair

- **Branch:** `fix/google-subscription-bridge`
- **What changed:** live Antigravity model discovery and account-quota checks, account-only routing, corrected native stream/session protocol, durable Work admission and receipts, transcript mirrors, and provider-specific headless permissions.
- **Validation:** authenticated two-turn continuity and process-group shutdown passed in an isolated scratch folder; focused protocol and failure-path tests passed. Full GTK release validation is recorded in the pull request.
- **Release:** 0.101.1 prepared for the pull request and tag-driven release.
- **Next step:** use an isolated worktree for bounded Google tasks and review proposed changes before merging.
- **Status file updated:** separate operating record tracks rollout.

## 2026-10-06 — gekleos — native CLI data presentation

- **Branch:** `fix/cli-data-presentation`
- **What changed:** Claude quota percentages/current labels and native tool progress; bucket-scoped Codex quotas, recovery/window removal and actionable hook notices; current protocol manifest and a documented integration audit.
- **Validation:** 3,250 GTK tests passed; 1,841 passed / 88 skipped with GTK hidden; Ruff, compileall, whitespace and secret scanning passed.
- **Release:** 0.100.0 prepared for the GitHub pull request and tag-driven release; existing installations were not changed.
- **Next step:** review the source changes and remaining integration work in `docs/CLI-DATA-AUDIT-20261006.md`.
- **Status file updated:** yes, in the separate operating record.
