<p align="center">
  <img src="data/icons/dev.norvi.Helios.png" alt="Helios icon" width="96">
</p>

<h1 align="center">Helios</h1>

<p align="center">
  <strong>A native desktop for AI coding agents.</strong><br>
  A native GUI for Claude Code, OpenAI Codex, Google Antigravity, Muse Code, Kimi Code and OpenRouter on Linux, macOS and Windows, built with GTK4/libadwaita.
</p>

<p align="center">
  <a href="https://norvitech.com"><img alt="NorviTech Suite" src="https://img.shields.io/badge/NorviTech-Suite-FD8024.svg"></a>
  <a href="https://github.com/spencernorton/helios/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/spencernorton/helios/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/spencernorton/helios/releases"><img alt="Latest release" src="https://img.shields.io/github/v/tag/spencernorton/helios?label=release&sort=semver"></a>
  <a href="https://norvitech.com/#install"><img alt="APT repository" src="https://img.shields.io/badge/apt-Ubuntu%2026.04-e95420.svg?logo=ubuntu&logoColor=white"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-blue.svg"></a>
  <a href="https://buy.stripe.com/8x26oH2U44f65TRe574wM04"><img alt="Donate" src="https://img.shields.io/badge/donate-Stripe-635bff.svg?logo=stripe&logoColor=white"></a>
</p>

<p align="center">
  <a href="https://norvitech.com/helios/">Helios on NorviTech</a> ·
  <a href="https://norvitech.com/helios/install/">Install Helios</a> ·
  <a href="https://norvitech.com/helios/docs/">Helios user guide</a>
</p>

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/demos/browser-preview-poster-7b5f9e81b75a.png"><img src="docs/demos/browser-preview-09c48384e3ae.gif" alt="Preview a local app and attach its screenshot to the chat." width="900"></picture></p>

<p align="center"><sub>Real app actions in a fictional project; provider replies are staged. <a href="https://www.youtube.com/watch?v=rnsyTwf7WOc">Watch the full narrated tour</a> · <a href="https://norvitech.com/helios/features/">Explore the GIF demos</a></sub></p>

Helios is a free, open-source desktop app for developers who use coding
agents. Run Claude Code, OpenAI Codex, Google Antigravity, Muse Code, Kimi
Code and OpenRouter from one native GTK4/libadwaita window, with your
projects, conversations and review tools together. Each provider keeps its
own runtime and account; the controls reflect what that provider supports.

## What it does

**Keep the work in view.** Browse project conversations, follow streaming
answers and tool results, and see which sessions are working or waiting for
you. When another local Helios process owns a turn, follow its progress and
keep a draft here until sending is available again.
Pick a model, reasoning effort and permission mode beside the composer;
available choices come from the connected provider.

**Preview and run beside the conversation.** Open local reports and dev
servers in the browser pane, or use the tabbed terminal in the chat's folder.
Supported agents can read, screenshot and interact with browser pages under
per-site consent; Google sessions use their CLI's browser tools.

**Review the changes before they land.** Inspect diffs, stage individual
hunks, send review comments back to the agent, commit, push and open a pull
request. Start a chat in an optional Git worktree to keep its file changes
separate from your main checkout.

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/demos/git-review-poster-3bd98881e56b.png"><img src="docs/demos/git-review-3a2348523f66.gif" alt="Inspect the actual diff, then stage and unstage a Git hunk." width="900"></picture></p>

**Go back or try another direction.** Rewind restores files from a
checkpoint taken before a message in a Git repository; ignored files and
external effects are outside its coverage. Fork a Claude conversation from a
message, or use native conversation forks where GPT and Kimi advertise them.

