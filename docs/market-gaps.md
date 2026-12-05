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

### 2. A record of what the agent did that can be checked

**The gap.** OpenAI's extension: "[OpenAI doesn't store a separate complete record of your browser actions from the
extension](https://learn.chatgpt.com/docs/chrome-extension)". Claude in Chrome describes only
"[permission history](https://support.claude.com/en/articles/12902446-claude-in-chrome-permissions-guide)". browser-use's
co-founder, on removing step callbacks: enterprises have "[no supported place to put a policy, an approval or an audit
record](https://github.com/browser-use/browser-use/pull/6414)", "a gap we can own", and a reply there: "An app-level log
entry is self-attested". A vendor survey: 50% of organisations cannot produce a complete AI data-access audit record within
a day ([Kiteworks](https://www.kiteworks.com/cybersecurity-risk-management/ai-agent-approval-gap-survey/), vendor-run).

**What browser-agent does now.** Every run (console, `run`, `measure`, the MCP server) ends with `record.zip`: a SHA-256
hash chain of the run, every step (the gate's decision, refused sites, the page text the driver saw, the screenshot's
hash), the verdict (with the downloads' hashes) and a seal, signed with Ed25519 by a key made on first use and kept with the
user's data. `browser-agent verify` names any change and whose key signed. The console and the hosted version offer the
download; the MCP server's `finish` returns the record's path.

**Proof.** [`tests/test_record.py`](../tests/test_record.py): nine kinds of edit each fail verification (a step's result, the
verdict, a removed step, two steps swapped, the end cut off, a changed, missing or added file, the signature); a record
rewritten and signed again with another key verifies only as "unknown key"; the console and the hosted version serve it
to its owner only ([`tests/test_public.py`](../tests/test_public.py)). Measured on the task set ([`RESULTS.md`](../RESULTS.md#the-market-gap-features-2026-12-05)): all 18 stand-in runs end with a record that verifies.

**Still open.** The key is local, so the record proves the bundle has not changed since this machine's key signed it,
not that the machine was honest when it signed. An outside timestamp or transparency log would add that; it is not built.

### 3. Repeat a task that worked without paying a model again, and know when the replay broke

**The gap.** Asks to rerun without the model: browser-use [#763](https://github.com/browser-use/browser-use/issues/763)
("a dynamic caching system that runs the first time and then subsequent run partially faster by not making an llm call",
11 reactions) and [#943](https://github.com/browser-use/browser-use/issues/943) (10); Playwright MCP
[#123](https://github.com/microsoft/playwright-mcp/issues/123) (16); "[Every click cost a full model
turn](https://news.ycombinator.com/item?id=49838013)". The offers have catches: Stagehand's cache "has no effect" with a local
browser ([docs](https://docs.stagehand.dev/v4/best-practices/caching)) and falls back to full inference; Skyvern's
`ai_fallback` re-runs the agent ([docs](https://skyvern.com/docs/developers/features/code-caching)); workflow-use calls
itself "[very early development](https://github.com/browser-use/workflow-use)". Replays "can silently run a stale plan"
([AgentPatterns](https://agentpatterns.ai/tool-engineering/one-shot-record-deterministic-replay/)), and asserting the
outcome is asked for separately ([browser-use #3709](https://github.com/browser-use/browser-use/issues/3709)).

**What browser-agent does now.** A run the checker passed is saved as a signed recipe (CLI or MCP) and replayed with no
model, through the same gate, network guard and stops. Each step finds its element again by role, name and place; a changed
page stops the replay with a hand-off naming the step; and the checker tests the evidence after every replay. DESIGN.md's
"turned down recorded click scripts" decision is revised with the reason.

**Proof.** [`tests/test_recipe.py`](../tests/test_recipe.py): a replay passes; the same replay against a site whose Save now
only previews goes through every step and is called a wrong completion; with the button renamed it stops with a drift
hand-off and presses nothing; an edited recipe, or one signed on another machine, is refused; a stand-in run on the demo
portal becomes a recipe and drifts when the month's invoices move. [`tests/test_mcp.py`](../tests/test_mcp.py): save and
replay from the MCP server.
Measured on the task set (RESULTS.md, as above): 11 of the 18 stand-in runs become recipes (the other 7 ended in a refusal, a hand-off or the API
route) and all 11 replay with no model and pass the checker again on the same evidence.

**Still open.** No "replay decay" over time is measured (how often recipes break on real sites per month). A recipe repeats
the recorded values; it takes no parameters (another month, another invoice) yet. The console has no button for recipes;
they are the command line's and the MCP server's. `recipe run --demo` serves the demo sites on their usual ports, so it can replay only
a recipe saved from a console run or from `browser-agent run` made while those ports were free; any other is refused with a message that says so.

### 4. Approvals that say exactly what will be sent

**The gap.** "[Users approve 97% of permission prompts in Claude Code](https://claude.com/blog/auto-mode-default-in-claude-code)",
and human review "caught just 13.6% of dangerous commands" (Anthropic). The browser assistants ask per site or per action:
Claude in Chrome per action or per site ([Help](https://support.claude.com/en/articles/12902446-claude-in-chrome-permissions-guide)),
the ChatGPT extension per site ([docs](https://learn.chatgpt.com/docs/chrome-extension)), Gemini before tasks, forms and
purchases ([Help](https://support.google.com/chrome/answer/16821166)); none was found that shows the data about to be
submitted. Approval friction is its own complaint ([chrome-devtools-mcp #825](https://github.com/ChromeDevTools/chrome-devtools-mcp/issues/825),
34 reactions), and eBay requires "[human review](https://www.theregister.com/2026/01/22/ebay_updates_legalese_to_ban/)" of orders.

**What browser-agent does now.** It asks only before a change the envelope allows, and shows the exact request: site,
method, path and every field, with passwords, card fields, one-time codes and hidden tokens masked in the page. The network
guard lets only that request go, once; a page that changes it after approval is stopped. In the console and the hosted
version the same run waits with its browser open and goes on; over MCP it is an elicitation. Payments and irreversible
actions still always hand off.

**Proof.** [`tests/test_approvals.py`](../tests/test_approvals.py): the request with secrets masked and only it sent; a
script that changes a field after approval stopped with nothing sent; a decline sending nothing; the console run approved
and declined (the address saved or not); the MCP elicitation, decline, a client that cannot ask, and `--approvals envelope`.
[`tests/test_public.py`](../tests/test_public.py): a hosted visitor approves their own run's change and nobody else can.

**Still open.** Approval from a phone by a one-time link (for a run started elsewhere) is not built; the person answers in
the console or their MCP client. A JSON request made by a page's script is approved by site only, since its body is not
known in advance.

### 5. Your own model, and personal data kept from the model

**The gap.** Local-model support is a steady ask: browser-use [#2605](https://github.com/browser-use/browser-use/issues/2605)
(Ollama, 19 reactions), Stagehand [#1164](https://github.com/browserbase/stagehand/issues/1164), Skyvern
[#4350](https://github.com/Skyvern-AI/skyvern/issues/4350). Where it exists it comes with no added guardrails, though small
models "make up element IDs" ([Pickle](https://news.ycombinator.com/item?id=49260102)). Page data reaches the provider:
assistants [captured an SSN typed into a form](https://www.usenix.org/conference/usenixsecurity25/presentation/vekaria).

**What browser-agent does now.** The vendored agentllm (`244e241`) adds `local:<model>` for any OpenAI-compatible server
(Ollama by default): offered in the console, checked before a run ("No local model server at …"), reported as "local model,
no API cost", held to the same envelope and checker. Redaction (`BROWSER_AGENT_REDACT=1`, `--redact`) replaces emails,
phone, card and ID numbers and IBANs the task does not name before any model sees a page, the MCP client's included; the
stops and the checker read the real page. Both are self-hosted only; public mode drops the local settings.

**Proof.** [`tests/test_local.py`](../tests/test_local.py): a fake OpenAI-compatible server drives a demo task to a passing
verdict at no API cost, with the user's OpenAI key never sent to it; a missing server or model is said plainly; placeholders
in the page list, `look` and the record while the checker still passes on the real page; the MCP client sees placeholders;
public mode drops the local endpoint.

**Still open.** Vision: screenshots are not sent to any model, so a vision-capable local model's vision goes unused (agentllm
sends text only). Redaction does not recognise names, street addresses or free text. No local model was run for real: none is
installed on the build machine, by the rules of this round.

### 6. Runs on a schedule that tell a person when they need one

**The gap.** ChatGPT agent's daily, weekly and monthly tasks are
[gone with the product](https://help.openai.com/en/articles/11752874-chatgpt-agent); schedules survive in Comet's paid
tiers ([secondary](https://www.usecarly.com/blog/claude-in-chrome-vs-comet/)), [BrowserOS](https://docs.browseros.com/features/scheduled-tasks)
and Skyvern's cron ([PR #2561](https://github.com/Skyvern-AI/skyvern/pull/2561)). None found pairs a schedule with a
notification at a stop and an evidence check. An HN user runs browser automation "[as a daily cron job](https://news.ycombinator.com/item?id=47007950)"
in a container with VNC so "I can solve captchas myself as the agent runs".

**What browser-agent does now.** `browser-agent schedule add` runs a task or a recipe from the console every period,
through the same queue, envelope, guard and checker. A run that stops for a person or does not pass sends a notification
(ntfy, a Slack webhook or any POST URL) with what the person must do and a link to the run; at a login it waits 30 minutes
for them to take over or load the saved session. Self-hosted only.

**Proof.** [`tests/test_schedules.py`](../tests/test_schedules.py): a scheduled run stopping at a login notifies once, with the
link, and waits resumable; a scheduled recipe that passes sends nothing; a schedule whose task is gone says so; the command
line; the hosted version refuses to start the scheduler.

**Still open.** Schedules run only while `serve` runs (no system service is installed). A notification is sent per run, not as
a digest, and an approval asked by a scheduled run is answered in the console, not from the notification.

## Not closed yet

All six features of the 2026-12-01 brief are in, with what each leaves open listed above.
