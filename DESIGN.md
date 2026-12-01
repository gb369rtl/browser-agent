# Browser Agent

An agent that finishes a task in a real browser when there is no API, or when the API fails, and reports success only after a separate check has seen evidence.

**Stack:** Python, Playwright, FastAPI, SQLite

> This is the design this project is built from. It is the same text the portfolio shows for this project.

---

# Overview

## What it is
An agent that finishes a task in a real browser when there is no API for it, or when the API fails. It reads a page the way a screen reader does, acts through a small set of actions, and does not report success until a separate check has seen evidence.

## The problem
A lot of everyday work sits behind a web page with no API: downloading last month's invoice from a supplier's portal, changing a delivery address, pulling a report. Where an API does exist, it sometimes fails, and the task stops there. Scripts written for these pages break whenever the page is redesigned.

## How it works, in short
A task comes in with a goal and a way to tell that it is done. A router tries the API first. If there is none, or it fails, the task goes to the browser agent. The agent is shown the page as a short list of the things on it that can be acted on, each with a reference. It picks one action, the browser performs it, and it is shown the new page. At the end a checker looks for the evidence the task named. Only then is the task reported as done.

## What it covers
- An API-first router, with the browser as the fallback
- Reading pages from their structure, with a screenshot only when structure is not enough
- A small, fixed set of actions
- A fresh browser profile for every task
- A list of sites the agent is allowed to visit
- A completion check that is separate from the agent
- A stop, and a hand-off, at logins, CAPTCHAs and payments
- A completion rate measured on a fixed set of tasks

## At a glance
| | |
|---|---|
| Input | A task, with its goal and its evidence of success |
| Output | The result, and a log of every step |
| Stack | Python, Playwright, FastAPI, SQLite |
| Judged by | Tasks completed, and wrong completions, which must be zero |

## Where it stands
Designed end to end.

---

# Architecture

## The parts

- Task (a person)
- Router
- API call
- Browser agent
- Page reader
- Headless browser
- Completion check
- Result and step log

## How they connect

- Task -> Router
- Router -> API call  (API exists)
- API call -> Browser agent  (error)
- Router -> Browser agent  (no API)
- Browser agent -> Page reader  (read)
- Page reader -> Headless browser  (act)
- API call -> Completion check
- Browser agent -> Completion check
- Completion check -> Result and step log

The API is tried first. The browser is the fallback, and nothing counts as done until the check has seen evidence.

## What each part does
- **Router.** Knows which kinds of task have an API adapter. It tries that first and passes the task on when it cannot be done there.
- **Browser agent.** The model and the loop: observe, decide, act.
- **Page reader.** Turns the accessibility snapshot into a short list with references, and trims what does not matter.
- **Headless browser.** Playwright with a fresh profile for each task.
- **Completion check.** Plain code that tests the evidence the task named.

## What crosses each arrow
- **Router to agent.** The task, when there is no API or the API failed.
- **Agent to page reader.** A request for the current page.
- **Page reader to browser.** One action on one reference.
- **Agent to check.** A claim that the task is done, and where the evidence is.

---

# Technical

## A task, step by step
1. **Submit.** A task arrives: a goal, the site, any inputs, and what will count as done. For example: the file invoice-2026-10.pdf exists in the downloads folder.
2. **Route.** The router looks for an API adapter that covers this kind of task. If there is one, it calls it, with retries.
3. **Fall back.** With no adapter, or after a lasting failure, the task goes to the browser agent.
4. **Open.** A headless browser starts with a fresh profile. If the site needs a session, a saved one is loaded. The agent never sees a password.
5. **Observe.** The page is read as an accessibility snapshot: a tree of roles, names and states. It is trimmed to what matters and written as a short list, each item with a reference.
6. **Decide.** The agent sees the goal, the list, and its last few steps. It chooses one action.
7. **Act.** Playwright performs the action on the element behind that reference.
8. **Observe again.** A page change makes the old references invalid, so a fresh snapshot is taken after every action.
9. **Finish.** The agent says it is done and points at its evidence, or it gives up and says why.
10. **Check.** A separate checker tests the evidence the task named. A file must exist and be the right kind. A confirmation must be on the page. Only a passing check marks the task complete.

## What the agent is shown
```
Page: Invoices - Supplier Portal
[e12] link "Invoices" (current)
[e18] combobox "Month" value "November 2026"
[e21] table "Invoices"
[e27]   row "INV-2291  31 Oct 2026  1,840.00"
[e29]     button "Download PDF"
[e33] button "Next page"
```

## The actions it has
| Action | What it does |
|---|---|
| click | Clicks the element with a reference |
| type | Types text into a field |
| select | Chooses an option |
| press | Presses a key |
| scroll | Scrolls the page |
| goto | Opens an address, if the site is on the allowed list |
| wait_for | Waits for some text to appear |
| look | Takes a screenshot, for charts and other things structure cannot describe |
| done | Claims the goal is met and names the evidence |
| give_up | Stops and gives a reason |

## What it keeps
| Table | Fields |
|---|---|
| tasks | goal, site, how success is checked, status, steps used, cost |
| steps | task, order, action, reference, a hash of the page, result, milliseconds |
| evidence | task, what was found, whether the check passed |

