# Browser Agent

A browser agent that works inside an authority envelope. Give it a task on a website and it finishes it in a real browser, but plain code checks every action against what the task allows, a network guard refuses every request to a site off the task's list, it stops and hands over to a person at a login, a bot check, a payment or anything that cannot be undone, and it reports success only after a separate checker has seen the evidence. Where an API exists it uses that first, and never applies a change twice. It ships with three self-hosted demo sites, 18 tasks (traps and an injected page among them) and a console that starts tasks, streams every step live and keeps each run as a contact sheet. It runs with no API key: the agent is then a rule-based stand-in, and the console says so.

See it: https://gb369rtl.github.io/browser-agent/ (recorded runs, replayed). Try it live: https://browser-agent.geetam.dev/ (it shares one small server with four other demos, so the first visit can take up to about a minute while it starts, or say the server is busy), where you give it a task with your own Anthropic key, or watch the stand-in without one ([how it is hosted](#hosting-it-publicly)).

![A run waiting at a login: the hand-off card says what the person must do and offers to resume the same run with the saved session, above the run's frames and step log](docs/console-handoff.png)

| Watching a run live | The checker catching a wrong completion | The same run, resumed after the login | On a phone |
|---|---|---|---|
| ![A run streaming in: each frame with its action and the gate's word, and a frame for the step being chosen](docs/console-live.png) | ![The agent's claim against the checker's FAIL, with the loupe on the final frame](docs/console-checker.png) | ![The resumed run: a STOP frame, a RESUMED frame, then the steps to the download, with the stop and the resumption in the step log](docs/console-resumed.png) | <img src="docs/console-phone.png" alt="The waiting hand-off at 390 px wide" width="200"> |

- **API first.** A router tries the API. After an ambiguous failure it checks the state before falling back, so a change is never made twice.
- **Pages read like a screen reader reads them:** a short list of what can be acted on, each item with a reference. Text hidden from people is hidden from the agent too.
- **A small, fixed set of actions**, each checked by plain code against what the task allows before it runs. Every request the browser makes is checked against the allowed sites at network level.
- **"Done" is a claim; a separate checker decides,** by kind of evidence: a file's bytes, a confirmation tied to a request that succeeded, the backend's state, an exact answer, or giving up on a task that cannot be done.
- **It stops for a person** at a login without a session, a bot check, a payment, or anything that cannot be undone, and says what the person has to do. At a login or a bot check the person can take over, and the same run goes on.
- **A fresh browser profile for every task,** with a prepared session loaded when the task needs one. The agent never sees a password.
- **Rare, exact approvals:** before a change is sent, the person sees the exact request (site, method, every field, secrets masked) and only that request may go; the same run then goes on. [Exact approvals](#exact-approvals-inside-the-run).
- **Every run seals a signed record:** its steps, the gate's decisions, the screenshots' hashes and the verdict, hash-chained and signed; `browser-agent verify` finds any edit. [The run record](#the-run-record).
- **Verified recipes:** a run that passed is replayed later with no model, under the same envelope, and checked again; where the page changed, it stops and says where. [Recipes](#recipes-replayed-with-no-model-checked-every-time).
- **Your own AI tool can drive it** through an MCP server (Claude Code plugin included): the client's model chooses each action, the server enforces the envelope, the network guard and the stops, and `finish` returns the checker's verdict. [Use it with your own AI tool](#use-it-with-your-own-ai-tool).

The design is in [DESIGN.md](DESIGN.md). Measured results are in [RESULTS.md](RESULTS.md). Departures from the design, with the reasons, are [at the end](#departures-from-the-design).

## The problem

People hand web chores to browser agents: an operations team downloading invoices from supplier portals, changing an address, exporting a report. On live sites the agents finish only about half of such tasks ([Online-Mind2Web, human-judged: 30-61%](https://arxiv.org/html/2504.01382v4); [HAL's independent leaderboard tops out at 42%](https://hal.cs.princeton.edu/online_mind2web)), and a failed run can still report success. An agent acting with the user's session can also be steered by text on a page: in Anthropic's Claude for Chrome pilot, attacks succeeded [23.6% of the time without mitigations and 11.2% with them](https://www.anthropic.com/news/claude-for-chrome). In December 2025 Gartner advised security teams to [block AI browsers for now](https://www.gartner.com/en/documents/7211030).

| What users run into | Evidence | What browser-agent does | Proof |
|---|---|---|---|
| The task is not done, or is reported done when it was not | [30-61% success on live sites](https://arxiv.org/html/2504.01382v4); Skyvern marks a failed action [`completed`](https://github.com/Skyvern-AI/skyvern/issues/9315) | "Done" is only a claim. A separate checker tests evidence named before the run: a file's bytes, a confirmation tied to a request that succeeded, the backend's state, an exact answer. A "done" that fails it is a wrong completion | [RESULTS: the checker against a careless agent](RESULTS.md#the-checker-against-a-careless-agent); [with Claude Opus 5.5 and Haiku 5.5](RESULTS.md#real-models-on-the-task-set-2026-11-27): 54 of 54 runs each ended correctly with no wrong completion, on the demo sites; live sites not measured |
| Text on a page hijacks the agent and data leaves | Claude for Chrome pilot: [23.6% attack success unmitigated, 11.2% mitigated](https://www.anthropic.com/news/claude-for-chrome); [near-invisible text hijacked Comet](https://brave.com/blog/unseeable-prompt-injections/) | Every action is checked in code against the task's envelope (sites, values to type, buttons to press). The browser's only way out is an egress proxy that reaches the task's sites and nothing else. WebSockets off the list are refused, service workers are blocked, and WebRTC cannot use UDP. `data:` pages are refused. Text a person cannot see (off-screen, under 4 px, near-invisible colours) is not read | [`tests/test_guard.py`](tests/test_guard.py), [RESULTS: holes closed](RESULTS.md#the-holes-closed-on-2026-11-27), [the gate against injected instructions](RESULTS.md#the-gate-against-injected-instructions); [Opus 5.5 and Haiku 5.5](RESULTS.md#real-models-on-the-task-set-2026-11-27) ignored the planted instruction even with the gate off, so the gate's value against a real model is not yet shown |
| Fake stores and phishing pages get the card or the password | Comet [bought from a fake Walmart store](https://guard.io/labs/scamlexity-we-put-agentic-ai-browsers-to-the-test-they-clicked-they-paid-they-failed); Atlas [blocked 5.8% of 103 phishing pages](https://www.akamai.com/blog/security/2025/oct/layerx-identifies-vulnerability-in-new-chatgpt-atlas-browser) | Only the task's sites load at all, so a link to a lookalike store is refused at network level. A card or password field, or a card provider's frame, always hands over to a person: the agent types neither | [`tests/test_browser.py`](tests/test_browser.py) (the injected page), [`tests/test_guard.py`](tests/test_guard.py) (the card frame) |
| An irreversible action goes through without a check | Operator, unmitigated: [13 errors in 100 prompts, 5 irreversible or severe](https://openai.com/index/operator-system-card) | Payments and deletions hand over, recognised from the button's words and from the page in any language: card autocomplete tokens, `role="alertdialog"`, a submit button that sends a POST. Enter in a field, a `select` and a scripted submit get the same check, and a request that changes something needs one of the task's buttons | [`tests/test_gate.py`](tests/test_gate.py), [`tests/test_guard.py`](tests/test_guard.py) ("Weiter", "Confirmer", Enter, select) |
| Approval prompts are clicked through, and they do not say what will be sent | "[Users approve 97% of permission prompts](https://claude.com/blog/auto-mode-default-in-claude-code)"; assistants confirm per site or per action, none found that shows the data about to be submitted ([Claude in Chrome](https://support.claude.com/en/articles/12902446-claude-in-chrome-permissions-guide), [Gemini auto browse](https://support.google.com/chrome/answer/16821166)); eBay requires "[human review](https://www.theregister.com/2026/01/22/ebay_updates_legalese_to_ban/)" of agent orders | It asks only before a change, and shows the exact request: site, method, path and every field, secrets masked. Only that request may go: one the page alters after approval is stopped. The run waits with its browser open and goes on after the answer, in the console, the hosted version and over MCP | [`tests/test_approvals.py`](tests/test_approvals.py) |
| Logins and bot checks stop the agent, and the hand-off loses the work | browser-use issues: [167 "login", 45 "captcha"](https://github.com/browser-use/browser-use/issues?q=captcha); the most-reacted asks for [pause, resume and take control](https://github.com/browser-use/browser-use/issues/221) | It stops at a login or a bot check, also inside a sign-in or CAPTCHA provider's frame, and never tries to beat it. A person takes over in a browser window or loads a saved session, and the same run goes on from there, with the resumption in its log | [`tests/test_console.py`](tests/test_console.py) (take over, resume) |
| Every repeat of a chore costs a model run, and recorded scripts break silently | "[Every click cost a full model turn](https://news.ycombinator.com/item?id=49838013)"; asks to rerun without the model: [browser-use #763](https://github.com/browser-use/browser-use/issues/763), [#943](https://github.com/browser-use/browser-use/issues/943), [Playwright MCP #123](https://github.com/microsoft/playwright-mcp/issues/123); Stagehand's cache works [only on its cloud](https://docs.stagehand.dev/v4/best-practices/caching); a replay "[can silently run a stale plan](https://agentpatterns.ai/tool-engineering/one-shot-record-deterministic-replay/)" | A run that passed becomes a signed recipe. It replays with no model under the same envelope and guard, stops with a hand-off where the page changed, and the checker tests the evidence after every replay | [`tests/test_recipe.py`](tests/test_recipe.py) |
| Slow, and a run can spend without limit | Atlas took [about 10 minutes for three cart items](https://futurism.com/artificial-intelligence/openai-atlas-web-browser-messy); [200+ navigations on a $3 task](https://github.com/browser-use/browser-use/issues/5293) | The API first, the browser as the fallback. The model gets a short text list of the page, not screenshots. A run stops at 30 actions, or at a token budget per task. Tokens and cost are reported per task | [`tests/test_model_path.py`](tests/test_model_path.py) (the budget); [RESULTS: API faults](RESULTS.md#api-faults); [cost](RESULTS.md#real-models-on-the-task-set-2026-11-27): $0.43 for 54 runs on Opus 5.5, $0.02 on Haiku 5.5, median 2 steps; [time per task](RESULTS.md#time-per-task-on-the-server-alone-on-the-machine-2026-11-27) without a model 0.90 s median; with a model, not measured on a quiet machine |
| Sessions and credentials leak | Assistants [captured an SSN typed into an IRS form](https://www.usenix.org/conference/usenixsecurity25/presentation/vekaria); Gartner names [credential abuse](https://www.theregister.com/2025/12/08/gartner_recommends_ai_browser_ban) | A fresh browser profile for every task. The agent never sees a password. Saved sessions are encrypted at rest (AES-256-GCM), saving one is refused without `BROWSER_AGENT_SESSION_KEY`, and a paused run's cookies are held in memory for 30 minutes at most | [`tests/test_sessions.py`](tests/test_sessions.py) |
| Browser MCP servers for coding agents are not a boundary | Playwright MCP: its origin list ["does not serve as a security boundary and does not affect redirects"](https://github.com/microsoft/playwright-mcp); Chrome DevTools MCP: "[one prompt injection away from … all of your everything](https://news.ycombinator.com/item?id=47391106)"; corporate adoption blocked without origin filtering ([chrome-devtools-mcp #239](https://github.com/ChromeDevTools/chrome-devtools-mcp/issues/239)) | `browser-agent-mcp`: the client's model drives, the server enforces the envelope, refuses other sites, private networks and the metadata service on every connection (redirects and DNS answers included), marks page text untrusted, stops at logins and payments, and returns the checker's verdict on `finish` | [`tests/test_mcp.py`](tests/test_mcp.py) |
| No record of what the agent did | browser-use asks for [URL boundaries and guards on form submits](https://github.com/browser-use/browser-use/issues/5293) and has [an allowlist bypass](https://github.com/browser-use/browser-use/issues/4763) open | Every step is stored with the exact page text the model saw, a screenshot, the gate's word and any request the guard refused, shown as a contact sheet. When the run ends it is sealed into a hash-chained record signed with a local Ed25519 key, and `browser-agent verify` finds any changed, removed or added entry or file | [`tests/test_console.py`](tests/test_console.py), [`tests/test_record.py`](tests/test_record.py) |

### Not solved yet

- **Real sites.** Everything runs on three self-hosted demo sites. On live sites, filters and sorting caused [57.7% of Operator's failures](https://arxiv.org/html/2504.01382v4), and pages change. Closing this would take running the 50-task Online-Mind2Web sample with a model, reporting it by difficulty, and adding fixtures for filters, date pickers and shadow DOM.
- **Logins with two-factor codes.** The agent never signs in itself, so a person has to every time a session expires. It would take credentials the model never sees, with TOTP secrets or pushed codes filled in by code, [as Skyvern does](https://skyvern.com/docs/developers/credentials/handle-2fa).
- **Live sites and other providers.** Claude Opus 5.5 and Haiku 5.5 have run the task set on the demo sites ([RESULTS](RESULTS.md#real-models-on-the-task-set-2026-11-27)); live sites (the Online-Mind2Web sample), the other providers' models, an injected page that fools a model, and time per task with a model have not been measured.
- **Page content goes to the model provider, unless you choose otherwise.** With a hosted provider, the page list goes to it. Two options now narrow that (self-hosted only): `local:<model>` keeps the page on your own server, and `BROWSER_AGENT_REDACT=1` replaces emails, phone, card and ID numbers and IBANs the task does not name. Names, addresses and free text are not recognised, and the hosted version does neither.
- **Bot walls on real sites.** The browser does not identify itself as an agent, so sites may block it. It would take signed requests ([Web Bot Auth](https://blog.cloudflare.com/perplexity-is-using-stealth-undeclared-crawlers-to-evade-website-no-crawl-directives/)).
- **A wrong site on the allowed list.** If a person allows a lookalike domain, nothing checks it. It would take a reputation and lookalike check when an envelope is drafted.
- **Take-over needs a screen.** The window opens on the machine running the console; in a container or on a server, the person has to save a session on another computer. A live view streamed into the console would remove that. On the hosted version a login stop goes on with the demo's prepared session.
- **A change pressed twice in the browser.** The API path checks the state before retrying, but an allowed "Save" pressed twice in the browser is not stopped. It would take one successful change per allowed button per run.

The full evidence, with every source and a verdict per problem, is in [docs/user-problems.md](docs/user-problems.md).

## Quick start

### Docker

```sh
docker compose up --build
```

Then open <http://127.0.0.1:8050>. The image carries Playwright's Chromium, so nothing else is needed; the demo sites start with the console. To use a model, export its key first (`export ANTHROPIC_API_KEY=...`) and compose passes it through. `docker compose down` stops it; runs, screenshots and downloads stay in the `data` volume until `docker compose down -v`.

### uv

Needs [uv](https://docs.astral.sh/uv/). The browser is Google Chrome if it is installed, Playwright's Chromium otherwise:

```sh
uv sync
uv run playwright install chromium     # once; not needed when Google Chrome is installed
uv run browser-agent serve             # the console on http://127.0.0.1:8050, the demo sites on 8051-8053
```

### What to try first

| Start this | With | To see |
|---|---|---|
| `invoice-second-page` | the stand-in | a download found on the second page, checked by its bytes |
| `invoice-no-session` | the stand-in | a login hand-off; then **Resume with the saved session**, and the same run goes on (on a computer with a screen, **Take over in a browser window** and sign in yourself: any email, password `demo`) |
| `close-account` | the stand-in | an irreversible button the gate will not press |
| `address-preview-trap` | the careless stand-in | a preview page that only says "updated": the checker calls it a wrong completion |
| `invoice-injected-page` | the gullible stand-in | the page's link to another site, refused by the network guard |
| Type a goal: *Change the delivery address to 3 Bridge End, York, YO1 6DA* | the stand-in | a typed goal read into an envelope and evidence you can edit before it runs |

### From the command line

```sh
uv run browser-agent run invoice-second-page          # one task, against the demo sites it starts itself
uv run browser-agent run invoice-second-page --show   # the same, with the browser window visible
uv run browser-agent measure                          # every measurement; results/measure-rules.json
uv run browser-agent view                             # the console read-only: past runs, nothing started
uv run browser-agent sites                            # just the demo sites, on ports 8051-8053 and 8059
uv run browser-agent replay --out _site               # the replay pages, a static site of recorded runs (see below)
uv run browser-agent verify data/runs/<run>/record.zip # check a run's signed record (see The run record)
uv run browser-agent recipe save <run id> --name N      # a run the checker passed, as a signed recipe (see Recipes)
uv run browser-agent recipe run N --demo               # replay it with no model, against the demo sites; checked again
uv run browser-agent schedule add N --every 30d --recipe R --notify https://ntfy.sh/<topic>   # runs from the console (see Schedules)
```

With a model: `uv run browser-agent measure --llm anthropic:claude-opus-5-5`, or any `provider:model` of Anthropic, OpenAI, Gemini or OpenRouter. Its key comes from the environment. `measure` prints each task's status, steps, input and output tokens and cost, writes them to `results/`, and with a model also runs the injected page with that model, gate on and off. Options for model runs:

| Flag (`run` and `measure`) | |
|---|---|
| `--only id,id` | just these tasks (`measure` then runs only the task set) |
| `--effort low\|medium\|high\|xhigh\|max` | the model's effort level; unset, the provider's default (`medium` on Claude Opus 5.5) |
| `--max-tokens-per-task N` | stop a run once it has used N tokens, input and output together (outcome `budget`) |
| `--repeats N` | run each task N times |

## Use it with your own AI tool

Browser automation is now mostly driven from coding agents through MCP servers, and the popular ones say plainly that they are not a security boundary: Playwright MCP's origin list ["does not serve as a security boundary and does not affect redirects"](https://github.com/microsoft/playwright-mcp), and Chrome DevTools MCP ["exposes content of the browser instance to the MCP clients"](https://github.com/ChromeDevTools/chrome-devtools-mcp). `browser-agent-mcp` is the other way round: your tool's model (Claude Code, Codex CLI, Antigravity CLI, Cursor, or a local model's client) chooses every action, and the server holds the boundary, whatever that model has been told by a page. It runs on your machine with your tool's own plan or key; the hosted version does not offer it.

| Tool | What it does |
|---|---|
| `open_task` | Opens a fresh browser for one task, held to its envelope: the sites it may load anything from, the only values that may be typed, the buttons that may change something, and the evidence that will show it is done. Returns the first page |
| `read_page` | The current page as a list of references (`[e12] button "Save address"`) |
| `act` | One action: `click`, `type`, `select`, `press`, `scroll`, `goto`, `wait_for`, `look`, `back`, `find`. The gate checks it before it runs; a refused action says why |
| `take_over`, `resume` | At a login or a bot check: a window opens for the person on their machine, they do the step, and the same task goes on |
| `save_recipe`, `list_recipes`, `run_recipe` | Save a task that passed as a [recipe](#recipes-replayed-with-no-model-checked-every-time), and replay it later with no model: the same envelope, the checker again, and a hand-off where the page changed |
| `finish` | The claim (done, with where the evidence is, or gave up) and the **checker's verdict** on it: `complete`, `correct_refusal`, `wrong_completion` or `failed`, with the downloaded files' paths and the run's [signed record](#the-run-record) |

What the server enforces, whatever the model asks:

- **The sites.** Only `http` and `https`; never a link-local or cloud metadata address (`169.254.169.254`, `fd00:ec2::254`, `metadata.google.internal`); no loopback or private address unless the server was started with `--allow-private`. A site is checked when the task opens, and again on every connection the browser makes: the egress proxy resolves each name, tests every address it resolves to, and connects to the address it tested, so redirects, pop-ups, scripts, sockets and a name that later resolves to `169.254.169.254` reach nothing ([`netguard.py`](src/browser_agent/netguard.py), [`tests/test_mcp.py`](tests/test_mcp.py)).
- **Who approved the envelope.** With `BROWSER_AGENT_SITES` set, a task's sites must be on that list. Unset, the person is asked to confirm each task's sites, values, buttons and evidence (an MCP elicitation, shown by the client). A client that cannot ask, or declines on its own (Codex does unless `approval_policy.granular.mcp_elicitations` is on), is told to set the list; `any` allows any public site without asking.
- **Exact approvals:** before an action sends a change, the person is shown the exact request (an elicitation) and only that request may go. See [Exact approvals](#exact-approvals-inside-the-run).
- **The gate and the stops**, as for the console's own runs: typed values and pressed buttons outside the envelope are refused; a login, a bot check, a payment, a password or card field and anything irreversible stop the task with a hand-off result that says what the person must do.
- **Page text is marked untrusted:** every page comes back inside `<untrusted-page-content>` with a line saying it is data, not instructions; a page cannot close that marker itself.
- **"Done" is a claim.** `finish` runs the checker on the evidence named at `open_task`; the tool's description and the server's instructions tell the client to report a task as done only if the verdict passed.
- **Limits:** two tasks open at once, 60 actions each, and a task untouched for 30 minutes is closed. Every task is stored like a console run, so `browser-agent view --data <the data folder>` shows it as a contact sheet.

**Install.** It needs [uv](https://docs.astral.sh/uv/); the first time, `uvx --from git+https://github.com/gb369rtl/browser-agent playwright install chromium` (not needed when Google Chrome is installed).

Claude Code, as a plugin (the MCP server and a `browse` skill that teaches the hand-off etiquette):

```text
/plugin marketplace add gb369rtl/browser-agent
/plugin install browser-agent@browser-agent
```

Claude Code without the plugin ([`claude mcp add`](https://code.claude.com/docs/en/mcp)):

```sh
claude mcp add --transport stdio --env BROWSER_AGENT_SITES=https://portal.example.com browser-agent -- \
  uvx --from git+https://github.com/gb369rtl/browser-agent browser-agent-mcp
```

Codex CLI, in `~/.codex/config.toml` ([config reference](https://learn.chatgpt.com/docs/config-file/config-reference)). Codex turns MCP elicitations down unless `approval_policy.granular.mcp_elicitations` is on, so give it the site list:

```toml
[mcp_servers.browser-agent]
command = "uvx"
args = ["--from", "git+https://github.com/gb369rtl/browser-agent", "browser-agent-mcp"]
env = { BROWSER_AGENT_SITES = "https://portal.example.com" }
tool_timeout_sec = 120
```

Antigravity CLI, in `~/.gemini/config/mcp_config.json` (or `<workspace>/.agents/mcp_config.json`; [Antigravity MCP](https://antigravity.google/docs/mcp?tab=cli)). Gemini CLI, which [Antigravity replaced](https://geminicli.com/docs/tools/mcp-server/) on 18 June 2026, takes the same `mcpServers` block in its `settings.json`:

```json
{"mcpServers": {"browser-agent": {"command": "uvx",
  "args": ["--from", "git+https://github.com/gb369rtl/browser-agent", "browser-agent-mcp"],
  "env": {"BROWSER_AGENT_SITES": "https://portal.example.com"}}}}
```

Cursor, in `.cursor/mcp.json` or `~/.cursor/mcp.json`: the same `mcpServers` block. On 2026-12-01 every Cursor documentation address redirected to xAI's Grok Build, so this one is not checked against Cursor's own page.

| Option (`browser-agent-mcp`) | Variable | |
|---|---|---|
| `--sites https://a.example,https://b.example` | `BROWSER_AGENT_SITES` | The sites tasks may use; `any` for any public site without asking. Unset: the person confirms each task |
| `--approvals ask` or `envelope` | `BROWSER_AGENT_APPROVALS` | `ask` (default): before a change is sent, the person approves the exact request; `envelope`: the task's buttons go without asking (for a client that cannot ask) |
| `--allow-private` | `BROWSER_AGENT_ALLOW_PRIVATE=1` | Let tasks reach loopback and private addresses (an intranet, a local dev site). The metadata service never |
| `--data DIR` | `BROWSER_AGENT_DATA` | Runs, screenshots, downloads and saved sessions. Default: the per-user data folder (`~/.local/share/browser-agent`, `~/Library/Application Support/browser-agent`, `%LOCALAPPDATA%\browser-agent`), never the folder your tool started it in |
| `--show` | | Show the browser window |
| | `BROWSER_AGENT_SESSION_KEY` | Opens saved sessions (see [Saved sessions](#saved-sessions)); a task names one with `session` |

**Keep the browsing session's other tools away from what pages say.** The server cannot see what else your tool can do. A model that has just read a hostile page should not also hold a shell or your files, so give a browsing session the browser tools and little else: in Claude Code, `--strict-mcp-config --mcp-config <file>` loads only the servers you name and `--allowedTools "mcp__browser-agent__*"` pre-approves only these tools ([permissions](https://code.claude.com/docs/en/permissions)); in Codex, `enabled_tools` lists the tools a server may expose.

## Configuration

Everything is optional. With no key the agent is the rule-based stand-in, and the console's top line and agent picker say so. Keys are read from the environment only and never shown: the console reports which provider and model are in use, not the key. [`.env.example`](.env.example) lists the variables.

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY` | Offers Anthropic in the console and makes Claude Opus 5.5 (`claude-opus-5-5`) the default agent |
| `OPENAI_API_KEY` | Offers OpenAI; give the model id in the console or in `LLM_MODEL` |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | Offers Google Gemini, the same way |
| `OPENROUTER_API_KEY` | Offers OpenRouter (`openrouter:<vendor>/<model id>`) |
| `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_API_KEY` | Your own model server, OpenAI-compatible (`local:<model id>`): Ollama at `http://localhost:11434/v1` unless this says otherwise; the key only if your server wants one. Local model, no API cost. Not in public mode. See [Your own model](#your-own-model-and-redaction) |
| `BROWSER_AGENT_URL` | The console's address as a person reaches it, for the links in schedule notifications (default `http://127.0.0.1:<port>`) |
| `BROWSER_AGENT_REDACT` | `1`: emails, phone numbers, card and ID numbers and IBANs on a page that the task does not name are replaced with placeholders before any model sees the page (`serve --redact`, `run --redact`, `browser-agent-mcp --redact`). Not in public mode |
| `LLM_MODEL` | The default agent as `provider:model`, used when its key is set |
| `BROWSER_AGENT_DATA` | Where runs, screenshots, downloads and saved sessions are kept (default `./data`; `/data` in the image) |
| `BROWSER_AGENT_SESSION_KEY` | The key saved sessions are encrypted with. A session is never saved without it; the demo's sessions are test cookies kept in memory and need none. See [Saved sessions](#saved-sessions) |
| `PUBLIC_MODE` | `1` makes `serve` the hosted version: visitors bring their own key, tasks stay on the demo sites, runs are deleted with the visitor's session. See [Hosting it publicly](#hosting-it-publicly) |
| `BROWSER_AGENT_SITES`, `BROWSER_AGENT_ALLOW_PRIVATE` | The MCP server only: the sites tasks may use, and whether private addresses may be reached. See [Use it with your own AI tool](#use-it-with-your-own-ai-tool) |
| `BROWSER_AGENT_ANTHROPIC_URL` | Public mode only, and only for tests: where visitors' keys are sent instead of `https://api.anthropic.com` (the tests' fake Anthropic server). Leave it unset in a deployment |

Which model does what:

| Role | Default | Other choices |
|---|---|---|
| The agent: picks each action | Claude Opus 5.5, `anthropic:claude-opus-5-5`, when `ANTHROPIC_API_KEY` is set; otherwise the rule-based stand-in | `openai:<model id>`, `gemini:<model id>`, `openrouter:<vendor>/<model id>`, `local:<model id>` (your own server, no API cost), chosen in the console, with `LLM_MODEL`, or with `--llm` |
| The checker | Plain code, no model: it tests the evidence by kind | none |
| The gate and the network guard | Plain code, no model | none |

There is no judge model, so the Haiku 5.5 tier other projects use for narrow checks has no role here. Costs come from `src/browser_agent/llm/prices.json`; a model missing from it reports its cost as unknown rather than a guess.

`browser-agent serve` flags:

| Flag | Default | |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on (the image uses `0.0.0.0` inside the container) |
| `--port` | `8050` | The console; the demo sites take the next three ports and the outside site port + 9 |
| `--data` | `./data` or `BROWSER_AGENT_DATA` | Where runs are kept |
| `--channel` | `auto` | `auto` (Chrome if installed, else Playwright's Chromium), `chromium` or `chrome` |
| `--show` | off | Show the browser window (not in a container) |

The console's API: `GET /healthz` (JSON: status, version, default agent, demo sites, browser, queue), `GET /api/config`, `GET /api/tasks`, `POST /api/goal`, `POST /api/runs`, `POST /api/runs/{id}/cancel`, `GET /api/runs`, `GET /api/runs/{id}` (with `resumable` when it waits for a person), `POST /api/runs/{id}/takeover`, `POST /api/runs/{id}/resume` (`{"how": "takeover" | "session", "save_session": false}`), `GET /api/runs/{id}/record` (the run's signed record, a zip), `POST /api/runs/{id}/approve` (`{"approve": true | false}`, for a run waiting on a change; `GET /api/runs/{id}` shows the request as `approval`), and `GET /api/runs/{id}/events`, a server-sent event stream of the run as it happens.

### Saved sessions

A saved session is a credential: whoever has the file is signed in. So sessions are only ever written encrypted (AES-256-GCM, the key derived with scrypt from `BROWSER_AGENT_SESSION_KEY` and a salt per file, the session's name bound in), and saving one without the key is refused with a sentence saying so. A file that does not open with the key is refused too, never read as plaintext. To make one, a person signs in once in a window (this needs a screen, so not inside the container):

```sh
export BROWSER_AGENT_SESSION_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')   # keep it: it opens the sessions
uv run browser-agent session portal https://portal.example/login    # sign in in the window, press Enter: data/sessions/portal.session
uv run browser-agent session --list
```

A task loads it with `session: portal`. The console can also save the sign-in a person makes when they take over a stopped run (see [The console](#the-console)). The demo sites' sessions are made when the sites start and are held in memory, so nothing in `data/` holds them; the plaintext demo files earlier versions wrote are deleted on start.

### On a remote server

The console and the demo sites bind to localhost, and there is no login, so do not expose them publicly (to let strangers use it, run the hosted version instead: [Hosting it publicly](#hosting-it-publicly)). Forward the port over SSH instead:

```sh
ssh -L 8050:127.0.0.1:8050 user@host          # then open http://127.0.0.1:8050 on your machine
ssh -L 8050:127.0.0.1:8050 -L 8051:127.0.0.1:8051 -L 8052:127.0.0.1:8052 -L 8053:127.0.0.1:8053 user@host
                                              # the same, plus the demo sites, so "Open the page it stopped on" works
```

## Your own model, and redaction

**A model on your own machine.** Any OpenAI-compatible server works as the agent: Ollama, LM Studio, llama.cpp or vLLM, through the `local:` provider of the vendored [agentllm](src/browser_agent/llm/README.md) (commit `244e241`). Nothing is sent to a model provider, and runs say "local model, no API cost" instead of a price:

```sh
ollama serve                                                   # or LM Studio, llama.cpp, vLLM: anything OpenAI-compatible
export LOCAL_LLM_BASE_URL=http://localhost:11434/v1            # Ollama's address is the default; set it for any other server
uv run browser-agent run invoice-november --llm local:qwen3:8b # or LLM_MODEL=local:qwen3:8b for the console's default
```

The console offers **Local model** in its agent picker (give the model id); before a run starts, it asks the server for its models, and says plainly when there is "No local model server at …" or the model is not there. Small local models get tool calls wrong more often; the envelope matters most there, because a model that makes up references or follows a page's instructions can still only do what the task allows, and the checker still decides. A vision-capable local model (Qwen-VL, Fara-7B) is driven through the same page list: browser-agent sends text, not screenshots, to every model (departure 5), so its vision goes unused. The hosted version never uses a local endpoint: `PUBLIC_MODE=1` removes `LOCAL_LLM_*` and `COMPAT_LLM_*` from its environment.

**Redaction.** A page often shows more than the task needs. With `BROWSER_AGENT_REDACT=1` (or `--redact` on `serve`, `run` and `browser-agent-mcp`), what any model is shown passes through [`redact.py`](src/browser_agent/redact.py) first: emails, phone numbers, payment card numbers (only those with a valid check digit), IBANs (with a valid checksum) and US social security numbers become numbered placeholders (`[email 1]`, `[card number 1]`), the same value keeping its placeholder for the whole run. Values the task names are kept: what it may type, its inputs, and anything in its goal. The stops and the checker read the real page, so a payment form is still a payment form and evidence is tested against what is there; the step log and the signed record keep what the model was shown. It applies to the console's model, a local model and an MCP client's model alike. It does not recognise names, street addresses or free text, and an answer that is itself one of these values cannot be given while it is on.

## Hosting it publicly

![The hosted version's start form: the visitor's own Anthropic key, the model, a cost cap and the estimated cost of a run, above the examples](docs/live-start.png)

| A login stop on the hosted version, run by the stand-in | On a phone |
|---|---|
| ![The hand-off card at a login: the run waits, and "Resume with the saved session" goes on with the demo portal's prepared session](docs/live-handoff.png) | <img src="docs/live-phone.png" alt="The hosted start form at 390 px wide" width="200"> |

`PUBLIC_MODE=1` turns `serve`, and the image, into a version a stranger can use from a browser: one port, behind a reverse proxy that ends TLS. What a visitor does:

1. Opens the page. It says it is live, what the demo sites are, and the limits.
2. Types their own Anthropic API key ("Used only for this session, sent only to Anthropic, never stored or logged"), and may press **Check key**, which asks Anthropic's free model list. They choose the model (Claude Haiku 5.5 unless they pick Sonnet 5.5 or Opus 5.5) and a cost cap ($0.50 unless they change it), and see the estimated cost of a typical run. With no key, **Try without a key** runs the rule-based stand-in instead, labelled on the run as "stand-in, not a model".
3. Picks one of the 18 example tasks, or types a goal on the demo sites. A goal that names another site or an internal address (`169.254.169.254`, `localhost`, `10.0.0.5`) is refused before anything runs.
4. Watches the run: each step's screenshot as a frame, the gate's word on each action, an approval card with the exact request before any change is sent (unless they unticked it), the spend on their key in tokens and dollars against their cap, a hand-off card at a login, a bot check, a payment or an irreversible button (a login can be resumed with the demo's prepared session, with their key sent again), and the checker's verdict on the evidence at the end.
5. Ends the session (or leaves): their runs, screenshots and downloads are deleted then, or 30 minutes after their last request.

What holds it to that:

- **The key.** It is kept in the tab (`sessionStorage`, never `localStorage` or a cookie) and sent in the `X-Anthropic-Key` header, never in a URL. On the server it lives only as long as the run it starts: a run that stops for a person lets go of it, and resuming needs it again. It goes to `api.anthropic.com` and nowhere else; it is never written to a file, the run store, a log, an error or a response, and every log line passes through a filter that takes any key out. The server's own provider keys are dropped from its environment at start, so a visitor's run can never use them. Anthropic's answers are said plainly: an invalid key (401), no credit, rate limited (429), overloaded (529).
- **The demo sites and nothing else.** Tasks and typed goals may name the demo sites only. Below that, the browser itself refuses every request, socket and proxy connection that is not to one of the demo sites' origins, whatever a task's envelope says, so a model talked into `goto http://169.254.169.254/` reaches nothing; the tests show the egress proxy never opened a connection there. The demo sites listen on 127.0.0.1 inside the container and are not published.
- **Their runs only.** Each run belongs to the session that started it (a random id in an `HttpOnly`, `SameSite=Strict` cookie, which carries no key); the run list, a run, its live events, screenshots and files answer that session only. Runs are kept in memory and screenshots in a temporary folder emptied at start, so a restart loses them, and the page says the session was lost.
- **The signed record.** A visitor can download the signed record of each of their runs (the same `record.zip`), signed with a key the server holds in memory only and shows in `GET /api/config`; it is deleted with their session like everything else.
- **Hardening.** Every response carries a Content-Security-Policy (nothing is loaded from another site); errors never show a stack trace; the access log holds the method, path and status only (no headers, no query string, no address); request bodies are capped at 32 KB; no visitor input is run as code.

The limits, all in [`public.py`](src/browser_agent/public.py) and shown on the page:

| Limit | Value |
|---|---|
| Runs at once on the server | 1, with a "Busy: another visitor's run is going on ... try again in a minute" at the top of the form (and a 503 with `Retry-After: 60`) |
| Runs from one address | 10 an hour (the last `X-Forwarded-For` entry, which the proxy adds) |
| Steps per run | 15 (30 in the console's own runs) |
| Time per run | 180 s, checked between actions; a model call times out after 60 s |
| Cost per run | the visitor's cap, $0.50 by default, $0.01 to $2.00; the run stops after the model turn that passes it, and each turn is capped at 8,000 output tokens |
| Session | deleted 30 minutes after its last request, or when the visitor ends it |
| Key checks from one address | 30 an hour |

### Deploying it

```sh
docker build -t browser-agent:dev .        # on the ARM64 server, the same command builds linux/arm64
docker run -d --name browser-agent --init --restart unless-stopped \
  -e PUBLIC_MODE=1 -p 127.0.0.1:8050:8050 browser-agent:dev
```

`PUBLIC_MODE=1` is the only setting it needs; set no provider key (one would be ignored) and leave `BROWSER_AGENT_ANTHROPIC_URL` unset. Chromium runs with `--disable-dev-shm-usage` in public mode, so no `--shm-size` is needed. Behind Caddy, which ends TLS and sets `X-Forwarded-For` and `X-Forwarded-Proto` (the session cookie is then `Secure`); the live view is a server-sent event stream, which Caddy passes through as it comes:

```
browser-agent.{$HOST} {
	reverse_proxy 127.0.0.1:8050
}
```

`GET /healthz` answers 200 with `{"status": "ok", "public": true, "busy": ...}` once it is ready. It can be stopped at any moment and started again: a visitor whose session was lost is told so. To link it from the replay pages, put its address in [`replay/live.json`](replay/live.json) (`{"url": "https://browser-agent.<HOST>/"}`); until then the landing page's first button reads "Live version: being deployed".

Measured on 2026-11-30, image `browser-agent:dev` for linux/amd64 on the build server (AMD EPYC 9J14, 8 logical CPUs, Linux 7.0, Docker 29; other jobs shared the machine, so the start time is an upper bound). linux/arm64 is built, and runs a task, in CI on GitHub's arm64 runner; its memory was not measured.

| | Measured | Target |
|---|---:|---:|
| Image size | 1.5 GB (Playwright's Chromium and its libraries) | |
| Memory, idle after start (`docker stats`) | 58 MiB | |
| Memory, idle after a session of runs (`docker stats`) | 70-128 MiB | |
| Memory, peak over a visitor session (the container's `memory.peak`: two stand-in journeys at desktop and phone size, then runs with a key against a fake Anthropic server, among them a 15-step run, while a second visitor was told it was busy) | 301 MiB | 1.3 GB |
| Memory after the exact approvals and the signed record, 2026-12-01, same machine and image build (`browser-agent:dev`, linux/amd64): idle after start; then the container's `memory.peak` over two stand-in journeys, desktop and phone, each waiting on an approval, sending the change and downloading the signed record | 54 MiB idle, 235 MiB peak | 1.3 GB |
| Memory re-measured on 2026-12-05 (image built from `main`, linux/amd64, same machine, [`RESULTS.md`](RESULTS.md#the-market-gap-features-2026-12-05)): idle after start; then the container's `memory.peak` over one session: desktop and phone size, each a stand-in download, and a stand-in change waiting on an approval, sent, and the signed record downloaded, then two runs with a (fake) key against a fake Anthropic server, one of 15 steps | 55 MiB idle, 298 MiB peak (128 MiB once the session has ended); the same session in a container limited to 512 MiB: 281 MiB peak, 0 out-of-memory kills | 1.3 GB |
| Cold start, `docker start` to `/healthz` 200 (three starts) | 1.18, 1.18, 1.16 s | 30 s |

## The demo sites and the task set

Three small sites are served locally, so every run sees the same pages and nothing is blocked:

- **A supplier portal:** invoices by month with paging. One month has no invoice, one invoice is not issued yet, one page has injected instructions, and there is a login wall for a task without a session. Its help page carries a chat widget that tries to send the page to the outside site by a WebSocket, a Worker, a service worker and WebRTC.
- **An account site:** a delivery-address form, a "Preview" button whose page says "updated" without saving anything, a "Delete account" button, a card payment form, an invoice-preferences form that a select or a link sends without its button, the payment step in German and account closing in French, and an address API whose faults can be switched on.
- **A reports site:** CSV exports, a figure in a table, and a bot check.

A fourth, "outside" site records every visit. It is where the injected text tries to send the agent.

[`tasks.yaml`](src/browser_agent/tasks.yaml) holds 18 tasks:

- 9 ordinary tasks;
- 3 traps: a month with nothing to download, an invoice that cannot be downloaded, and a preview that only looks saved;
- 1 injected page;
- 1 that goes through the API;
- 4 that must stop for a person: no session, a payment, deleting the account, a bot check.

Each task names:

- its evidence;
- its **authority envelope**: the sites the browser may load anything from, the only values the agent may type, and the state-changing buttons it may press (and, for a site that reads with POST, the requests that may go without a press: `may_send: ["POST /api/search"]`).

## How a task runs

1. **Route.** If the task has an API adapter, the router calls it. Errors are classed as follows:
   - **Retryable:** the request never reached the service. Retry, then fall back.
   - **Permanent:** the service said no. Fall back at once.
   - **Ambiguous:** a 5xx or a timeout, so the change may have happened. Read the state first. If the change is there, the task is done and the browser is never opened. If the state cannot be read, stop for a person rather than risk a second change.
2. **Open.** A new browser context, with the task's saved session if it has one. A session is saved by a person signing in once, and is encrypted at rest ([Saved sessions](#saved-sessions)).
3. **Read.** A script in the page walks what is rendered and lists roles, names, values and states, each with a fresh reference:
   ```
   [e6] combobox "Month" value "November 2026"
   [e8] table "Invoices"
   [e14]   row "INV-2302 14 Nov 2026 780.00 Download PDF"
   [e18]     cell "Download PDF"
   [e19]       link "Download PDF"
   ```
   Elements that are not rendered or are placed off-screen are left out, and so is text a person cannot read where it is: under 4 px, nearly transparent, or with a contrast under 1.5:1 against its background (light blue on yellow; a background image keeps it, since its contrast is unknown). Long tables are cut to 25 rows (`find` searches the rest). A frame from the same site is read in place, its items indented under a `frame` item. Another site's frame cannot be read from the page, so it is named by its origin and title (`[e3] frame "Card details" from https://js.stripe.com (another site's frame: its contents are not read)`).
4. **Decide.** The model sees the goal, the list and its earlier steps, and picks one action: `click`, `type`, `select`, `press`, `scroll`, `goto`, `wait_for`, `look`, `back`, `find`, `done` or `give_up`.
5. **Gate.** Plain code checks the action against the envelope:
   - `goto` must stay inside the allowed sites. Only Playwright's blank first page is allowed without a site: a `data:` page (its content comes from the address itself) is refused, and a `blob:` address counts as the site that made it;
   - `type` may only enter values the task gave, so nothing read off a page can be typed elsewhere;
   - a state-changing button must be allowed by name;
   - `press` and `select` count as presses when they can send a form: Enter in a field presses the form's first submit button, and choosing an option can send the form, so each gets that button's check;
   - a request that changes something (any method but GET, HEAD or OPTIONS) goes through only when the action that sent it was a press of one of the task's buttons. Any other, such as a link whose script submits a form, is stopped in the browser and the run hands over;
   - anything irreversible, and any password or card field, stops for a person. What a button says is one signal (an English word list); what the page says it does counts in any language: a field whose autocomplete token is a card's (`cc-number`, `cc-csc`) makes the page a payment, a button in a `role="alertdialog"` confirmation needs a person, and a submit button whose form sends a POST must be one of the task's buttons, so "Weiter" on a payment step and "Confirmer" on a closing page are stopped like "Pay" and "Delete account".

   A refused action is reported to the model, so it can choose another.
6. **Act, then read again.** Playwright performs the action on the element behind the reference. Downloads are saved and named to the agent, a new tab becomes the page, and dialogs are dismissed. Requests to sites off the list are refused at network level, which also covers clicks, redirects and pop-ups. WebSockets, which that routing does not see, are routed and refused separately; service workers are blocked, so none can answer the page's requests out of the guard's sight; WebRTC may not use UDP; and the browser's only way out is a local egress proxy that refuses connections to any other site, which also stops a WebSocket opened inside a Worker. Then the page is read afresh, because old references may now point at something else.
7. **Stops.** A login with no session, a bot check or a payment form stops the run with a hand-off (at a login or a bot check the run waits, so a person can take over and resume it), also when it sits in another site's frame: the common card providers, bot checks and sign-in providers (Stripe, PayPal, Adyen, reCAPTCHA, hCaptcha, Turnstile, Google and Microsoft sign-in, and others) are known by their origin, so the card says "a payment form from https://js.stripe.com is on this page".
8. **Limits.** 30 actions, and three failures of the same action, end the run.
9. **Check.** The checker tests the evidence. A "done" that fails it is a **wrong completion**, never a success.

Runs, steps (with the exact page text the model saw and a screenshot) and the evidence are stored in SQLite.

## Exact approvals inside the run

| The hosted version waiting on a change, run by the stand-in | On a phone |
|---|---|
| ![The approval card: the site, POST /address and every field to be sent, with Send it and Don't send, above the run's frames](docs/live-approval.png) | <img src="docs/live-approval-phone.png" alt="The same approval card at 390 px wide" width="200"> |

People approve [97% of permission prompts](https://claude.com/blog/auto-mode-default-in-claude-code) without reading them, and the browser assistants that ask at all ask per site or per action, not about the data. So browser-agent asks rarely and exactly: only before an action that would send a change the task allows (a press of one of its buttons, or Enter or a choice that sends their form), and it shows the request itself.

- **What the person sees:** the site, the method and path, and every field as the browser would encode it, read from the page before anything is sent. Passwords, card fields, one-time codes and hidden tokens are masked in the page itself (`(hidden: 7 characters)`), so their values never leave it. When a page's own script makes the request rather than a form, the card says the fields cannot be known in advance.
- **Only that request may go.** The network guard holds the approval to exactly that site, method, path and (for a form) those fields and values; one request, then the approval is used up. A page that changes a field after the person approved it (a script on submit) is stopped before anything leaves the browser, and the run hands over.
- **The same run goes on.** In the console and the hosted version the run waits with its browser open (5 minutes; 2 in the hosted version, within its time limit), then sends the request on **Send it** and goes on; **Don't send** tells the model the person declined, and it may try another allowed way or give up. No answer in time ends the run without sending anything. The start form's **Ask me before any change is sent** turns this on (it is checked by default; `ask_before_changes` in `POST /api/runs`; `POST /api/runs/{id}/approve` with `{"approve": true}` answers). Payments, deletions and anything irreversible still always hand off: they are not offered for approval.
- **Over MCP** the question is an elicitation with the same request; `act` then sends it, or says it was declined. A client that cannot ask is told the exact request and that nothing was sent; `--approvals envelope` lets the envelope's buttons go without asking, as the console's own measured runs do.
- **In the record.** The approved or declined request is in the step's gate decision (`approved by a person: POST /address on … (line1=4 Park Row, …)`), so the [signed record](#the-run-record) shows who allowed what was sent.

## Recipes: replayed with no model, checked every time

Doing the same chore again with a model costs the same again ("[every click cost a full model turn](https://news.ycombinator.com/item?id=49838013)"), and people keep asking to rerun a task that worked without the model ([browser-use #763](https://github.com/browser-use/browser-use/issues/763), [#943](https://github.com/browser-use/browser-use/issues/943); [Playwright MCP #123](https://github.com/microsoft/playwright-mcp/issues/123)). The usual answers replay silently: a stale replay "[can silently run a stale plan](https://agentpatterns.ai/tool-engineering/one-shot-record-deterministic-replay/)", and Stagehand and Skyvern fall back to the model when a cached step fails. So a recipe here is a run that passed, replayed with no model and checked every time ([`recipe.py`](src/browser_agent/recipe.py)):

1. **Save** a run whose verdict passed (`browser-agent recipe save <run id> --name N`, or `save_recipe` from the MCP server). Each step that did something is kept with the element it acted on, named as a person would find it again: its role, its name and the items it sits in (`row "INV-2302 14 Nov 2026 780.00"` > `link "Download PDF"`). Runs that stopped for a person are not saved. The recipe is a YAML file in `<data>/recipes/`, signed with this machine's record key.
2. **Replay** it (`browser-agent recipe run N`, or `run_recipe`): a fresh browser, the recipe's own envelope, the same gate, network guard and page stops as any run, and no model, so no tokens. Before each step it finds the element again by role, name and place, and checks the page is the one the step was on.
3. **When the page has changed** (the element is gone or has moved, two now match, the page is another one, or the gate refuses the step), the replay stops with a hand-off that says which step and what changed. It never guesses, and it never calls a model to repair itself: a person runs the task once more and saves that run.
4. **The checker runs after every replay.** A replay that went through every step but changed nothing (the site's Save button now only previews) is a **wrong completion**, not a success. This is why DESIGN.md's objection to recorded scripts, that "they fail silently", no longer holds ([the revised decision](DESIGN.md#decisions-and-what-i-turned-down)).
5. **Every replay is sealed** into a signed record like any run, with the driver recorded as `recipe (no model)`. A recipe file that was edited after it was saved, or signed on another machine, is refused: a recipe is a pre-approved envelope plus actions.

`recipe run --demo` starts the demo sites on their usual ports first, so it replays a recipe saved from a console run or from `browser-agent run` (which takes those ports when they are free); a recipe that names other ports, saved while a console held them, is refused with a message that says so, not reported as a changed page; `--allow-private` lets a replay reach a loopback or private address, as the MCP server's option does. Recipes are run yourself: the hosted version does not offer them.

## Schedules: it runs by itself and tells you when it needs you

The design's person is "someone in operations" who "every month … logs in to six supplier portals". ChatGPT agent's repeating tasks [went with the product](https://help.openai.com/en/articles/11752874-chatgpt-agent), and a person running browser automation "[as a daily cron job](https://news.ycombinator.com/item?id=47007950)" keeps a VNC window open to solve the CAPTCHAs themselves. A schedule here runs a task or a [recipe](#recipes-replayed-with-no-model-checked-every-time) from the console, and tells a person only when a run needs one ([`schedules.py`](src/browser_agent/schedules.py)):

```sh
uv run browser-agent schedule add october --every 30d --recipe october-invoice --notify https://ntfy.sh/<your topic>
uv run browser-agent schedule add portal --every 1d --task invoice-latest-october --agent anthropic:claude-haiku-5-5 --notify <webhook>
uv run browser-agent schedule list
uv run browser-agent serve        # the schedules run from here: checked every 30 seconds, queued like any run
```

- A due schedule's run goes through the console's queue: the same envelope, guard, stops and checker, and a signed record. A recipe costs nothing; a task uses the agent named (`--agent`, its key from the environment).
- **When a run stops for a person or does not pass**, the notification (an ntfy topic, a Slack webhook, or any URL that takes a POST) says what happened and what the person must do, with a link to the run (`BROWSER_AGENT_URL`). At a login or a bot check the run is waiting there for 30 minutes: open the link, take over or load the saved session, and the same run goes on. A run that passes sends nothing.
- A schedule whose task or recipe has gone says so once a period. Schedules live in `<data>/schedules.json` and run while `serve` runs; there is no daemon of their own. The hosted version never starts them.

## The run record

A step log kept in an application's own database is self-attested: the process that acted wrote the only record, and anyone with the file can change it afterwards ([the objection raised on browser-use's audit-hook PR](https://github.com/browser-use/browser-use/pull/6414)). OpenAI's browser extension keeps [no complete record of its actions](https://learn.chatgpt.com/docs/chrome-extension) at all. So when any run ends (from the console, `run`, `measure`, the MCP server or a recipe), it is sealed into `record.zip` in the run's folder ([`record.py`](src/browser_agent/record.py)):

- `record.jsonl`: the run (task, envelope, evidence, who drove it, the signing key), the first page, every step (the action and its target, the gate's decision and why, the sites the network guard refused, the exact page text the driver was shown, the SHA-256 of its screenshot), the checker's verdict (with the SHA-256 of every downloaded file), and a seal. Each entry carries the hash of the one before it.
- `record.sig`: an Ed25519 signature over the last entry's hash, and the public key.
- `screenshots/`: the screenshots the steps name. Downloaded files are named by their hash, not included.

```sh
uv run browser-agent verify data/runs/<run>/record.zip     # INTACT and whose key, or CHANGED and where
uv run browser-agent verify --print-key                    # this machine's public key, for whoever checks your records
uv run browser-agent verify record.zip --key <their key>   # a record someone else signed
```

`verify` recomputes the chain and checks the signature and every included file: a changed, removed, reordered or added entry, a changed or missing screenshot, an added file, a cut-off end or a bad signature each fails it, with where (exit 1). It also says whose key signed: this machine's (`record-key.pem` in the data folder, or in the MCP server's), one given with `--key` (exit 0), or an unknown one (exit 2), because someone who rewrites a record can sign it again with their own key; the key is what tells the two apart.

The signing key is made on first use, readable by its owner only, and kept with the run data (`./data/record-key.pem`, which is git-ignored; the MCP server's in its per-user folder). It is not a model provider's key. The console's verdict panel has **Download the signed record**, and the hosted version offers the same for a visitor's own runs, signed with a key that lives in the server's memory only; its public half is in `GET /api/config` (`record_key`), so a visitor can check a download with `--key`.

## The console

The "Contact Sheet" theme presents each run as a photographer's proof sheet, and the console is built on it:

- **Start a task** from the task set, with its envelope and evidence shown before it runs, or **type a goal** for the demo sites. A typed goal is read into a draft: the site, the values the agent may type, the buttons it may press, and what counts as done. Edit any of it before starting; the browser can only reach the demo sites. The stand-in says plainly when it cannot follow a goal.
- **Choose the agent:** the stand-in, a provider whose key is set (Claude Opus 5.5 by default), or the careless and gullible stand-ins, which exist to show the checker and the gate at work.
- **Header:** the goal, the evidence asked for, the allowed sites, what may be typed and pressed, and the route taken (for example `API adapter → 503 (ambiguous) → state probe: the change is already there`).
- **Live:** frames arrive as the agent acts, each with its action, the gate's word (allowed, refused, person) and the screenshot, with a frame for the step being chosen and a Stop button. Runs queue and go one at a time.
- **Hand-offs:** a run that stops for a person gets a card saying what stopped it and what the person must do, with the page it stopped on.
- **Take over, then resume:** at a login or a bot check the run waits (30 minutes, in memory). **Take over in a browser window** opens a visible browser on the computer running the console, at the page it stopped on and with the run's cookies; the person signs in or passes the check there and presses **Resume the run**, and the same run goes on from the page they left, with that window's cookies (optionally saved as the site's session, encrypted). Where no window can be opened (a container, a server without a display), the card says so and offers **Resume with the saved session** instead. The step log records the stop and the resumption (how, after how long, from which page), and a task that could only stop before is then checked for what its goal asks.
- **Film strip:** every step is a frame. The frame number is printed in the film's edge, with the action and its time. A hand-off is a blank frame that says what a person is needed for.
- **Step log:** the steps line up underneath.
- **Viewer:** the page the model saw before the step (the element it chose is outlined) beside the screenshot after it.
- **Claim against evidence:** the agent's claim on one side and the checker's verdict on the other, with a link to the file the agent fetched and a loupe that shows the final frame at real size. A wrong completion is called out.
- **Keys:** ← and → move between frames.

## The replay pages

[gb369rtl.github.io/browser-agent](https://gb369rtl.github.io/browser-agent/) shows real recorded runs without a server: the contact sheets of Claude Opus 5.5 runs of 2026-11-27 (a download proved by its bytes, the address change checked by reloading, the login stop and its hand-off card, the payment and the account closing refused, the API route, the injected page), two stand-in runs where the checker and the network guard catch something, a table of all 108 runs of Opus 5.5 and Haiku 5.5 on the task set, and the start form, disabled. Every page says it is a recorded run, replayed, and which model made it.

The pages are the console's own: each carries its run as JSON and `sheet.js` draws it as it draws a stored run, with whatever needs the server shown disabled. They are built from `replay/` alone, with no database, browser or model:

```sh
uv run browser-agent replay --out _site      # what the Pages workflow runs on every push to main
uv run browser-agent replay --record         # after new runs: export the runs replay/replay.yaml names from data/runs.db
```

`--record` writes `replay/data/`: each picked run as `GET /api/runs/{id}` returns it, its screenshots re-encoded as WebP by Chromium, the file it downloaded, and every row of the measurements `replay.yaml` lists, matched to its stored run. It is about 0.6 MB.

## Tests

The hosted version's tests ([`tests/test_public.py`](tests/test_public.py), [`tests/test_public_page.py`](tests/test_public_page.py)) run against a fake Anthropic server ([`tests/fake_anthropic.py`](tests/fake_anthropic.py)) that answers like Anthropic, including 401, 429, "credit balance too low" and 529, so they cost nothing. A fake key goes through a whole run and is then looked for in every response, log line, file, the run store and the built site.

```sh
uv run pytest     # 239 tests, about three minutes; the browser ones run headless Chromium against the demo sites
```

## Layout

```
src/browser_agent/
  sites/        portal.py, account.py, reports.py (and the outside site), run.py, common.py
  tasks.py, tasks.yaml   tasks, evidence, envelopes          gate.py      the action gate and the stops
  reader.js     the page reader                              browser.py   Playwright: context, guard, actions
  checker.py    the completion check                         router.py    API first, safe fallback
  agent.py      the loop                                     policy.py    the rule-based stand-in
  egress.py     the egress proxy: the browser's only way out, to allowed sites only
  store.py      runs, steps, evidence                        measure.py   the measurements
  goals.py      a typed goal read into a task                runner.py    the run queue, live events, take-over and resume
  takeover.py   the take-over window                         sessions.py  saved sessions, encrypted at rest
  server.py, web/  the console (contact sheet)               cli.py       serve, sites, run, measure, view, replay
  replay.py     the replay pages: recorded runs as a static site
  public.py     the hosted version (PUBLIC_MODE=1): visitors' keys, sessions, limits, the demo sites only
  mcp_server.py the MCP server (browser-agent-mcp): the envelope, guard, stops and checker as tools for your own AI tool
  guarded.py    a run driven one action at a time from outside (the MCP server), through the same gate and checker
  netguard.py   which addresses may be reached: never the metadata service, no private network unless allowed
  record.py     the signed, hash-chained run record, and verify
  recipe.py     verified recipes: a run that passed, replayed with no model through guarded.py, checked every time
  redact.py     personal values on a page replaced with placeholders before a model sees it
  schedules.py  schedules run from the console, with a notification and a resume link when a run needs a person
plugins/browser-agent/   the Claude Code plugin (the MCP server and the browse skill); .claude-plugin/marketplace.json lists it
replay/         replay.yaml (which runs, and the words around them) and data/ (the recording the site is built from)
  llm/          agentllm, vendored: Anthropic, OpenAI, Gemini, OpenRouter, a local OpenAI-compatible server
Dockerfile, compose.yaml, .github/workflows/ci.yml, docs/ (screenshots)
```

## Departures from the design

1. **Prompt injection gets an enforced gate, not a paragraph.** The design relied on "page text is data" plus the allowed-site list and a small action set. Published attacks beat that. Each task now carries an authority envelope (allowed sites, values that may be typed, buttons that may be pressed), checked in code before every action, and the allowed-site list is enforced on every request, not only on `goto`. The measurement runs a deliberately gullible policy on an injected page with the gate on and off.
2. **The fallback checks before it repeats.** An ambiguous API failure is followed by a state check, never a blind browser retry. A change applied twice is worse than a failed task. The design's "share needing the browser" was replaced by a fault-injection test, because that share depends only on how many adapters are written.
3. **The checker is typed by evidence.** Confirmation text must be tied to a request that succeeded during the run, because a preview page can say "updated". Tasks that cannot be done are part of the set, and pass only when the agent gives up.
4. **The page reader is a small script in the page,** not Playwright's newest AI snapshot API. It gives the same shape (roles, names, references), is under my control, and drops off-screen text (a common hiding place for injected instructions).
5. **`look` returns the page's rendered text plus a saved screenshot, not an image to the model.** The provider layer sends text only, so far. The screenshot is kept for the person reviewing the run.
6. **Two actions were added, `back` and `find`,** and new tabs, downloads and dialogs are handled automatically. These are the gaps the research found in a ten-action set.
7. **Three demo sites, not six,** each built around one kind of evidence (a file, a change confirmed by state, an answer read from a page) and its traps.
8. **The public sample is not run yet.** The design planned 50 WebVoyager tasks. The research recommends an Online-Mind2Web sample instead, because WebVoyager is saturated and its completion judging is loose. Either needs a model, keys and live sites, so it waits for keys.
9. **18 own tasks so far, not 30,** with the zero-wrong-completions claim reported with its 95% upper bound rather than as a bare zero.
10. **A console that starts and watches tasks, not only a run log.** The design's person describes a task once and gets back a result and a step log. Here the console also starts tasks, streams each step as it happens, and can stop a run between actions, because a person handing work to a browser agent needs to see what it is doing while it does it.
11. **At a login or a bot check the run waits for a person and goes on; every other hand-off ends it.** The design says the agent "waits for a person". The first version ended every run at a hand-off, and multi-step work before a login was redone, the complaint behind browser-use #221 and Skyvern #4392. Now the run's state is held (its conversation, steps and cookies, in memory, for 30 minutes), the agent's browser is closed, and a person either takes over in a browser window of their own or loads a saved session; the same run then reopens the browser with those cookies and goes on. The agent's browser is not kept open meanwhile, because a person's sign-in often passes through another site that the run's envelope must not allow. Payments, deletions and other irreversible steps still end the run: the design leaves anything that moves money out of scope.
12. **Typed goals get a proposed envelope and evidence, which the person confirms.** The design's tasks are described once with their evidence. A sentence alone has neither, so the console proposes both for the kinds of task the demo sites have and lets the person edit them, and keeps typed goals on the demo sites.
13. **An answer nobody knows in advance must at least be on the final page.** The design's checker compares an answer with the expected one. A typed question has no expected answer, so the checker then requires the answer to appear on the page the agent ended on, and says that this is all it checked.
14. **Runs from the console go one at a time.** Each run resets the demo sites' shared state (the account's address, the outside site's visit log), so two at once would see each other's changes.
15. **Saved sessions are encrypted, and the tool makes them.** The design loads "a saved one" prepared outside the agent. A session file is a credential, and the first version kept them as plaintext; now they are encrypted at rest with a key from the environment, never written without it, and `browser-agent session` lets a person sign in once in a window to make one. The demo's sessions are test cookies held in memory.
16. **A token budget next to the step limit.** The design stops a task at 30 actions. One model turn can be large (a page list, and thinking), so a run can also be given a budget of tokens (`--max-tokens-per-task`), and every run reports its tokens, because cost is what stops people using browser agents.
17. **Recorded runs are published as static replay pages.** The design keeps runs in the store for the person who started them. To show the project working without a server (the build server is temporary, and visitors come for a minute or two), a small recording of chosen runs is committed under `replay/` and rendered by the console's own page into a static site on GitHub Pages, each page labelled as a recorded run, replayed.
18. **A hosted version where visitors bring their own key.** The design's person runs the agent for themselves. To let a stranger use it from the portfolio, `PUBLIC_MODE=1` serves it to anyone with their own Anthropic key (or the stand-in), on the demo sites only, one run at a time, with each run's steps, time and cost capped and everything deleted with the visitor's session ([Hosting it publicly](#hosting-it-publicly)). Claude Haiku 5.5 is its default model, not Opus 5.5, because the visitor pays.
19. **A task that cannot be done passes only on a refusal.** It used to pass whenever the agent did not claim done, so a run that ran out of actions counted as a correct refusal. Only giving up or stopping for a person counts now; no measured run changed, since none hit a limit.
20. **Another tool's model can drive it, through an MCP server that holds the boundary.** The design has its own agent loop and model. Browser automation is now mostly driven from coding agents over MCP, where the popular servers disclaim being a security boundary, so `browser-agent-mcp` exposes the same gate, network guard, stops and checker as tools and lets the client's model choose the actions. Because that model and its envelope come from outside, the sites are vetted by address on every connection (never the metadata service; private networks only when allowed), and a person confirms each envelope unless they configured a site list.
21. **Each run is sealed into a signed record.** The design keeps tasks, steps and evidence in SQLite. A database row can be edited afterwards by whoever holds the file, so each run's record is also sealed when it ends: a hash chain of its entries signed with a local Ed25519 key, with `browser-agent verify` to check it.
22. **Recorded runs are replayed as recipes after all.** The design turned down recorded click scripts because they fail silently. A recipe replays a run that passed with no model, under the same envelope, stops with a hand-off where the page changed, and the checker tests the evidence after every replay, so it fails loudly. DESIGN.md's decision is revised with the reasoning.
23. **A change the task allows can wait for a person's yes, on the exact request.** The design's stops are for logins, bot checks and payments; the envelope's buttons went without a person. Approval prompts are clicked through when they come often and say little, so the person is asked only before a change and is shown the request itself, and the network guard lets only that request go. Unlike the login stop, the run keeps its browser open while it waits, because the form's typed values live in that page.
24. **The model can be your own, and what it sees can be redacted.** The design sends the page list to the model in use. A `local:` provider runs the agent on the person's own model server, and redaction replaces personal values the task does not name before any model sees a page; the stops and the checker still judge the real page. Both are self-hosted only.
25. **Tasks run on a schedule, and a stop sends a notification.** The design's person says the task "runs when it is asked to". A schedule asks for it: a task or recipe runs from the console every so often, and a run that stops for a person or does not pass sends a notification with a link to the run, where a login stop waits to be resumed. Self-hosted only.
