# Market gaps: what browser-agent closes, with the evidence

On 2026-12-01 the brief was to close the gaps users report that no browser agent on the market serves well, and to let
people run browser-agent with the AI tools they already have. The research behind each item is in the project notes
"Market gaps for the seven agents" (browser_agent.md and bring_your_own_ai_tool.md); the sources are linked here.

## Closed

### 1. A browser MCP server that is a security boundary

**The gap.** Browser automation has moved into coding agents that drive a browser through MCP. The two most used servers
say they are not a boundary: Playwright MCP's `--allowed-origins` ["does not serve as a security boundary and does not
affect redirects"](https://github.com/microsoft/playwright-mcp) and its `--secrets` "is a convenience and not a security
feature"; Chrome DevTools MCP ["exposes content of the browser instance to the MCP
clients"](https://github.com/ChromeDevTools/chrome-devtools-mcp). Users say so too: "[You're literally one prompt injection
away from someone having unlimited access to all of your everything](https://news.ycombinator.com/item?id=47391106)", and
a corporate adopter: "[Any possibility of automatic/unintentional access to unknown/malicious content can be a reason for
preventing adoption](https://github.com/ChromeDevTools/chrome-devtools-mcp/issues/239)". Codex's own CLI cannot use the
Codex browser extension ([openai/codex#26820](https://github.com/openai/codex/issues/26820)), and Playwright MCP has no
action budget ([#1299](https://github.com/microsoft/playwright-mcp/issues/1299), "The agent opens 1000 Tabs").

**What browser-agent does now.** `browser-agent-mcp` (stdio, any MCP client) and a Claude Code plugin. The client's model
chooses the actions; the server enforces the task's envelope with the same gate as the console's runs, refuses every site
off the list at network level (redirects included), never reaches the cloud metadata service and reaches private networks
only when the person allows it (checked on the address of every connection, so DNS rebinding reaches nothing), marks page
text as untrusted, stops with a hand-off at logins, bot checks, payments and irreversible actions, and returns the
checker's verdict on `finish`. The person confirms each envelope (an MCP elicitation) unless they configured a site list.
At most two tasks are open and each has 60 actions.

**Proof.** [`tests/test_mcp.py`](../tests/test_mcp.py): through the SDK's in-memory client against the demo sites, a
download checked by its bytes, a claim without evidence called a wrong completion, refused values and sites, an
irreversible button handed off, a login taken over and resumed, redirects to another site and to `169.254.169.254`
refused (the proxy never connected to either), a name resolving to the metadata address refused by the proxy, the
envelope confirmation on both protocol generations (2026-07-28 and the handshake era), and the server over stdio.

**Still open.** It is not measured with a real client model; the closest analogue found
([relaywright](https://github.com/JiangnanZhang-2006/relaywright)) is as untested in the field. Cursor's configuration
could not be checked against Cursor's own documentation (it redirects to Grok Build). Streamable HTTP is not offered:
stdio only, which keeps the server on the person's machine.

## Not closed yet

- A tamper-evident run record.
- Verified recipes: record once, replay with no model, checked every time.
- Exact approvals inside a run.
- Your own model endpoint, and redaction of page values outside the envelope.
- Schedules that notify a person at a stop.
