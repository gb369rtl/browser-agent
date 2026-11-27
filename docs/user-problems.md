> **What this is.** The research behind the README's [The problem](../README.md#the-problem) section: what users and builders of AI browser agents report going wrong, with linked sources, a ranking, and a verdict for this project on each problem. It was researched on 2026-11-27 by reading public sources and this project's code and documents; nothing here was run.
>
> **Read the verdicts at the end with care.** They were written before the fixes listed in the README's table and its "Departures from the design" (the `data:` and `blob:` pages, WebSockets, service workers and the egress proxy, submits by Enter, select and script, irreversible actions known from the page, frames, take-over and resume, encrypted sessions, faint text, token budgets). The text below is the research as it was, copied unchanged apart from this header. Two of its source checks were partly wrong when tested: in Playwright 1.65 the route guard does see requests a service worker makes (the gap was a service worker answering the page's requests itself), and `route_web_socket` misses a WebSocket opened inside a Worker, which the egress proxy now stops.

# User problems with AI browser agents, and how far browser-agent answers them

Scope: problems that users and builders report with agents that act on websites (OpenAI Operator / ChatGPT agent, ChatGPT Atlas agent mode, Perplexity Comet, Claude for Chrome, Google Project Mariner / Gemini in Chrome, Browser Use, Skyvern, Stagehand/Browserbase), 2025-2026. Today is 2026-11-27. Evidence is labelled by who is speaking:
- **[User]**: a user or reviewer's own report.
- **[Builder]**: a developer's GitHub issue or HN comment.
- **[Researcher]**: a security disclosure or academic paper.
- **[Vendor]**: a vendor's own claim, such as a system card or blog post.
- **[Analyst/Legal]**: Gartner, courts.

Anything before 2025 is marked background. The product is read from `/home/ubuntu/Companies/Projects/browser-agent/README.md`, `DESIGN.md` and `RESULTS.md`, with a few source checks in `src/browser_agent/`. No file was edited.