**Give a session a goal.** Keep your objective and acceptance checklist
beside the agent's execution plan. Read context and usage where the provider
reports them; metered Claude and GPT sessions and OpenRouter have distinct
spend controls, described in the [user guide](docs/user-guide.md#budgets).

**Use the shortcuts you already know.** Type `/` for agent commands and,
in Claude chats, discovered commands and skills; open the command palette
with `Ctrl+Shift+P` (`⇧⌘P` on a Mac). Helios follows your desktop's light/dark theme and accent
colour, with an optional translucent sidebar.

<details>
<summary>More app demos: conversations and file references</summary>

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/demos/sessions-poster-bebfc3023add.png"><img src="docs/demos/sessions-5aa9f3376005.gif" alt="Switch between project conversations without losing the workspace." width="900"></picture></p>

<p align="center"><picture><source media="(prefers-reduced-motion: reduce)" srcset="docs/demos/composer-poster-79c59746b2bd.png"><img src="docs/demos/composer-5064c50cc15b.gif" alt="Draft a prompt and add a project-file reference." width="900"></picture></p>

</details>

## Install

### Ubuntu 26.04 — latest release package

Download the `.deb` and `SHA256SUMS.txt` from the
[latest GitHub release](https://github.com/spencernorton/helios/releases/latest).
The [quickstart](docs/quickstart.md#1-install-helios) shows how to verify the
package, install it with APT and start your first chat. Packages are built
and tested on Ubuntu 26.04. The APT service currently supports amd64. Other
distributions and architectures can use the source route.

### macOS 15 or later (Apple silicon)

Download `Helios-VERSION-arm64.dmg` from the
[latest GitHub release](https://github.com/spencernorton/helios/releases/latest),
open it and drag Helios to Applications. It is signed and notarized by Apple.

### Windows 11

Download `Helios-VERSION-x64-setup.exe` from the
[latest GitHub release](https://github.com/spencernorton/helios/releases/latest)
and run it. It installs for your account only and needs no administrator. It is
not signed, so Windows asks first: choose *More info*, then *Run anyway*.

On both systems Helios says when a new version is out. Install it over the old
one; settings and conversations stay. The [user guide](docs/user-guide.md#macos-and-windows) lists
what differs from Linux.

### Other distributions — run from source

Requirements: Python 3.11+, GTK 4.10+, libadwaita 1.5+, GtkSourceView 5 and
PyGObject with cairo integration. WebKitGTK 6.0 provides the browser pane;
VTE 3.91 provides the terminal. On Debian/Ubuntu:

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtksource-5 libgtksourceview-5-0 gir1.2-webkit-6.0 gir1.2-vte-3.91 gir1.2-xdp-1.0 gir1.2-xdpgtk4-1.0 git python3-pil
git clone https://github.com/spencernorton/helios.git
cd helios
./scripts/helios
./scripts/install-desktop.sh     # optional: app-grid entry and icon
```

Install equivalent system packages on other distributions. Pillow is needed
by the desktop-entry installer; desktop portal support enables screenshots.
Check `python3 --version` before launching: the source launcher does not
check the Python version.

### Ubuntu 26.04 — stable APT updates

```bash
curl -fsSL https://apt.norvitech.com/setup.sh | sudo sh
sudo apt install helios
```

The setup script installs the archive keyring and configures **stable** APT
updates. Stable can lag behind GitHub releases. Use `apt-cache policy helios`
to see which versions your configured channels offer. The six-provider and
workspace features on this page describe the latest release. Installing its
package does not subscribe you to candidate updates. See
[installation and update choices](https://norvitech.com/helios/install/).

### Sign in and start a chat

Install only the providers you want. Helios does not bundle their CLIs.
Settings → **Accounts** opens their sign-in flows; Settings → **Providers**
checks model discovery and accepts supported API keys.

| Provider | Runtime and sign-in |
|---|---|
| Claude Code | Install `claude`; sign in with `claude auth login --claudeai` for a Claude account, or use the CLI's supported API setup. |
| OpenAI Codex / GPT | Install `codex`; run `codex login` for ChatGPT. An API key can be entered in Settings → Providers and is stored by Codex. |
| Google / Gemini | Install Antigravity CLI (`agy`), open `agy` and complete Google-account sign-in. [Google setup](docs/google-subscription.md). |
| Muse Code | Install `muse`; run `muse login` for a Meta account, or enter a Meta API key in Settings → Providers. |
| Kimi Code | Install Kimi Code 2.3.2+; run `kimi login` for membership sign-in. [Kimi setup](docs/kimi-subscription.md). |
| OpenRouter | Enter an OpenRouter API key in Settings → Providers; Helios supplies its own agent loop. |

For your first chat, press `Ctrl+Shift+N`, choose a project folder, select a
model and send with `Ctrl+Enter`. New chats otherwise fall back to the most
recent project or your home folder; home-folder chats are read-only. Google
sessions require a project folder. Permission labels and capabilities vary
by provider.

## Documentation

- [Complete user guide](https://norvitech.com/helios/docs/) — searchable setup instructions for every provider, everyday workflows, workspace tools, backups and troubleshooting.
- [Quickstart](docs/quickstart.md) — install, sign in and finish your first task.
- [User guide](docs/user-guide.md) — sessions, permissions, goals, usage, browser, terminal, changes and shortcuts.
- [Google account setup](docs/google-subscription.md) — Antigravity sign-in and provider limits.
- [Kimi membership setup](docs/kimi-subscription.md) — native ACP sign-in, models and supported features.
- [Agent setup](docs/agent-setup.md) — install, configure and verify from a shell; [llms.txt](llms.txt) indexes the docs.
- [Feature walkthrough](https://norvitech.com/helios/features/) and [provider guide](https://norvitech.com/helios/providers/) — the current workbench and its integrations.
- [Narrated demos](https://norvitech.com/helios/demos/) — watch the app with captions and readable transcripts.
- [Changelog](CHANGELOG.md) — changes by release.

## Where your data lives

| Path | Purpose |
|---|---|
| `~/.claude/projects/<encoded-cwd>/*.jsonl` | Claude transcripts and Helios display mirrors for other providers; native provider stores remain authoritative for their own context |
| `~/.claude/projects/<encoded-cwd>/memory/` | Notes edited in the Claude memory pane, with atomic saves and backups |
| `~/.helios/` | UI settings, Work ledger, goals, logs, permissions, checkpoints and other application state |
| `~/.helios/openrouter.key` | Optional OpenRouter key, mode 0600 |
| `~/.helios/browser/` | The embedded browser's separate profile, including its cookies and sign-ins |
| `~/.helios/media/` | Saved pasted images, browser snapshots and displayed media |
| `~/.helios/backups/` | Rotating memory-editor backups |
| `~/.helios/session-archive/` | Conversations moved out of the sidebar after inactivity |

`HELIOS_STATE_DIR` relocates only part of the state; use a separate `HOME`
for a fully isolated trial. Helios sends no telemetry; prompts, selected
context and tool results go to your chosen providers, whose data-use
settings apply. The Mac and Windows apps ask GitHub for the latest version
number when they start, at most once a day; *Settings → Behavior → Say when a new
version is out* turns that off. The Debian package, the Snap and a run from
source never ask. See [SECURITY.md](SECURITY.md) for the trust model.

## Contributing and support

- Questions, bugs and ideas: [Issues](https://github.com/spencernorton/helios/issues/new/choose) and [Discussions](https://github.com/spencernorton/helios/discussions).
- Security reports: [private vulnerability reporting](https://github.com/spencernorton/helios/security/advisories/new). There is no e-mail address; that is deliberate. Read [SECURITY.md](SECURITY.md).
- Read [CONTRIBUTING.md](CONTRIBUTING.md) before proposing a change. Pull requests are reviewed and squash-merged here; accepted changes ship in a tagged release.
- If Helios helps you, [support its development](https://buy.stripe.com/8x26oH2U44f65TRe574wM04).

## Development

CI checks the backend on Python 3.11 and 3.13, then the complete native suite
and an installed Debian package on Ubuntu 26.04. For the backend lane:

```bash
mkdir -p /tmp/helios-nogtk
printf 'raise ModuleNotFoundError("gtk hidden")\n' > /tmp/helios-nogtk/gi.py
PYTHONPATH=/tmp/helios-nogtk python3 -m pytest -p no:cacheprovider
```

For native tests, install the source dependencies plus `python3-pytest xvfb
xauth dbus` and run:

```bash
GSK_RENDERER=cairo dbus-run-session -- xvfb-run -a python3 -m pytest -p no:cacheprovider
```

The test fixtures isolate their state. For a manual application trial use
`HOME="$(mktemp -d)" ./scripts/helios`. Follow
[CONTRIBUTING.md](CONTRIBUTING.md) for full setup and the installed-package
acceptance check. Lint with the version CI pins:

```bash
ruff check .                    # ruff 0.15.20
```

Build the Debian package on Linux with `scripts/build.sh [outdir]`; it needs
`build-essential debhelper dh-python pybuild-plugin-pyproject python3-all
python3-pil python3-setuptools`, and runs `lintian` when available.

## Licence

[MIT](LICENSE) © Spencer Norton

On macOS and Windows, Helios shows icons from [Yaru](https://github.com/ubuntu/yaru)
© Sam Hewitt and contributors, under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

---

<p align="center">
  <a href="https://norvitech.com"><img alt="Part of the NorviTech Suite — open-source apps for the Linux desktop and the self-hosted stack" src="https://norvitech.com/assets/banner.svg" width="640"></a>
</p>

<p align="center">
  <a href="https://github.com/spencernorton/helios">Helios</a> ·
  <a href="https://github.com/spencernorton/apsis-messenger">Apsis Messenger</a> ·
  <a href="https://github.com/spencernorton/mailbox">Mailbox</a> ·
  <a href="https://github.com/spencernorton/DH-Waypoint">DH-Waypoint</a> ·
  <a href="https://github.com/spencernorton/armiger">Armiger</a> ·
  <a href="https://github.com/spencernorton/arrmes">Arrmes</a> ·
  <a href="https://github.com/spencernorton/endexis">Endexis</a> ·
  <a href="https://github.com/spencernorton/xnote">XNote</a> ·
  <a href="https://github.com/spencernorton/xnote-placement">XNote Placement</a> ·
  <a href="https://github.com/spencernorton/snipsnap">SnipSnap</a> ·
  <a href="https://github.com/spencernorton/conductor">Conductor</a> ·
  <a href="https://github.com/spencernorton/norvi-os">NorviOS</a> ·
  <a href="https://github.com/spencernorton/indigo">Indigo</a> ·
  <a href="https://github.com/spencernorton/roadtrack">Road Track</a> ·
  <a href="https://github.com/spencernorton/nighthawk-omada-shim">Nighthawk Omada Shim</a> ·
  <a href="https://github.com/spencernorton/netgear-rs700s-firmware">Netgear RS700S Firmware</a> ·
  <a href="https://norvitech.com">norvitech.com</a>
</p>
