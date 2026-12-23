# Kimi Code membership in Helios

Helios connects to the official Kimi Code CLI over Agent Client Protocol (ACP). This is a native subscription integration: it does not use OpenRouter, a metered API-key fallback, or the Claude-compatible endpoint.

## Install and sign in

Install Kimi Code 2.3.2 or newer and make `kimi` available on `PATH`. Then run:

```bash
kimi login
kimi acp --help
```

Complete Kimi's device-code sign-in in the browser. Kimi owns and refreshes the credential; Helios never reads, copies, or stores it. `HELIOS_KIMI_BINARY` can select a specific executable for a local installation.

Open Helios **Settings → Accounts** to verify the membership or start sign-in/sign-out. **Settings → Providers → Kimi** performs a tool-free ACP handshake and displays the models available to the current account. The picker contains only models returned by that live check.

## What Helios forwards

- Kimi's live model and thinking-level choices, including changes while a session is idle.
- Ask, Auto, Bypass, Plan and Never ask through Helios's per-conversation permission controls. Bypass approves every tool request by itself and Never ask declines every one. Questions and plan reviews still reach you in both. HOME-directory safety restrictions still apply.
- Streaming answers and thinking, plans, tool calls and results, questions, and permission prompts. Tool approvals show the command, diff or arguments and what "Allow for this session" covers. Kimi decides what matches such an approval: it skips a leading `./`, is loose about quotes and backslashes, and ignores case in a file path. A command is always shown whole. Very long diffs and argument lists are cut with a note of how much is missing. For a sub-agent's request Kimi shares only a one-line summary, and the dialog says so. Kimi takes no comment with a refusal, so text typed under *What should Kimi do instead?* ends that turn and goes out as your next message. A question that Kimi asks in the background stays open after its turn. Helios sends a late answer as your next message, because Kimi would handle a direct one in a turn it does not report. The same happens to a message sent while Kimi deals with a background task that has just finished. Helios then says that no reply came. If Kimi asks something during that work, it gets your answer, but what it does next stays out of the chat.
- Plan reviews, in the same dialog as Claude's. Kimi cannot take a comment with its answer, so text typed under *What should change?* ends that turn and goes out as your next message. Approving or dropping a plan moves the chat from Plan to Ask, because Kimi itself leaves plan mode.
- `AskUserQuestion` offers the listed choices and the same free-form Other row as other providers. Kimi 2.3.2 cannot carry custom values in its ACP form, so Helios ends that turn and sends your answers as the next message. If Kimi asked in the background, its turn goes on and your answers follow it.
- Native first turns, follow-ups, exact session resume, head forks, `/compact`, cancellation, and queued messages.
- Native image blocks for supported image attachments and embedded text resources for explicit `@/absolute/path` references. Images retain the shared 5 MB limit; text resources must be UTF-8 and no larger than 1 MiB.
- Kimi-configured MCP servers, the reviewed Helios estate MCP selection, and the Helios browser MCP server. ACP stdio, HTTP, and SSE forwarding remains subject to the installed CLI's advertised capabilities.
- Durable Helios Work receipts and Claude-compatible display transcripts. Kimi's own session store remains authoritative for model context.
- Per-turn token/context usage when Kimi reports it.

The model catalog and thinking options are discovered from ACP rather than hardcoded. Available models, context windows, and quota depend on the membership and the installed CLI. ACP currently exposes no membership quota-window API, so Helios does not invent one or show estimated subscription spend.

## Protocol limits

Kimi ACP does not currently support audio prompts or `elicitation/complete`. Helios does not advertise those as available. Filesystem and terminal execution stay in the Kimi CLI, where its normal tool and approval policy applies; Helios does not claim ACP client-side filesystem or terminal capabilities. Individual subagent cancellation is not exposed by this integration.

Kimi's official protocol references:

- https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-acp.html
- https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-command.html

## Troubleshooting

- **Kimi Code CLI is not installed:** install `kimi`, or set `HELIOS_KIMI_BINARY` to its executable.
- **Sign-in required:** run `kimi login`, then refresh Settings → Providers.
- **No models available:** run `kimi doctor` and confirm the same account works with `kimi acp`. Helios fails closed rather than inserting fallback model IDs.
- **MCP servers missing:** check `~/.kimi-code/config.toml` and the Settings → Tools inventory. Reviewed estate forwarding requires the existing `~/.helios/estate-mcp.json` selection.
- **Stop or restart:** Helios resumes the same native Kimi session ID. A turn with uncertain delivery remains blocked for provider-backed recovery and is never replayed automatically.