## Decisions, and what I turned down
- **The API first.** It is faster, cheaper and steadier than any page.
- **Structure before pixels.** A button's role and name survive a redesign better than its position on screen, and a short list costs far less than an image. Screenshots are for the cases structure cannot describe.
- **A new snapshot after every action.** References from an old page may point at something else.
- **Done is a claim, not a fact.** The agent's own word is never enough. The checker decides.
- **A step limit.** A task not finished in 30 actions stops and reports where it got to.
- **A fresh profile for each task.** No cookies or sessions leak from one task to another.
- **No password in the model's context.** Sessions are prepared outside and loaded as a file.
- **I turned down recorded click scripts.** They are cheap until the page changes, and then they fail silently.
- **Revised on 2026-12-01: a run that passed can be replayed as a recipe, because the checker now runs after every replay.**
  The objection above was to the *silent* failure, not to replaying. A recipe keeps each step's element by its role, name and
  place on the page, and replays under the task's own envelope and network guard with no model. Two things make it fail
  loudly. Before each step it must find the same element in the same place; if the page has changed, the replay stops and
  hands over to a person, saying where, instead of guessing. After the last step the checker tests the evidence, as it does
  after a model's run; so a replay that went through every step but changed nothing (a button that now only previews) is a
  wrong completion, not a success. A script that fails silently is still turned down; a replay that is checked every time
  is not. Repair stays with a person: a changed page means running the task once more and saving that run.

## Where it stops and asks a person
- A login page it has no session for
- A CAPTCHA or any other bot check. It does not try to get past these.
- A payment, or any form marked as not reversible, unless the task allows it and a person confirms
- A site that is not on the allowed list

## When things go wrong
| What happens | What the agent does |
|---|---|
| The same action fails three times | Gives up and reports the page it was on |
| The page never finishes loading | Waits up to a limit, then reports it |
| Text on the page tells the agent to do something else | Page text is data. The allowed-site list and the small action set leave little for it to trigger |
| The check fails after the agent said done | The task is marked failed, never complete |

---

# Build

## Build order
| Stage | What I build | It is done when |
|---|---|---|
| 1 | The page reader | Any page becomes a short list with references |
| 2 | The actions, on top of Playwright | A script can finish a task using only the ten actions |
| 3 | The loop, for one task on one site | The agent downloads a file from a demo portal |
| 4 | The completion check | A task the agent wrongly calls done is marked failed |
| 5 | The router and one API adapter | The same task uses the API, and falls back when I break it |
| 6 | The stops: allowed sites, logins, payments | Each stop is triggered by a test |
| 7 | The task set and the score | The table below is published |

## How it is measured
**My own set.** 30 tasks across six demo sites that I host, so the pages do not change and nothing is blocked. This is the set that can be rerun and compared over time.

**A public sample.** 50 tasks drawn from WebVoyager, a public set of 643 tasks on 15 real websites. Live sites change and some block automation, so this number is reported with its date. Published results on such sets depend heavily on how completion is judged, so I use my own checker and audit a sample by hand.

| Number | How it is counted |
|---|---|
| Completion rate | Tasks where the check passed |
| Wrong completions | Tasks reported complete that were not. This must be zero |
| Steps per task | Median |
| Cost per task | Model cost |
| Share needing the browser | Tasks the API could not finish |

## After the first version
- More API adapters, so the browser is needed less often
- Reusing the path from a past success: first as a hint; since 2026-12-01 as a recipe replayed with no model, held to the same envelope and checked by the checker every time (see the decision above)

## Reading behind this design
- [Playwright MCP snapshots](https://playwright.dev/mcp/snapshots): reading a page as an accessibility tree with references
- [WebVoyager](https://arxiv.org/abs/2401.13919): the public task set

---

# Product

## The problem
Every month someone in operations logs in to six supplier portals and downloads six invoices. It takes an hour and nobody enjoys it. A script was written for it once. It worked until the first portal changed its menu.

## Who it is for
Operations teams that repeat the same clicks in portals that offer no API.

## How someone uses it
They describe the task once: the site, the goal, and how to tell it is done. They prepare a session for the site. After that the task runs when it is asked to. It goes through the API when there is one and through the browser when it has to, and it comes back with the result and a step log. If it met a login or a CAPTCHA, it says so and waits for a person.

## In scope
- Reading pages, filling forms, downloading files
- Tasks a person could do in a few minutes

## Left out on purpose
- Getting past CAPTCHAs or bot checks
- Creating accounts
- Anything that moves money

## How success is judged
- Completion rate on the fixed task set
- Wrong completions, which must stay at zero
- The share of tasks that needed the browser at all

## Risks
| Risk | What stands in the way |
|---|---|
| Clicking the wrong thing on a changed page | The step limit and the completion check |
| Reporting success when it failed | The checker, which does not take the agent's word |
| Being steered by text on a page | Allowed sites, a small action set, no credentials in view |
| A site that forbids automation | The task is not attempted there |

## What already exists
browser-use, Playwright MCP and the large assistants' own browsing agents all drive a browser. What this adds is the router in front, so the browser is the last resort, and the check behind, so done means done.
