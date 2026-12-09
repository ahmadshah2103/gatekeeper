# Approval spike results

Phase 0 unit P0-2 asked one question. Can a tool refuse to act until the person approves the exact payload in the app?

## Result in Claude Code 2.1.318

| Case | How it was run | Result |
|---|---|---|
| Accept with the box ticked | `tests/test_server.py`, three transports | `ok: true` |
| Accept with the box clear, decline, cancel | same | refusal with `not_confirmed`, `declined`, `cancelled` |
| Client that cannot elicit | same | refusal with `no_elicitation` |
| Headless `claude -p`, tool named in `--allowedTools` | live, plugin loaded with `--plugin-dir` | the tool never ran: "MCPTool requires permission" |
| Interactive session | not run | needs a person at the prompt |

The three transports are the 2026-07-28 protocol in process, the 2025-11-25 protocol in process, and the real server over stdio.

`_meta["anthropic/requiresUserInteraction"]` forces a permission prompt even when `--allowedTools` names the tool. Headless mode denies that prompt, so headless can never approve. That is the safe default for CI mode.

## What changed in the design

- The MCP Python SDK is at 2.x. Protocol 2026-07-28 has no server-to-client request channel. A tool that needs input returns `InputRequiredResult`, and the client retries with the answers. Older clients still get a standalone `elicitation/create` request. The SDK's `Resolve(...)` plus `Elicit(...)` handles both, so `post_review` must use that API, not `ctx.elicit`.
- On 2026-07-28 the answer comes back inside `request_state`, which the client returns to the server. The server seals that state with `RequestStateSecurity.ephemeral()`, so a client cannot forge an approval. The key lives only in the server process, which fits one stdio server per session.

## Still open

1. Interactive Claude Code: run the steps below and record what the dialog shows.
2. Cursor: `cursor-agent` is installed but not logged in. Its `mcp list` reads only `mcp.json` files, so plugin servers are checked only inside an agent session.

## Manual check, interactive Claude Code

1. Run `claude --plugin-dir <repo root>` in any empty folder.
2. Ask: "Call approve_probe with payload hello."
3. Allow the permission prompt.
4. In the elicitation dialog, tick approve and submit. Expected: `ok: true` and the payload's sha256.
5. Repeat and choose decline. Expected: refusal `declined`.

## Manual check, Cursor

1. Run `cursor-agent login`.
2. Run `cursor-agent --plugin-dir <repo root>` and repeat steps 2 to 5.
