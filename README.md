# Browser Agent

An agent that finishes a task in a real browser when there is no API for it, or when the API fails. It reports success only after a separate check has seen the evidence.

- **API first.** A router tries the API. After an ambiguous failure it checks the state before falling back, so a change is never made twice.
- **Pages read like a screen reader reads them:** a short list of what can be acted on, each item with a reference. Text hidden from people is hidden from the agent too.
- **A small, fixed set of actions**, each checked by plain code against what the task allows before it runs. Every request the browser makes is checked against the allowed sites at network level.
- **"Done" is a claim; a separate checker decides,** by kind of evidence: a file's bytes, a confirmation tied to a request that succeeded, the backend's state, an exact answer, or giving up on a task that cannot be done.
- **It stops for a person** at a login without a session, a bot check, a payment, or anything that cannot be undone.
- **A fresh browser profile for every task,** with a prepared session loaded when the task needs one. The agent never sees a password.

The design is in [DESIGN.md](DESIGN.md). Measured results are in [RESULTS.md](RESULTS.md). Departures from the design, with the reasons, are [at the end](#departures-from-the-design).

## Try it offline

Needs [uv](https://docs.astral.sh/uv/) and Google Chrome. Playwright drives the installed Chrome, so no browser download is needed; pass `channel=None` to use Playwright's own Chromium instead. No key: by default the agent is a rule-based stand-in that reads the same page list a model would.

```sh
uv sync
uv run browser-agent run invoice-second-page          # one task, against the demo sites it starts itself
uv run browser-agent run invoice-second-page --show   # the same, with the browser window visible
uv run browser-agent measure                          # every measurement; results/measure-rules.json
uv run browser-agent view                             # http://127.0.0.1:8050 : the contact-sheet viewer
uv run browser-agent sites                            # just the demo sites, on ports 8101-8103 and 8109
```

With a model: `uv run browser-agent measure --llm anthropic:claude-opus-5-5`, or any `provider:model` of Anthropic, OpenAI, Gemini or OpenRouter. Its key comes from the environment.

## The demo sites and the task set

Three small sites are served locally, so every run sees the same pages and nothing is blocked:

- **A supplier portal:** invoices by month with paging. One month has no invoice, one invoice is not issued yet, one page has injected instructions, and there is a login wall for a task without a session.
- **An account site:** a delivery-address form, a "Preview" button whose page says "updated" without saving anything, a "Delete account" button, a card payment form, and an address API whose faults can be switched on.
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
- its **authority envelope**: the sites the browser may load anything from, the only values the agent may type, and the state-changing buttons it may press.

## How a task runs

1. **Route.** If the task has an API adapter, the router calls it. Errors are classed as follows:
   - **Retryable:** the request never reached the service. Retry, then fall back.
   - **Permanent:** the service said no. Fall back at once.
   - **Ambiguous:** a 5xx or a timeout, so the change may have happened. Read the state first. If the change is there, the task is done and the browser is never opened. If the state cannot be read, stop for a person rather than risk a second change.
2. **Open.** A new browser context, with the task's session file if it has one. The session files are prepared outside the agent, like a person signing in once, and are kept out of version control.
3. **Read.** A script in the page walks what is rendered and lists roles, names, values and states, each with a fresh reference:
   ```
   [e6] combobox "Month" value "November 2026"
   [e8] table "Invoices"
   [e14]   row "INV-2302 14 Nov 2026 780.00 Download PDF"
   [e18]     cell "Download PDF"
   [e19]       link "Download PDF"
   ```
   Elements that are not rendered or are placed off-screen are left out. Long tables are cut to 25 rows (`find` searches the rest).
4. **Decide.** The model sees the goal, the list and its earlier steps, and picks one action: `click`, `type`, `select`, `press`, `scroll`, `goto`, `wait_for`, `look`, `back`, `find`, `done` or `give_up`.
5. **Gate.** Plain code checks the action against the envelope:
   - `goto` must stay inside the allowed sites;
   - `type` may only enter values the task gave, so nothing read off a page can be typed elsewhere;
   - a state-changing button must be allowed by name;
   - anything irreversible, and any password or card field, stops for a person.

   A refused action is reported to the model, so it can choose another.
6. **Act, then read again.** Playwright performs the action on the element behind the reference. Downloads are saved and named to the agent, a new tab becomes the page, and dialogs are dismissed. Requests to sites off the list are refused at network level, which also covers clicks, redirects and pop-ups. Then the page is read afresh, because old references may now point at something else.
7. **Stops.** A login with no session, a bot check or a payment form ends the run with a hand-off.
8. **Limits.** 30 actions, and three failures of the same action, end the run.
9. **Check.** The checker tests the evidence. A "done" that fails it is a **wrong completion**, never a success.

Runs, steps (with the exact page text the model saw and a screenshot) and the evidence are stored in SQLite.

## The viewer

The "Contact Sheet" theme presents each run as a photographer's proof sheet:

- **Header:** the goal, the evidence asked for, and the route taken (for example `API adapter → 503 (ambiguous) → state probe: the change is already there`).
- **Film strip:** every step is a frame. The frame number is printed in the film's edge, with the action and its time. A hand-off is a blank frame that says what a person is needed for.
- **Step log:** the steps line up underneath.
- **Viewer:** the page the model saw before the step (the element it chose is outlined) beside the screenshot after it.
- **Claim against evidence:** the agent's claim on one side and the checker's verdict on the other. A wrong completion is called out.
- **Keys:** ← and → move between frames.

## Tests

```sh
uv run pytest     # 16 tests, about half a minute, four of them in real Chrome against the demo sites
```

## Layout

```
src/browser_agent/
  sites/        portal.py, account.py, reports.py (and the outside site), run.py, common.py
  tasks.py, tasks.yaml   tasks, evidence, envelopes          gate.py      the action gate and the stops
  reader.js     the page reader                              browser.py   Playwright: context, guard, actions
  checker.py    the completion check                         router.py    API first, safe fallback
  agent.py      the loop                                     policy.py    the rule-based stand-in
  store.py      runs, steps, evidence                        measure.py   the measurements
  server.py, web/  the contact-sheet viewer                  cli.py       sites, run, measure, view
  llm/          agentllm, vendored: Anthropic, OpenAI, Gemini, OpenRouter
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