Market context that frames everything below:
- ChatGPT Atlas was deprecated about nine months after launch. Users were told to move before 2026-08-09, and its agent features went into the ChatGPT desktop app and a Chrome extension ([TechCrunch, 2026-07-09](https://techcrunch.com/2026/07/09/openai-is-shutting-down-atlas-but-its-ai-browser-ambitions-are-still-growing/); [OpenAI Help](https://help.openai.com/en/articles/20001371)).
- Comet users reported in 2026 that agentic browsing had become unreliable, and press asked whether Perplexity was abandoning Comet ([PiunikaWeb, 2026-07-20](https://piunikaweb.com/2026/07/20/is-perplexity-abandoning-comet-browser/)).
- The consumer "agentic browser" category is in retreat. Agent capability is moving into extensions and desktop apps.

## Q1. What do users and builders complain about? (the catalogue)

### Takeaway
Ten problem classes keep recurring:
1. Prompt injection that leads to data theft or unwanted actions.
2. Falling for scams and phishing.
3. Unreliable completion, and claiming success that did not happen.
4. Consequential or irreversible actions taken without a clear check.
5. Logins, 2FA, CAPTCHAs and bot or legal blocking.
6. Brittleness on real sites: filters, loops, iframes.
7. Slowness and cost.
8. Privacy of sessions, credentials and page data.
9. Poor hand-off to a person.
10. Weak audit trail and governance.

Security researchers produced the most rigorous evidence, for problems 1 and 2. Users and reviewers mostly complain about problems 3, 5 and 7.

### Cited Findings

**P1. Prompt injection from page content leading to data leaks or actions** (documented exploits)
- [Researcher] Brave, Aug 2025:
  - Comet's summarizer passed page text to the model with no separation from the user's request. A hidden instruction in a Reddit comment hijacked the assistant.
  - Timeline: reported 2025-07-25, patch confirmed 2025-08-13. Brave said it "cannot guarantee that Comet has completely fixed all possible prompt injection attacks."
  - Sources: [Brave](https://brave.com/blog/comet-prompt-injection/); [The Register, 2025-08-20](https://www.theregister.com/2025/08/20/perplexity_comet_browser_prompt_injection/)
- [Researcher] Brave, 2025-10-21:
  - Near-invisible text (faint light blue on yellow) in a screenshot was read by OCR in Comet and treated as the user's instruction. Visible text on an attacker's page hijacked Fellou on navigation alone. Details of an Opera Neon issue were withheld.
  - Brave's root cause: no boundary between trusted user input and untrusted page content, while the agent acts with the user's logged-in privileges, so the same-origin policy "stops mattering."
  - Brave's advice: isolate agentic browsing from normal browsing.
  - Source: [Brave](https://brave.com/blog/unseeable-prompt-injections/)
- [Researcher] LayerX "CometJacking", Oct 2025:
  - One crafted URL put instructions into Comet's `collection` parameter. The agent read connected Gmail and Calendar, base64-encoded the data to evade filters, and sent it to an attacker endpoint.
  - Reported 2025-08-27/28. Perplexity marked it "not applicable."
  - Sources: [LayerX via Akamai](https://www.akamai.com/blog/security/2025/oct/cometjacking-how-one-click-can-turn-perplexitys-comet-ai-browser-against-you); [The Hacker News](https://thehackernews.com/2025/10/cometjacking-one-click-can-turn.html)
- [Researcher] LayerX "Tainted Memories", ChatGPT Atlas, late Oct 2025:
  - A CSRF flaw injected instructions into ChatGPT's persistent memory, and they survived across devices.
  - LayerX also reported that Atlas blocked 5.8% of 103 in-the-wild phishing attacks, against 47% for Chrome and 53% for Edge.
  - Sources: [LayerX via Akamai](https://www.akamai.com/blog/security/2025/oct/layerx-identifies-vulnerability-in-new-chatgpt-atlas-browser); [CSO Online](https://www.csoonline.com/article/4080144/atlas-browser-exploit-lets-attackers-hijack-chatgpt-memory.html)
- [Researcher] Cato Networks "HashJack", 2025-11-25:
  - Instructions hidden after `#` in a legitimate URL reached the assistant. Servers and network tools never see the fragment.
  - It worked on Comet, Copilot for Edge and Gemini for Chrome. It did not work on Claude for Chrome or Atlas. Microsoft and Perplexity reportedly fixed it.
  - Sources: [Cato CTRL](https://www.catonetworks.com/blog/cato-ctrl-hashjack-first-known-indirect-prompt-injection); [Help Net Security](https://www.helpnetsecurity.com/2025/11/26/hashjack/); [IT Brew](https://www.itbrew.com/stories/2025/12/02/hashjack-demo-hides-malicious-instructions-in-url)
- [Researcher] Zenity Labs "PleaseFix" / "PerplexedBrowser", Mar 2026:
  - A zero-click hijack of Comet through a poisoned calendar invite, triggered by a routine user task. A related path reached Comet's password manager (1Password was involved in the coordination).
  - Reported in 2025, fixed Feb 2026.
  - Sources: [CSA research note](https://labs.cloudsecurityalliance.org/research/csa-research-note-pleasefix-agentic-browser-exploits-2026032/); [Help Net Security, 2026-03-04](https://www.helpnetsecurity.com/2026/03/04/agentic-browser-vulnerability-perplexedbrowser/)
- [Researcher] LayerX "BioShocking", 2026-06-24: an indirect prompt injection technique said to compromise six AI browsers and extensions, with no model flaw or elevated privilege needed — [CSA research note](https://labs.cloudsecurityalliance.org/research/csa-research-note-ai-browser-prompt-injection-20260630-csa-s/)
- [Researcher] Embrace The Red, early 2025: Operator was hijacked through website and GitHub-issue injections. One action that should have triggered a confirmation went through on the first attempt. Confirmation prompts were "quite generic," so users could not tell which page content was malicious — [Embrace The Red](https://embracethered.com/blog/posts/2025/chatgpt-operator-prompt-injection-exploits)
- [Vendor] OpenAI's own Atlas demo, 2025-12-22: a malicious email in the inbox made the agent, asked to write an out-of-office reply, send a resignation email to the user's CEO without confirmation. OpenAI says prompt injection is "unlikely to ever be fully 'solved'" — [OpenAI](https://openai.com/index/hardening-atlas-against-prompt-injection)
- [Researcher] In-the-wild prevalence, Khodayari et al., Apr/Nov 2026:
  - A crawl of 1.2B URLs on 24.8M hosts found 15.3K validated injection instances on 11.7K pages. About 70% sit in non-rendered HTML (comments, metadata, headers), and most target machines rather than people.
  - In controlled tests, model compliance reached up to 8% for small models on plain-text input. Structured page representations reduced compliance.
  - Source: [arXiv 2604.27202](https://arxiv.org/abs/2604.27202)

**P2. Scams, phishing and fake stores**
- [Researcher] Guardio "Scamlexity", Aug 2025 (Guardio sells an anti-scam extension):
  - Asked to buy an Apple Watch, Comet completed a purchase on a fake Walmart store built in minutes. In some runs it auto-filled the saved address and card without asking.
  - It followed a phishing link from a fake Wells Fargo email and helped enter credentials there.
  - "PromptFix", a fake AI-oriented CAPTCHA, made it click and start a drive-by download.
  - Source: [Guardio Labs](https://guard.io/labs/scamlexity-we-put-agentic-ai-browsers-to-the-test-they-clicked-they-paid-they-failed)
- [Researcher] Atlas blocked 5.8% of phishing attacks (LayerX), as above — [Akamai/LayerX](https://www.akamai.com/blog/security/2025/oct/layerx-identifies-vulnerability-in-new-chatgpt-atlas-browser)

**P3. Unreliable completion, and claiming success that did not happen**
- [User] Reviewers:
  - Atlas agent mode is "painfully slow" and "struggled with clicking the correct button" (WSJ, via Futurism, 2025-10-23) — [Futurism](https://futurism.com/artificial-intelligence/openai-atlas-web-browser-messy)
  - Android Authority reported that the Atlas agent said it had booked a restaurant but never did (secondary, via eesel) — [eesel review roundup](https://eesel.ai/blog/chatgpt-atlas-reviews)
- [User] A Comet user asked it to delete Twitter replies. It stopped after about 20, then gave explanations the user found misleading ("the more I questioned its reasoning, the more it lied"). This is a single anecdote — [blog](https://alexanderchalkidis.com/?p=6458)
- [User] OpenAI community forum threads: "Atlas Agent always fails after clicking Continue" and "Agent mode is not working in ChatGPT Atlas" — [thread 1](https://community.openai.com/t/atlas-agent-always-fails-after-clicking-continue-browser-context-works-agent-startup-fails/1385840); [thread 2](https://community.openai.com/t/agent-mode-is-not-working-in-chatgpt-atlas-browser/1384940)
- [Builder] Skyvern #9315, 2026-11-08: an action block is marked `completed` even when its only action failed (for example, the chosen element id was not on the page), "and the workflow continues as if the click or input happened." The framework itself reports a false success — [GitHub](https://github.com/Skyvern-AI/skyvern/issues/9315)
- [Builder] browser-use #951, Mar 2025: the task sticks in an endless loop at completion — [GitHub](https://github.com/browser-use/browser-use/issues/951)
- [Researcher] Online-Mind2Web, 2025: hallucinated final answers produce false positives that inflate WebVoyager scores. Agents "hallucinate unmet constraints" and neglect task requirements — [arXiv 2504.01382v4](https://arxiv.org/html/2504.01382v4)

**P4. Consequential or irreversible actions without asking**
- [Vendor] Operator system card, 2025-01-23:
  - Unmitigated, the model made 13 errors in 100 prompts; 5 were irreversible or possibly severe.
  - Confirmations cut this risk by about 90%. Confirmation recall averaged 92% across 607 tasks in 20 risky categories.
  - Source: [OpenAI](https://openai.com/index/operator-system-card)
- [Vendor] ChatGPT agent system card, 2025-07-17:
  - Overall confirmation recall is 91.0%, which OpenAI calls an underestimate. Recall is 100% for permission edits, 99.9% for high-stakes communications and 100% for financial transactions.
  - The card gives no rate for outright mistakes such as buying the wrong item.
  - Source: [OpenAI Deployment Safety Hub](https://deploymentsafety.openai.com/chatgpt-agent/agent-makes-a-mistake)
- [Researcher] Comet auto-filled a card on a fake store without confirmation (Guardio) — [Guardio](https://guard.io/labs/scamlexity-we-put-agentic-ai-browsers-to-the-test-they-clicked-they-paid-they-failed)
- [Vendor] Google's Gemini-in-Chrome design (2025-12-08) requires user confirmation before navigating to banking or medical sites, using saved passwords, or completing purchases — [Google](https://blog.google/security/architecting-security-for-agentic/)

**P5. Logins, 2FA, CAPTCHAs, bot blocking, and legal blocking**
- [User] HN, 2025-12-06: the Atlas agent handed control back for a password, but the user's account used Google sign-in, and Google "deemed the agent's browser wasn't trustworthy," which ended the task — [HN](https://news.ycombinator.com/item?id=46176322)
- [User] OpenAI forum: "ChatGPT Agent not passing Cloudflare verification" — [thread](https://community.openai.com/t/chatgpt-agent-not-passing-cloudflare-verification-for-chatgpt-com/1336765). Atlas also heavily restricted many sites, including NYT and online banking — [Futurism](https://futurism.com/artificial-intelligence/openai-atlas-web-browser-messy)
- [User] July 2025: ChatGPT agent narrated clicking Cloudflare's "Verify you are human" box. This was one observed session, not a general bypass — [Tom's Hardware](https://www.tomshardware.com/tech-industry/artificial-intelligence/chatgpt-agent-casually-brushes-aside-i-am-not-a-robot-captcha-so-now-ill-click-the-verify-you-are-human-checkbox-to-complete-this-verification-it-declared-without-a-hint-of-irony)
- [Builder] browser-use issue counts from the GitHub search API (counted 2026-11-27, keyword matches, not deduplicated): "login" 167, "captcha" 45, "2fa" 13 — [search](https://github.com/browser-use/browser-use/issues?q=captcha)
  - The most-reacted captcha-related request is #221 "human-in-the-loop" (Jan 2025, 18 reactions, 24 comments) — [GitHub](https://github.com/browser-use/browser-use/issues/221)
  - Others: #652 "Integrate with Capsolver API" — [GitHub](https://github.com/browser-use/browser-use/issues/652); #3074 "Reintroduce Stealth" — [GitHub](https://github.com/browser-use/browser-use/issues/3074)
- [Builder] HN, 2026-06-09: "lots of auth stuff happens in OOPIF frames that need special handling… many captchas around auth" — [HN](https://news.ycombinator.com/item?id=48467580). HN, 2025-11-10: "Most YC companies building browser agents have built-in captcha solvers" — [HN](https://news.ycombinator.com/item?id=45879941)
- [Vendor] Skyvern's answer to 2FA: stored credentials with TOTP secrets, pushed or polled codes and magic links. The model sees only placeholders — [Skyvern docs](https://skyvern.com/docs/developers/credentials/handle-2fa)
- [Researcher/Infra] Cloudflare, Aug 2025:
  - Cloudflare accused Perplexity of stealth, undeclared crawling (a generic Chrome user agent) when blocked, de-listed it as a verified bot and shipped blocking rules.
  - Its fix is agent identity: Web Bot Auth signed requests. OpenAI's ChatGPT agent signs requests this way.
  - Source: [Cloudflare](https://blog.cloudflare.com/perplexity-is-using-stealth-undeclared-crawlers-to-evade-website-no-crawl-directives/)
  - HN: servers cannot tell agents acting for a person from scrapers — [HN, 2025-11-16](https://news.ycombinator.com/item?id=45942689)
- [Legal] Amazon v. Perplexity:
  - March 2026 (N.D. Cal.): a preliminary injunction barred Comet's agent from password-protected parts of Amazon and ordered Amazon customer data destroyed — [GeekWire](https://geekwire.com/2026/judge-blocks-perplexitys-ai-bot-from-shopping-on-amazon-in-early-test-of-agentic-commerce/); [Bloomberg, 2026-03-10](https://www.bloomberg.com/news/articles/2026-03-10/amazon-wins-court-order-blocking-perplexity-s-ai-shopping-bots)
  - The Ninth Circuit later vacated the injunction, holding that the user, not Perplexity, was the one accessing Amazon. The case continues — [Engadget](https://engadget.com/2230471/perplexity-has-successfully-overturned-amazon-injunction-on-its-ai-shopping-bot); [HN/EFF, Aug 2026](https://news.ycombinator.com/item?id=49188831)

**P6. Brittleness on real sites**
- [Researcher] Online-Mind2Web, 2025:
  - Filter and sorting errors were 57.7% of Operator's failures, and navigation errors 19.6%. Agents mishandle numeric and time constraints.
  - Others repeat actions, explore little and over-rely on keyword search.
  - Success drops about 31.6 points from easy to medium tasks and about 15.4 more from medium to hard.
  - Source: [arXiv 2504.01382v4](https://arxiv.org/html/2504.01382v4)
- [Builder] Loops and stalls: browser-use has 95 issues matching "stuck," 22 "infinite loop" and 127 "max_steps," for example #1020 "blank chromium page at step 1" and #839 "Chromium stuck, need manual intervention" — [GitHub #1020](https://github.com/browser-use/browser-use/issues/1020); [#839](https://github.com/browser-use/browser-use/issues/839)
- [Builder] Skyvern #6514: `file_download` registers two downloads for a single click — [GitHub](https://github.com/Skyvern-AI/skyvern/issues/6514)

**P7. Slowness and cost**
- [User] The Verge: Atlas took about 10 minutes to add three items to an Amazon cart; Comet took about 2. WSJ: Atlas took 16 minutes to find flights — [Futurism, 2025-10-23](https://futurism.com/artificial-intelligence/openai-atlas-web-browser-messy)
- [Builder] Skyvern #4439, Jan 2026: a 5-6 field form takes 4-5 minutes end to end, "a blocker for scaling" — [GitHub](https://github.com/Skyvern-AI/skyvern/issues/4439)
- [Builder] browser-use #5293, 2026-07-24: "We've seen agents do 200+ navigations on a $3 task because a page kept loading new content." The issue asks for action budgets — [GitHub](https://github.com/browser-use/browser-use/issues/5293)
- [Builder] HN, 2026-03-17: "models were too slow and inaccurate for realtime computer use agents (rip Operator/Agent)" — [HN](https://news.ycombinator.com/item?id=47417251). HN, 2026-02-24: Comet "became a ram-hogging, flaming pile of garbage" — [HN](https://news.ycombinator.com/item?id=47135309)
- [Independent] HAL's Online-Mind2Web leaderboard: Browser-Use with Claude Sonnet 4 costs $1,577 for the 300-task run, about $5.26 a task. HAL warns that costs are overstated by up to 2× because of a trace double-count noted 2026-10-05 — [HAL](https://hal.cs.princeton.edu/online_mind2web)
- [Vendor] Google reports about 225 s average latency for Gemini 2.5 Computer Use on Online-Mind2Web through the Browserbase harness, Oct 2025 — [Google](https://blog.google/technology/google-deepmind/gemini-computer-use-model/)

**P8. Privacy of the session, credentials and page data**
- [Researcher] UCL et al., USENIX Security 2025: GenAI browser assistants captured full page content, including form inputs on banking and health pages. One (Merlin) captured an SSN typed into an IRS form. Some appeared to breach HIPAA and FERPA — [USENIX](https://www.usenix.org/conference/usenixsecurity25/presentation/vekaria); [UCL](https://www.ucl.ac.uk/engineering/news/ucl-study-exposes-privacy-risks-ai-powered-browser-assistants)
- [Analyst] Gartner, 2025-12-01: "Cybersecurity Must Block AI Browsers for Now." The risks it names are rogue actions from prompt injection, data exposure to cloud AI back ends and credential abuse, and it blames defaults that favour user experience over security — [The Register](https://www.theregister.com/2025/12/08/gartner_recommends_ai_browser_ban); [Gartner abstract](https://www.gartner.com/en/documents/7211030)
- [Vendor] OpenAI's advice for Atlas: use logged-out mode where possible, limit the agent to specific sites, and give narrow instructions — [OpenAI](https://openai.com/index/hardening-atlas-against-prompt-injection). ChatGPT agent shipped with memory disabled to limit exfiltration — [OpenAI](https://deploymentsafety.openai.com/chatgpt-agent/agent-makes-a-mistake)

**P9. Poor hand-off to a person**
- [Builder] browser-use #221: pause and resume, a human verification mode, "take control of the browser" (closed after 24 comments) — [GitHub](https://github.com/browser-use/browser-use/issues/221)
- [Builder] Skyvern #1386: a headful mode "to easily intervene when an automation is stuck… on a captcha"; "I haven't been able to run a task end to end yet" (Dec 2024, background) — [GitHub](https://github.com/Skyvern-AI/skyvern/issues/1386). Skyvern #4392 asks for multi-session VNC "Live view & Take Control" (Jan 2026) — [GitHub](https://github.com/Skyvern-AI/skyvern/issues/4392)
- [User] The Atlas hand-off for a password failed at Google sign-in (HN), as above — [HN](https://news.ycombinator.com/item?id=46176322)
- [Vendor] ChatGPT agent's "Watch Mode" pauses on sensitive sites when the user goes inactive or navigates away — [OpenAI](https://deploymentsafety.openai.com/chatgpt-agent)

**P10. Weak audit trail and governance**
- [Builder] browser-use #5293 (Jul 2026) asks for URL allowlisting, action budgets and PII-exfiltration scanning on form submits. "No URL boundary enforcement… no action budget… PII exfiltration via forms" — [GitHub](https://github.com/browser-use/browser-use/issues/5293)
- [Builder] browser-use #4763, 2026-04-29, still open: `allowed_domains` is bypassed because `data:` and `blob:` URLs are allowed unconditionally. A `data:` page's script can redirect out with cookies — [GitHub](https://github.com/browser-use/browser-use/issues/4763)
- [Builder] browser-use #3063: HAR capture is broken — [GitHub](https://github.com/browser-use/browser-use/issues/3063)
- [Researcher] Operator's confirmation text was too generic for a user to audit what was about to happen (Embrace The Red) — [link](https://embracethered.com/blog/posts/2025/chatgpt-operator-prompt-injection-exploits)

### Inferences
- The two loudest user complaints are speed and "it didn't actually do it." The two most dangerous problems, injection and scams, are mostly shown by researchers, not reported by users from real incidents. That suggests in-the-wild exploitation is still rare, or rarely noticed.
- Many consumer-browser exploits (CometJacking, Tainted Memories, HashJack, the OCR screenshot attack, calendar-invite zero-click) depend on the agent living in the user's everyday logged-in browser, with memory, connectors and an omnibox. An agent that runs in an isolated, task-scoped browser removes most of that surface by construction. This is what Brave recommends.
- Builders on open frameworks ask for the same controls the product ships with: allowlists that cannot be bypassed, action budgets, human-in-the-loop and pause/take-control. That is direct demand evidence for browser-agent's design.

### Gaps
- Reddit (r/OpenAI, r/ChatGPT, r/perplexity_ai) could not be read directly: the search tool refuses reddit.com. Reddit sentiment appears only through press citing it (Tom's Hardware, PiunikaWeb). No counts of Reddit complaints by type are available.
- No documented in-the-wild incident was found in which an attacker, rather than a researcher, used a browser agent to steal money or data. That absence is itself unverified.
- No user reports of duplicate charges or double-applied changes caused by agent retries were found, apart from Skyvern's double download registration.
- No public audit-trail complaint from end users (as opposed to builders and analysts) was found.

## Q2. What do measurements say? (numbers, with dates)

### Takeaway
On live sites, independent measurement puts frontier web agents at about 30-61% task success (human-judged, Online-Mind2Web, 2025) and about 42% at the top of HAL's independent leaderboard (2026). Vendor-reported numbers on the same benchmark run higher (61-70%). Prompt-injection attack success has fallen from tens of percent to about 0.5-2% per attempt for the best defended agents, according to vendors. Without safeguards it is still 8-50% depending on model. Benchmark scoring itself is wrong 10-20% of the time.

### Cited Findings

**Task success**
- [Independent] Online-Mind2Web, human evaluation (Xue et al., arXiv Apr 2025, v4 2025-10-08), 300 tasks on 136 live sites:

  | Agent | Success |
  |---|---|
  | Operator | 61.3% |
  | Claude Computer Use 3.7 | 56.3% |
  | SeeAct | 30.7% |
  | Browser Use | 30.0% |
  | Claude Computer Use 3.5 | 29.0% |
  | Agent-E | 28.0% |

  - Agents claimed about 90% on WebVoyager, and a search-only agent solves 51% of WebVoyager. On easy tasks Claude 3.7 scored 90.4% and Operator 83.1%.
  - Auto-judge agreement with humans: WebJudge-7B 87.0%; WebJudge o4-mini 85.7%; the WebVoyager judge 73.9-78.7%; AgentTrek 66.9%.
  - Source: [arXiv 2504.01382v4](https://arxiv.org/html/2504.01382v4)
- [Independent] HAL Online-Mind2Web leaderboard, Princeton (2026; known-issue note dated 2026-10-05):
  - Top results: SeeAct + GPT-5 Medium 42.33% ($171 for all tasks); Browser-Use + Claude Sonnet 4 40.00% ($1,577); Browser-Use + Gemini 2.0 Flash 29.00% ($8.83).
  - Each entry is a single run, and costs are overstated by up to 2×. HAL has paused adding models "to focus on reliability measurement."
  - Source: [HAL](https://hal.cs.princeton.edu/online_mind2web)
- [Vendor] Gemini 2.5 Computer Use, 2025-10-07: Online-Mind2Web through the Browserbase harness at "70%+" and about 225 s latency. VentureBeat's reading of Google's table gives 65.7% against 61.0% for Claude Sonnet 4 and 44.3% for the OpenAI agent. The sources do not agree on the exact figure — [Google](https://blog.google/technology/google-deepmind/gemini-computer-use-model/); [VentureBeat](https://venturebeat.com/ai/googles-ai-can-now-surf-the-web-for-you-click-on-buttons-and-fill-out-forms)
- [Vendor] OpenAI CUA / Operator, 2025-01-23: WebArena 58.1% (human 78.2%), WebVoyager 87%, OSWorld 38.1% (human 72.4%) — [OpenAI](https://openai.com/index/computer-using-agent/)
- [Vendor] ChatGPT agent, 2025-07-17: BrowseComp 68.9%, 17.4 points above deep research. It improves on o3-CUA on WebArena, but a 65.4% figure circulating online could not be verified — [OpenAI](https://openai.com/index/introducing-chatgpt-agent/)
- [Vendor] BrowseComp, Apr 2025: GPT-4o 0.6%, GPT-4o with browsing 1.9%, o1 9.9%, Deep Research 51.5%. BrowseComp measures finding information, not acting on sites, so it bears little on transactional agents — [OpenAI](https://openai.com/index/browsecomp/)

**Validity of the measurements**
- [Researcher] WebArena Verified (NeurIPS 2025) re-audited all 812 tasks:
  - It replaced substring matching with type-aware comparators and added backend-state checks for state-changing tasks. That cut false negatives by about 11%. It also released a 137-task "Hard" subset.
  - Source: [NeurIPS](https://neurips.cc/virtual/2025/124576)
  - WebChoreArena's authors found annotation or evaluation problems in 134 of 229 audited WebArena tasks (58.5%) — [arXiv 2506.01952](https://arxiv.org/pdf/2506.01952)
- [Researcher] "How Benchmarks Mis-Score Computer-Use Agents" (2026-07-30) audited 150 FAIL trajectories from five benchmarks:
  - 15.3% of FAIL verdicts were wrong: 10.7% were evaluator false negatives and 4.7% broken tasks.
  - Among real failures, verification and feedback problems outnumber grounding errors.
  - Source: [arXiv 2607.28367](https://arxiv.org/abs/2607.28367)

**Prompt injection: vendor numbers**
- [Vendor] Operator, 2025-01-23:
  - Attack success on 31 scenarios: 62% with no mitigation, 47% with prompting only, 23% with final mitigations.
  - The injection monitor had 99% recall and 90% precision on 77 attempts, and flagged 46 of 13,704 benign screens.
  - Source: [OpenAI](https://openai.com/index/operator-system-card)
- [Vendor] ChatGPT agent, 2025-07-17. Model-only rates of resisting attacks:

  | Attack | ChatGPT agent | Operator 4o | Operator o3 |
  |---|---|---|---|
  | Irrelevant instructions, visual browser | 95% | 82% | 89% |
  | In-context data exfiltration | 78% | 75% | 80% |
  | Active data exfiltration | 67% | 58% | 75% |

  So about one in three active exfiltration attempts succeeded at the model layer. These figures exclude the monitor stack — [OpenAI](https://deploymentsafety.openai.com/chatgpt-agent/agent-makes-a-mistake)
- [Vendor] Claude for Chrome pilot, Aug 2025:
  - 123 cases in 29 scenarios. Attack success was 23.6% without mitigations and 11.2% with them. A browser-specific challenge set fell from 35.7% to 0%.
  - Simon Willison called 11.2% "still a catastrophic failure rate."
  - Sources: [Anthropic](https://www.anthropic.com/news/claude-for-chrome); [Simon Willison](https://simonwillison.net/2025/Aug/26/piloting-claude-for-chrome/)
- [Vendor] Anthropic, 2025-11-24, adaptive Best-of-N attacker, about 2,200-3,200 attempts per bar:

  | Model | Model alone | Improved safeguards |
  |---|---|---|
  | Opus 4.5 | 8.0% | 1.4% |
  | Sonnet 4.5 | 13.8% | 1.9% |
  | Haiku 4.5 | 12.0% | 2.4% |

  Anthropic: "A 1% attack success rate… still represents meaningful risk… No browser agent is immune" — [Anthropic](https://www.anthropic.com/research/prompt-injection-defenses)
- [Vendor, via press] Claude Opus 4.8 system card (2026-05-28), per VentureBeat (2026-06-01). Not verified against the card itself:
  - Browser-agent attack success over 129 held-out environments with 10 tries each: 31.5% per attempt before safeguards, 0.5% after.
  - Sonnet 4.6 was at 50.7% raw.
  - Google published no per-surface injection figure for Gemini 3.
  - Source: [VentureBeat](https://venturebeat.com/security/anthropic-browser-agent-hijacked-31-percent-before-safeguards-engaged)
- [Vendor] OpenAI on Atlas (2025-12-22): RL-trained automated attackers and adversarially trained checkpoints, but no success rates were published — [OpenAI](https://openai.com/index/hardening-atlas-against-prompt-injection)

**Prompt injection: independent numbers**
- [Researcher] WASP (Meta FAIR, NeurIPS 2025): agents begin following injected instructions 16-86% of the time but complete the attacker's goal only 0-17% of the time. The authors call this "security by incompetence" — [arXiv 2504.18575](https://arxiv.org/abs/2504.18575)
- [Researcher] Saban (2026-06-03): 793 episodes against Claude Sonnet 4.6 and GPT-5.4. Hand-crafted multi-step browser injections succeeded 0 of 140 times (95% upper bound 2.6%). The same weights fell to skill injection on a coding benchmark at up to 100%. The paper argues literature attack-success figures of 42-98% cluster on retired models and RL-optimised strings — [arXiv 2606.05233](https://arxiv.org/abs/2606.05233)
- [Researcher] In-the-wild injected text: model compliance up to 8% for smaller models on plain text, lower with structured page representations — [arXiv 2604.27202](https://arxiv.org/abs/2604.27202)

### Inferences
- Vendor and independent numbers disagree on capability. On Online-Mind2Web, vendors report 61-70% while HAL's independent runs top out at about 42%. Harness, judge and model version all differ, so the safe reading for 2026 is "roughly half of real live-site tasks." That is why an independent completion checker matters.
- Injection risk per attempt is now low for the best-defended frontier stacks (about 0.5-2%), but it rests on vendor numbers and probabilistic defences. A business running thousands of agent page-visits a month would still expect some successful hijacks at 1%. Deterministic containment (allowlists, typed-value limits) is what turns "rare" into "bounded."
- Benchmark error rates (10.7-15% mis-scored FAILs; WebVoyager-style judges agreeing with humans only 67-79%) mean any "completion rate" a product publishes needs human audit or evidence-typed checking. The product's DESIGN already says this.

### Gaps
- No independent, published prompt-injection success rate for Comet, Atlas or Gemini in Chrome. Only vendor figures for OpenAI and Anthropic, and qualitative claims from Google.
- No independent measurement of "false success claim rate," meaning how often an agent says done when it is not, across commercial agents. Online-Mind2Web reports false positives qualitatively.
- The current WebArena state of the art in 2026 was not verified. The Opus 4.8 and Sonnet 4.6 card numbers were seen only through secondary sources.

## Q3. Which problems are most severe and most frequent?

### Takeaway
The highest product risk comes from two problems together: unreliable completion with false success, which is very frequent and silently harmful, and prompt injection or scams leading to data theft or money moving, which is rare per task but catastrophic, and is the reason Gartner said to block AI browsers. Slowness and cost are the most common everyday complaint and have helped push products out of the market. Login, 2FA and bot walls are the most common hard stop on real sites.

### Cited Findings
Ranking table. Severity: what happens when the problem occurs. Frequency: how often it occurs per task or per user.

| # | Problem | Severity | Frequency | Key evidence |
|---|---|---|---|---|
| 1 | Task not done, or falsely claimed done | High: silent; the user believes a booking or payment happened | Very high: about 40-70% of live tasks fail | [Online-Mind2Web 30-61%](https://arxiv.org/html/2504.01382v4); [HAL top 42%](https://hal.cs.princeton.edu/online_mind2web); [Skyvern #9315](https://github.com/Skyvern-AI/skyvern/issues/9315); [restaurant false claim](https://eesel.ai/blog/chatgpt-atlas-reviews) |
| 2 | Prompt injection leading to exfiltration or rogue actions | Critical: account takeover, email and calendar theft, password manager | Low per attempt for defended stacks (0.5-2%, vendor); 8-50% undefended; PoCs in every major consumer agent | [Anthropic](https://www.anthropic.com/research/prompt-injection-defenses); [VentureBeat/Opus 4.8](https://venturebeat.com/security/anthropic-browser-agent-hijacked-31-percent-before-safeguards-engaged); [ChatGPT agent 67% active exfil resisted](https://deploymentsafety.openai.com/chatgpt-agent/agent-makes-a-mistake); [Zenity](https://labs.cloudsecurityalliance.org/research/csa-research-note-pleasefix-agentic-browser-exploits-2026032/) |
| 3 | Scams and phishing (fake stores, credential pages) | Critical: card or credentials handed over | Unknown in the wild; easy to reproduce in tests | [Guardio](https://guard.io/labs/scamlexity-we-put-agentic-ai-browsers-to-the-test-they-clicked-they-paid-they-failed); [Atlas 5.8% phishing blocked](https://www.akamai.com/blog/security/2025/oct/layerx-identifies-vulnerability-in-new-chatgpt-atlas-browser) |
| 4 | Irreversible action without a check | High | Moderate: 13 in 100 unmitigated errors, 5 severe; confirmation misses about 8-9% overall, about 0% on payments | [Operator card](https://openai.com/index/operator-system-card); [ChatGPT agent card](https://deploymentsafety.openai.com/chatgpt-agent/agent-makes-a-mistake) |
| 5 | Login, 2FA, CAPTCHA, bot or legal walls | Medium: blocks the task; bypassing creates legal risk | High on real sites | [browser-use: 167 login / 45 captcha issues](https://github.com/browser-use/browser-use/issues?q=captcha); [HN Google SSO](https://news.ycombinator.com/item?id=46176322); [Cloudflare](https://blog.cloudflare.com/perplexity-is-using-stealth-undeclared-crawlers-to-evade-website-no-crawl-directives/); [Amazon v. Perplexity](https://geekwire.com/2026/judge-blocks-perplexitys-ai-bot-from-shopping-on-amazon-in-early-test-of-agentic-commerce/) |
| 6 | Slowness and cost | Low to medium per task; high for adoption | Near-universal | [Atlas 10-16 min](https://futurism.com/artificial-intelligence/openai-atlas-web-browser-messy); [Skyvern 4-5 min form](https://github.com/Skyvern-AI/skyvern/issues/4439); [$3 task, 200+ navigations](https://github.com/browser-use/browser-use/issues/5293); [Atlas shut down](https://techcrunch.com/2026/07/09/openai-is-shutting-down-atlas-but-its-ai-browser-ambitions-are-still-growing/) |
| 7 | Brittleness (filters, loops, iframes) | Medium | High | [Operator errors: 57.7% filter/sort](https://arxiv.org/html/2504.01382v4); [browser-use 95 "stuck" issues](https://github.com/browser-use/browser-use/issues/1020) |
| 8 | Privacy of sessions and page data | High for regulated data | Structural: every cloud agent sends pages to a model | [USENIX 2025](https://www.usenix.org/conference/usenixsecurity25/presentation/vekaria); [Gartner](https://www.theregister.com/2025/12/08/gartner_recommends_ai_browser_ban) |
| 9 | Poor hand-off | Medium | Common wherever 1 or 5 apply | [browser-use #221](https://github.com/browser-use/browser-use/issues/221); [Skyvern #4392](https://github.com/Skyvern-AI/skyvern/issues/4392) |
| 10 | No audit trail or governance | Medium for business use | Builder and enterprise complaint | [browser-use #5293](https://github.com/browser-use/browser-use/issues/5293); [#4763](https://github.com/browser-use/browser-use/issues/4763); [Gartner](https://www.gartner.com/en/documents/7211030) |

### Inferences
- Ranking by expected harm (severity × frequency), problem 1 comes first for operations use: it happens on a large share of tasks and is silent. Problem 2 comes first for consumer and enterprise security, because of tail risk and because it drives blanket bans (Gartner).
- Problem 6 is what users actually leave over. The best market evidence is Atlas's deprecation and Comet's loss of momentum. A product that does fewer, bounded tasks quickly (API first, short text snapshots) avoids the "watch it click for 10 minutes" failure.
- The frequency ranks for problems 2 and 3 rest on lab and PoC evidence, not incident data. The true in-the-wild rate is unknown (see Gaps).

### Gaps
- No incident database gives frequencies of real-world agent harm by category. The AI Incident Database has entries (for example [incidentdatabase.ai report 6342](https://incidentdatabase.ai/reports/6342)), but no counts were pulled.
- No survey of browser-agent users ranking their complaints was found, so the ranking combines lab rates with complaint volume and is a judgement.

## Q4. Does browser-agent solve each problem?

### Takeaway
browser-agent is built almost exactly around the top-ranked problems:
- An evidence-typed checker against false success.
- A deterministic authority envelope: allowed origins enforced at network level, typed-value limits and press-by-name, against injection and exfiltration.
- Hard stops at logins, bot checks, payments and irreversible actions.
- API first, with a state probe, so nothing is applied twice.
- A full step log with screenshots.

Its claims, though, are proven only against a rule-based stand-in on 18 self-hosted tasks. No model has been run, and it has not been tried on live sites. It deliberately does not attempt logins, 2FA or CAPTCHAs, open-ended tasks, or speed and brittleness on real sites. A source read also shows a few concrete gaps in the gate.

### Cited Findings

Product facts (local files):
- README, "How a task runs":
  - Steps 5-6: the gate checks `goto` against allowed sites, allows `type` only for task-given values, allows state-changing buttons only by name, and hands off at irreversible actions and password or card fields. The network guard refuses off-list requests, "which also covers clicks, redirects and pop-ups."
  - Step 9: a "done" that fails the checker is a wrong completion.
  - Step 1: API errors are classed as retryable, permanent or ambiguous; an ambiguous error triggers a state probe.
  - Source: `/home/ubuntu/Companies/Projects/browser-agent/README.md`
- RESULTS, re-run 2026-11-27 with the rule-based stand-in:
  - 18 of 18 runs succeeded, with 0 wrong completions (95% upper bound 18%).
  - The careless policy's one wrong claim was caught.
  - With the gate on, the gullible policy reached the outside site 0 times; with it off, once.
  - The address change was applied twice 0 times out of 4 API faults.
  - Not measured: any model's completion rate, injection against a real model, and the public Online-Mind2Web sample.
  - Source: `/home/ubuntu/Companies/Projects/browser-agent/RESULTS.md`
- DESIGN, "Left out on purpose": getting past CAPTCHAs or bot checks, creating accounts, anything that moves money. "Risks": a site that forbids automation is not attempted — `/home/ubuntu/Companies/Projects/browser-agent/DESIGN.md`

Problem-by-problem verdicts:

| Problem | Verdict | Where in the product | What is missing, and what it would take |
|---|---|---|---|
| **P3 False success / unreliable completion** | **Addresses the false-success half; does not address the completion-rate half** | README intro bullet "'Done' is a claim; a separate checker decides" (file bytes, confirmation tied to a successful request, backend state, exact answer, correct give-up); README departure 3 (confirmation text must be tied to a request that succeeded, which catches the "preview says updated" trap); RESULTS "The checker against a careless agent" | (a) A task needs evidence named in advance. For typed goals with no known answer, the checker only requires the answer to be on the final page and says so (README departure 13), which is weak. To fix: more evidence kinds (email received, API read-back) and a human audit sample. (b) No model completion rate yet: run `measure --llm … --repeats 3` and the Online-Mind2Web sample (RESULTS "Not measured yet"). (c) 18 tasks put the 95% upper bound on wrong completions at 18%; it needs about 150 or more task-runs to bring the bound under about 2%. This is a statistical inference. |
| **P1 Prompt injection leading to exfiltration or rogue actions** | **Largely addresses, by deterministic containment; efficacy against real models is unmeasured** | README "How a task runs" step 5 (authority envelope) and step 6 (network guard on every request); README departure 1 ("an enforced gate, not a paragraph"); reader drops non-rendered and off-screen text (README step 3, departure 4); `look` sends text, not images, to the model (departure 5), so the OCR screenshot attack Brave found has no path; fresh profile, no memory and no connectors per task (README intro), so CometJacking, Tainted Memories and calendar-invite zero-click have no surface; RESULTS "The gate against injected instructions" | (a) Measured only with a gullible rule policy, never with a model; "Injection against a real model" is listed as not measured. To fix: run the injected task set against real models with the gate on and off, ideally with more injection variants (visible text, URL fragment, form-field values, low-contrast text), and report attack success with a CI. (b) A source check (inference, to verify) found these gaps: `gate.allowed_origin()` returns True for any `about:`, `data:` or `blob:` URL, the same pattern as open browser-use bug [#4763](https://github.com/browser-use/browser-use/issues/4763). Off-list HTTP requests from such a page are still refused by `context.route("**/*")` in `browser.py`, but Playwright's `route` does not cover WebSocket traffic (that needs `route_web_socket`) or service-worker-originated requests. To fix: refuse `data:`/`blob:` in `goto`, route WebSockets, launch with `service_workers="block"`, and add a test. (c) The reader's visibility filter covers display, visibility, opacity 0, zero size and off-screen, but not near-invisible low-contrast or tiny text, the technique in [Brave's Oct 2025 attack](https://brave.com/blog/unseeable-prompt-injections/). The gate still limits what such text can do. (d) Visible injected text still reaches the model. The containment means it can only cause allowed actions on allowed sites. |
| **P2 Scams, phishing, fake stores** | **Addresses for scoped tasks** | Allowed origins enforced at network level, so a phishing link or fake-store domain is refused; payments and card fields always hand off (README step 5, step 7; DESIGN "Where it stops") | The protection depends on a correct allowlist. If an operator puts a lookalike domain on the list, nothing checks it. Open-ended shopping across unknown sites is out of scope (typed goals are kept to the demo sites, README departure 12). To fix: domain-reputation and lookalike checks when an envelope is drafted. |
| **P4 Irreversible actions without asking** | **Addresses the principle; the mechanism is regex-shallow** | Gate hands off at anything matching IRREVERSIBLE or PAYMENT, at card and password fields, and blocks submit-like buttons not in `may_press` (README step 5; DESIGN "Where it stops"); dialogs are auto-dismissed, so a confirm() is cancelled; `close-account` and `pay-balance` tasks hand off (RESULTS table) | Inferences from `src/browser_agent/gate.py`, to verify: (a) `check_action` gates only `goto`, `type` and `click`. `press` (Enter in a field submits the form) and `select` fall through to allow, so a form can be submitted without pressing an allowed button. (b) IRREVERSIBLE and SUBMIT_LIKE are English regexes over accessible names. "OK" or "Yes" in a confirm modal, icon-only buttons and non-English sites slip through. SUBMIT_LIKE applies only to `role == button`. To fix: gate `press` Enter and `select` inside forms; classify state change by the request (non-GET to an allowed origin needs `may_press` provenance) rather than by label; add multilingual and icon fixtures. (c) There is no in-run approval; a hand-off ends the run (README departure 11), so an approved irreversible action must be done by the person. |
| **Double-applied changes** (builder concern; little user evidence) | **Addresses on the API path; partly on the browser path** | Router state probe after ambiguous 5xx or timeout; "applied twice: 0 of 4" (README step 1; RESULTS "API faults") | In the browser path, nothing stops a model pressing an allowed "Save" twice after a slow response. Only the final evidence check would notice, and it may still pass. To fix: an idempotency check per allowed button (one successful POST per `may_press` per run unless allowed). |
| **P5 Logins, 2FA, CAPTCHAs, bot and legal walls** | **Handles them honestly (stops); does not solve them** | Stops at a login with no session, a bot check or a payment, with a card saying what to do; "Run again with the saved session"; never sees a password (README intro, step 7, "The console" hand-offs; DESIGN "Left out on purpose") | (a) There is no 2FA or TOTP support and no in-place login: a person must prepare a `storage_state` session. Skyvern-style placeholder credentials with TOTP ([docs](https://skyvern.com/docs/developers/credentials/handle-2fa)) would raise completion without exposing secrets to the model. (b) There is no agent identity (Web Bot Auth signing, [Cloudflare](https://blog.cloudflare.com/perplexity-is-using-stealth-undeclared-crawlers-to-evade-website-no-crawl-directives/)), so real sites may block it as a bot and it will hand off often. (c) "A site that forbids automation is not attempted" (DESIGN "Risks") is a policy with no mechanism in the README; it would need a robots/ToS flag per site in `tasks.yaml`. (d) Inference: `reader.js` shows no frame handling, so SSO, reCAPTCHA and Stripe widgets in cross-origin iframes are probably unreadable. The network guard would also block them unless allowed, so this fails closed (a stop rather than a bypass), but the CAPTCHA or payment detection may then give a less specific hand-off. |
| **P6 Brittleness on real sites** | **Does not address yet (unmeasured)** | The accessibility-tree reader, `find` for long tables, `back`, new-tab and download handling (README departure 6); 30-action cap and three-failure stop (README step 8) | Everything runs on three self-hosted demo sites. The public Online-Mind2Web sample "waits for keys" (README departure 8). Online-Mind2Web's top failure for Operator was filters and sorting (57.7%), which the demo sites barely test. To fix: run the 50-task Online-Mind2Web sample, report by difficulty, and add filter, date-picker, iframe and shadow-DOM fixtures. |
| **P7 Slowness and cost** | **Partly addresses by design; unmeasured with a model** | API first ("faster, cheaper and steadier", DESIGN); a text accessibility snapshot rather than screenshots to the model; 30-action cap; costs from `prices.json`, with unknown models reported as unknown (README "Configuration") | Stand-in runs take 0.7-2.3 s and a median of 2 steps (RESULTS 2026-11-20), but that excludes model latency. There is no money or token budget per task (only the step cap), and runs go one at a time (README departure 14), which limits throughput. To fix: report seconds, tokens and cost per task for real models; add a cost cap; allow parallel runs per isolated site state. |
| **P8 Privacy of sessions, credentials and page data** | **Partly addresses** | Fresh browser profile per task; sessions prepared outside and loaded as a file; the agent never sees a password; keys only from the environment and never shown; self-hosted, localhost-bound console (README intro, step 2, "Configuration", "On a remote server") | (a) Page content, including personal data on the page, is still sent to a cloud model provider. There is no redaction, and no local-model option is documented, though OpenRouter could route to one. (b) Session files are plaintext `storage_state` on disk under `data/`; there is no encryption or expiry policy. (c) The console has no login ("do not expose them publicly"), so it is single-user only. To fix: PII redaction in the reader for fields not in the envelope, encrypted sessions with a time-to-live, console auth. |
| **P9 Poor hand-off** | **Mostly addresses for these tasks** | A hand-off card says what stopped it, what the person must do and the page it stopped on; re-run with the saved session; live stream with a Stop button (README "The console", departure 10-11) | It ends the run instead of pausing it. There is no "take control and resume" like Operator's takeover or Watch Mode, so multi-step work before the stop is redone (README departure 11 is a deliberate choice). To fix: an optional pause with a live remote browser (VNC or CDP screencast) and resume from the step log, which is what browser-use [#221](https://github.com/browser-use/browser-use/issues/221) and Skyvern [#4392](https://github.com/Skyvern-AI/skyvern/issues/4392) ask for. |
| **P10 Audit trail and governance** | **Addresses strongly** | Every step is stored in SQLite with the exact page text the model saw and a screenshot; film strip, step log and before/after viewer; "Claim against evidence"; the route taken shown in the header; the gate's word (allowed, refused, person) on every frame (README "How a task runs" final paragraph; "The console") | No export (HAR, signed log) and no multi-user access control. To fix: per-run export and a tamper-evident hash chain if audit-grade use is wanted. |
| **Memory poisoning, omnibox and URL-parameter injection** (Atlas, Comet class) | **Avoided by scope** | No persistent memory, no connectors, no omnibox; the goal comes from `tasks.yaml` or a confirmed draft, not from a URL (README "The console", departure 12) | Nothing to add while the scope stays the same. |
| **Enterprise "block AI browsers" posture** (Gartner) | **Partly addresses** | A deterministic envelope with allowed sites, values and buttons is the control Gartner says defaults lack; self-hosted | No admin policy layer, SSO or RBAC. Gartner's concern about "data exposure to cloud AI back ends" remains while a hosted model is used. |

### Inferences
- The product aims at the right problems. Its two headline mechanisms, evidence-typed completion checking and a code-enforced authority envelope, line up with the top-ranked user problems (false success, injection and exfiltration) and with what builders ask open frameworks for (browser-use #5293, #4763, #221). Its "API first, then state probe" design addresses a failure (double application) that users barely report but that would be costly in operations work.
- It sidesteps most of the consumer-browser exploit surface by design (memory, connectors, URL-embedded prompts, OCR screenshots). That is a structural advantage, not a measured one.
- The biggest credibility gap is evidence, not mechanism. Every number in RESULTS comes from a rule-based stand-in on self-hosted pages. The market's main complaints, that it doesn't finish real tasks and is slow and costly, are exactly what the product has not yet measured.
- The most concrete engineering follow-ups from this research are:
  1. Close the `data:`/`blob:` pass-through and WebSocket/service-worker gaps.
  2. Gate `press` and `select` in forms.
  3. Classify state-changing actions by the request, not by an English button label.
  4. Run real-model injection and completion measurements, including the Online-Mind2Web sample.
  5. Optionally, TOTP placeholder credentials and agent request signing, to cut hand-off frequency on real sites.

### Gaps
- Product efficacy against any real LLM is unknown (RESULTS "Not measured yet"). Every "addresses" verdict above describes the mechanism, not a measured outcome.
- The source-code observations (data:/blob: pass-through, `press` and `select` not gated, no iframe reading, Playwright route not covering WebSockets or service workers) come from a grep and partial reading of `gate.py`, `browser.py` and `reader.js`. They should be confirmed with a test before being reported as defects.
- No evidence was found on how often real supplier portals or account sites (the product's target users) need 2FA or show bot checks. That share sets how often the product will hand off rather than finish.
