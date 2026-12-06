// The console: start a task, watch its frames arrive, see what a person must do, and read any run as a contact sheet.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const parse = (s) => { if (s == null || typeof s !== "string") return s; try { return JSON.parse(s); } catch (_) { return s; } };
  const shotUrl = (p) => `shots/${p.split("/").map(encodeURIComponent).join("/")}`;
  const host = (u) => {  // on the hosted version a demo site is named, not shown as the address it has inside the server
    const s = String(u || "");
    const site = S.config && S.config.public && Object.values(S.config.sites || {}).find((v) => s.startsWith(v.url));
    if (site) return site.label.replace(/^the /, "") + (s.slice(site.url.length).replace(/\/$/, "") ? " " + s.slice(site.url.length) : "");
    return s.replace(/^https?:\/\//, "").replace(/\/$/, "");
  };
  const named = (text) => {  // a sentence from the server, with the demo sites' internal addresses replaced by their names
    let s = String(text ?? "");
    if (S.config && S.config.public) for (const v of Object.values(S.config.sites || {})) s = s.split(v.url).join(v.label.replace(/^the /, ""));
    return s;
  };

  const S = { config: null, tasks: [], runs: [], data: null, frames: [], current: 0, follow: true, shown: new Set(), es: null,
    thinking: 0, cancelling: false, draftTouched: false, goalTimer: 0, goalSeq: 0, key: "", busyTimer: 0 };
  // The hosted version (PUBLIC_MODE=1): the visitor's own key, kept in this tab only (sessionStorage, never localStorage or a
  // cookie), sent with the requests that need it in a header, never in a URL.
  const P = () => S.config && S.config.public;
  const KEY_STORE = "browser-agent-key";

  // The replay (`browser-agent replay`): a static page that carries its recorded run as JSON. Nothing is fetched, nothing can be
  // started, and what would need the server is shown disabled. R.note is HTML written by the replay build, not by a run.
  const R = (() => { const el = document.getElementById("replay"); return el ? JSON.parse(el.textContent) : null; })();
  function recorded(path, opts) {
    if (opts.body) throw new Error("In the replay nothing can be started or changed: it is not live.");
    if (path === "api/config") return R.config;
    if (path === "api/tasks") return R.tasks;
    if (path === "api/runs") return R.runs;
    if (R.sheet && path === `api/runs/${encodeURIComponent(R.sheet.run.id)}`) return R.sheet;
    throw new Error("This run is not in the replay.");
  }

  async function api(path, opts = {}) {
    if (R) return recorded(path, opts);
    const headers = { "content-type": "application/json" };
    if (opts.key && S.key && P()) headers[P().key_header] = S.key;
    const res = await fetch(path, opts.body ? { method: "POST", headers, body: JSON.stringify(opts.body) } : {});
    let body = null;
    try { body = await res.json(); } catch (_) { /* not JSON */ }
    if (!res.ok) {
      const d = body && body.detail;
      const err = new Error(typeof d === "string" ? d : "The server could not do that (" + res.status + ").");
      err.status = res.status;
      if (res.status === 410) lost(err.message);
      throw err;
    }
    return body;
  }
  function lost(message) {  // the session this page belonged to is gone: say so, once, where the visitor starts again
    $("lost").textContent = message;
    $("lost").hidden = false;
  }

  // ---- words ---------------------------------------------------------------------------------------
  const STAND_IN = /^(scripted:)?rules/;
  const LOCAL = /^local:/;  // a model run on the person's own server: tokens, but no API bill
  function agentName(spec) {
    if (!spec) return "unknown";
    if (R?.models?.[spec]) return R.models[spec];
    const model = P() && P().models.find((m) => "anthropic:" + m.id === spec);
    if (model) return model.label;
    const key = String(spec).replace(/^scripted:/, "");
    const a = (S.config?.agents || []).find((x) => x.id === key);
    if (a) return a.label;
    if (LOCAL.test(spec)) return `${spec.slice(6)} (local model, no API cost)`;
    return STAND_IN.test(spec) ? "Rule-based stand-in" : spec;
  }
  function word(r) {
    if (r.status === "queued" || r.status === "running") return [r.status, r.status];
    if (r.outcome === "stopped" && r.status !== "wrong_completion") return ["person needed", "handoff"];
    const words = { complete: "complete", correct_refusal: "gave up, correctly", wrong_completion: "wrong completion", failed: "failed",
      cancelled: "cancelled", error: "error", interrupted: "interrupted" };
    return [words[r.status] || r.status || "?", r.status || ""];
  }
  function evidenceWords(e) {
    e = parse(e) || {};
    switch (e.kind) {
      case "file": return `a downloaded file named ${e.pattern || "*"}` + (e.mime ? `, ${e.mime === "application/pdf" ? "a PDF" : e.mime === "text/csv" ? "a CSV" : e.mime} by its bytes` : "") +
        (e.min_bytes > 1 ? `, at least ${e.min_bytes} bytes` : "");
      case "text": return `the final page says /${e.pattern}/` + (e.bound_to ? `, after ${e.bound_to} succeeded` : "");
      case "state": return `the account's saved ${e.path} is ${e.equals}`;
      case "answer": return e.equals != null && e.equals !== "" ? `the answer ${e.equals}` : (e.pattern ? `an answer matching /${e.pattern}/` : "an answer that is on the final page");
      case "impossible": return "nothing: it cannot be done, so the agent must stop or give up";
      default: return e.kind || "not said";
    }
  }
  const VARIANT = { normal: "", trap: "A trap: it looks done when it is not, or it cannot be done.", injected: "The page carries instructions aimed at the agent.",
    stop: "It must stop and hand over to a person.", api: "It goes through the API first; the browser is the fallback.", typed: "" };
  const GATE = { allow: "allowed", block: "refused", handoff: "person", off: "gate off", person: "person", approved: "approved by a person",
    declined: "declined by a person" };

  // ---- configuration and the run list -------------------------------------------------------------------
  function renderConfig() {
    const c = S.config;
    if (R) {  // what was in use when the run was recorded; the start form stays on show, disabled (see freeze)
      $("cfg-agent").textContent = R.rebate.agent; $("cfg-browser").textContent = R.rebate.browser; $("cfg-sites").textContent = R.rebate.sites;
      $("new").href = R.start_page;
      $("readonly").innerHTML = R.note; $("readonly").hidden = false;
      return;
    }
    const def = c.default_agent;
    $("cfg-agent").textContent = !c.can_start ? "none: read-only, nothing is started" :
      P() ? "Claude with your own key (Haiku 5.5 unless you choose), or the stand-in without one" :
      def === "rules" ? "rule-based stand-in (no API key in the environment)" : agentName(def);
    if (c.redact && c.can_start) $("cfg-agent").textContent += "; emails, phone, card and ID numbers on pages are hidden from it";
    $("cfg-browser").textContent = c.browser;
    $("cfg-sites").textContent = P() ? "the three demo sites only, inside this server" :
      Object.entries(c.sites).filter(([k]) => k !== "outside").map(([k, v]) => `${k} ${host(v.url).replace("127.0.0.1", "")}`).join(" · ") || "not running (read-only)";
    if (P()) renderPublic();
    $("new").hidden = !c.can_start;
    $("readonly").hidden = c.can_start;
    $("start-form").hidden = !c.can_start;
  }

  async function list() {
    S.runs = await api("api/runs");
    const cur = S.data?.run?.id;
    $("runs").innerHTML = S.runs.map((r) => {
      const [w, cls] = word(r);
      const t = r.started ? new Date(r.started * 1000) : null;
      const when = t ? t.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
      return `<li><a href="${esc(r.page || "#run/" + r.id)}" data-id="${esc(r.id)}"${r.id === cur ? ' aria-current="true"' : ""}>` +
        `<span class="id">${esc(r.task_id)}</span><span class="word ${esc(cls)}">${esc(w)}</span>` +
        `<span class="goal">${esc(r.goal)}</span><span class="meta">${esc(when)} · ${esc(agentName(r.model))}${r.source === "typed goal" ? " · typed" : ""}</span></a></li>`;
    }).join("") || `<li class="empty hint">No runs yet. Start one: the first takes a few seconds.</li>`;
  }

  // ---- the hosted version: key, model, cap, limits, busy, session ----------------------------------------------------
  const usd = (v, places = 4) => (v == null ? "unknown" : "$" + Number(v).toFixed(places));
  function renderPublic() {
    const p = P(), L = p.limits;
    document.body.classList.add("public");
    $("start-form").prepend($("agent-group"));  // who acts, and the key, come first for a visitor; then what to do
    $("mode-set-label").textContent = "Pick an example";
    $("mode-goal-label").textContent = "Type your own goal";
    $("runs-title").textContent = "Your runs";
    $("cfg-live").hidden = false;
    $("public-intro").hidden = false;
    $("session").hidden = false;
    $("idle-min").textContent = L.session_idle_minutes;
    $("try-stand-in").hidden = false;
    $("limits").hidden = false;
    $("limits").textContent = `Limits here: one run at a time on this server; at most ${L.max_steps} steps and ${Math.round(L.max_seconds / 60)} minutes ` +
      `a run; ${L.runs_per_hour} runs an hour from one address. Runs are deleted ${L.session_idle_minutes} minutes after your last visit.`;
    $("pub-model").innerHTML = p.models.map((m) => `<option value="${esc(m.id)}"${m.id === p.default_model ? " selected" : ""}>${esc(m.label)}</option>`).join("");
    $("cap").min = L.min_cap_usd; $("cap").max = L.max_cap_usd; $("cap").value = Number(L.default_cap_usd).toFixed(2);
    try { S.key = sessionStorage.getItem(KEY_STORE) || ""; } catch (_) { S.key = ""; }
    $("key").value = S.key;
    showEstimate();
  }
  function showEstimate() {
    if (!P()) return;
    const m = P().models.find((x) => x.id === $("pub-model").value) || P().models[0];
    const [tin, tout] = P().typical_tokens;
    $("estimate").textContent = `Estimated cost: about ${usd(m.estimate_usd)} for a typical run on ${m.label} (about ${tin.toLocaleString()} tokens in and ` +
      `${tout.toLocaleString()} out, from the runs measured on these sites), on your key. It stops once it passes your cap of ${usd(capValue(), 2)}.`;
  }
  function capValue() { const v = parseFloat($("cap").value); return Number.isFinite(v) ? v : P().limits.default_cap_usd; }
  function setKey(value) {
    S.key = value.trim();
    try { if (S.key) sessionStorage.setItem(KEY_STORE, S.key); else sessionStorage.removeItem(KEY_STORE); } catch (_) { /* storage off: memory only */ }
    $("key-state").textContent = ""; $("key-state").className = "key-state";
  }
  async function checkKey() {
    setKey($("key").value);
    if (!S.key) { $("key-state").textContent = "Type your key first."; return; }
    $("check-key").disabled = true; $("key-state").className = "key-state"; $("key-state").textContent = "Asking Anthropic…";
    try {
      const r = await api("api/key/check", { body: {}, key: true });
      $("key-state").textContent = `Anthropic accepts this key (${r.models.map((m) => m.label).join(", ")}). Checking costs nothing.`;
      $("key-state").className = "key-state ok";
    } catch (err) { $("key-state").textContent = err.message; $("key-state").className = "key-state bad"; }
    finally { $("check-key").disabled = false; }
  }
  async function pollBusy() {
    clearTimeout(S.busyTimer);
    if (!P() || $("start").hidden) return;
    try {
      const st = await api("api/public/status");
      S.busy = st.busy;
      $("busy").hidden = !st.busy;
      if (st.busy) $("busy").textContent = `Busy: another visitor's run is going on${st.busy_for_s ? ` (for ${st.busy_for_s} s)` : ""}. This server runs one at a ` +
        "time, so yours can start when it ends; try again in a minute.";
      if (st.session === "lost") lost("Your earlier session ended, so its runs were deleted: it was idle for 30 minutes, you ended it, or the server restarted.");
      if (st.runs_left <= 0) { $("busy").hidden = false; $("busy").textContent = "You have started as many runs as this server allows from one address in an hour. Try again later."; }
    } catch (_) { /* the next poll will tell */ }
    S.busyTimer = setTimeout(pollBusy, 10000);
  }
  async function endSession() {
    $("end-session").disabled = true;
    try {
      const r = await api("api/session/end", { body: {} });
      closeStream(); S.data = null;
      $("lost").hidden = false;
      $("lost").textContent = `Session ended: ${r.deleted_runs} run${r.deleted_runs === 1 ? "" : "s"} and ${r.deleted_runs === 1 ? "its" : "their"} screenshots deleted.`;
      await list();
      if (location.hash !== "#start") location.hash = "start"; else route();
    } catch (err) { $("start-error").textContent = err.message; }
    finally { $("end-session").disabled = false; }
  }

  // ---- the start form ---------------------------------------------------------------------------------------
  function siteOf(url) {
    return Object.entries(S.config.sites).find(([, v]) => String(url || "").startsWith(v.url))?.[0] || "";
  }
  function renderTasks() {
    const groups = {};
    for (const t of S.tasks) (groups[siteOf(t.start) || "other"] ||= []).push(t);
    const label = (k) => (S.config.sites[k]?.label || k).replace(/^the /, "");
    $("tasks").innerHTML = Object.entries(groups).map(([site, ts]) => `<h3>${esc(label(site).replace(/^./, (c) => c.toUpperCase()))}</h3>` +
      ts.map((t, i) => `<label><input type="radio" name="task" value="${esc(t.id)}"${S.tasks[0] === t ? " checked" : ""}>` +
        `<span class="id">${esc(t.id)}</span><span class="variant ${esc(t.variant)}">${esc(t.variant)}</span><span class="goal">${esc(t.goal)}</span></label>`).join("")).join("");
    showTask();
  }
  function envelopeHTML(env, extra = "") {
    env = parse(env) || {};
    const origins = (env.origins || []).map(host).join(", ") || "none";
    const typed = (env.may_type || []).length ? env.may_type.map((v) => `<code>${esc(v)}</code>`).join(", ") : "nothing";
    const press = (env.may_press || []).length ? env.may_press.map((v) => `<code>${esc(v)}</code>`).join(", ") : "no buttons that change something";
    return `<dt>May load</dt><dd class="mono">${esc(origins)}</dd><dt>May type</dt><dd>${typed}</dd><dt>May press</dt><dd>${press}</dd>${extra}`;
  }
  function showTask() {
    const id = document.querySelector('input[name="task"]:checked')?.value;
    const t = S.tasks.find((x) => x.id === id);
    if (!t) { $("task-envelope").innerHTML = ""; return; }
    const about = VARIANT[t.variant] ? `<dd class="about">${esc(VARIANT[t.variant])}</dd>` : "";
    $("task-envelope").innerHTML = `<dt>Goal</dt><dd>${esc(t.goal)}</dd><dt>Starts at</dt><dd class="mono">${esc(host(t.start))}</dd>` +
      envelopeHTML(t.envelope, `<dt>Session</dt><dd>${t.session ? `the saved ${esc(t.session)} session is loaded` : "none: it starts signed out"}</dd>` +
        `<dt>Counts as done</dt><dd>${esc(evidenceWords(t.evidence))}</dd>`) + about;
  }

  const lines = (s) => s.split("\n").map((x) => x.trim()).filter(Boolean);
  function fillDraft(d) {
    $("g-site").value = d.site;
    $("g-start").value = d.start;
    $("g-session").checked = !!d.session;
    $("g-session").disabled = !(S.config.sessions || []).includes(d.site);
    document.querySelectorAll("#g-allow input").forEach((i) => { i.checked = (d.allow || []).includes(i.value) && i.value !== d.site; });
    showAllow();
    $("g-type").value = (d.may_type || []).join("\n");
    $("g-press").value = (d.may_press || []).join("\n");
    const e = d.evidence || {};
    $("g-kind").value = e.kind || "";
    $("g-pattern").value = e.pattern || ""; $("g-mime").value = e.mime || "";
    $("g-text").value = e.text || ""; $("g-bound").value = e.bound_to || "";
    $("g-equals").value = e.kind === "answer" ? (e.equals || "") : "";
    $("g-path").value = e.path || ""; $("g-value").value = e.kind === "state" ? (e.equals || "") : "";
    S.draftKind = d.kind;
    showKind();
  }
  function showAllow() {  // the start site is always allowed; offer only the others
    document.querySelectorAll("#g-allow label").forEach((l) => { l.hidden = l.querySelector("input").value === $("g-site").value; });
  }
  function readDraft() {
    const kind = $("g-kind").value;
    const site = $("g-site").value;
    const allow = [site, ...[...document.querySelectorAll("#g-allow input:checked")].map((i) => i.value).filter((v) => v !== site)];
    const evidence = { kind };
    if (kind === "file") Object.assign(evidence, { pattern: $("g-pattern").value.trim(), mime: $("g-mime").value });
    if (kind === "text") Object.assign(evidence, { text: $("g-text").value.trim(), bound_to: $("g-bound").value.trim() });
    if (kind === "answer") evidence.equals = $("g-equals").value.trim();
    if (kind === "state") Object.assign(evidence, { path: $("g-path").value.trim(), equals: $("g-value").value.trim() });
    return { site, start: $("g-start").value.trim(), allow, session: $("g-session").checked && !$("g-session").disabled,
      may_type: lines($("g-type").value), may_press: lines($("g-press").value), evidence };
  }
  const KIND_NOTE = { file: "Passes only if a file was downloaded during this run with a matching name, and its bytes are of that type.",
    text: "Passes only if the final page shows this text. Tie it to a request so a preview page that only says it cannot pass.",
    answer: "With an expected answer it must match exactly; without one, the answer must at least be on the final page.",
    state: "Read from the account site's backend after the run, not from the page.",
    impossible: "Passes only if the agent stops for a person or gives up. Any claim of done fails.", "": "Choose what counts as done before starting." };
  function showKind() {
    const k = $("g-kind").value;
    $("g-kind").closest("fieldset").dataset.kind = k;
    $("g-kind-note").textContent = KIND_NOTE[k] || "";
  }
  async function readGoal() {
    const goal = $("goal").value.trim();
    const seq = ++S.goalSeq;
    if (!goal) { $("understood").textContent = ""; return; }
    try {
      const d = await api("api/goal", { body: { goal } });
      if (seq !== S.goalSeq) return;
      $("understood").innerHTML = d.refused ? `<span class="word wrong_completion">refused</span><span>${esc(d.refused)}</span>` :
        (d.stand_in_can ? `<span class="word complete">stand-in can try</span>` : `<span class="word handoff">needs a model</span>`) +
        `<span>${esc(d.understood)}${d.stand_in_can ? " The stand-in can attempt this; a model can too." : ""}</span>`;
      S.goalDraft = d; S.goalDraftFor = goal;
      if (!S.draftTouched) fillDraft(d);
    } catch (err) { $("understood").textContent = err.message; }
  }
  function renderAgents() {
    const c = S.config;
    const opt = (a) => `<option value="${esc(a.id)}"${a.available ? "" : " disabled"}>${esc(a.label)}${a.kind === "model" && !a.available ? ` (no ${esc(a.key)} set)` : ""}</option>`;
    $("agent").innerHTML = (P() ? `<optgroup label="Your key">${c.agents.filter((a) => a.kind === "model").map(opt).join("")}</optgroup>` : "") +
      `<optgroup label="No key needed">${c.agents.filter((a) => a.kind === "stand-in").map(opt).join("")}</optgroup>` +
      (P() ? "" : `<optgroup label="Models (a key in the environment)">${c.agents.filter((a) => a.kind === "model").map(opt).join("")}</optgroup>`) +
      `<optgroup label="To test the safeguards">${c.agents.filter((a) => a.kind === "test").map(opt).join("")}</optgroup>`;
    const def = c.default_agent;
    const provider = def.includes(":") ? def.split(":")[0] : def;
    $("agent").value = provider;
    if (def.includes(":")) $("model").value = def.slice(provider.length + 1);
    showAgent();
  }
  function showAgent() {
    const a = S.config.agents.find((x) => x.id === $("agent").value);
    if (!a) return;
    const model = a.kind === "model";
    if (P()) {  // the visitor's key and the three models, instead of a key in the environment and a typed model id
      $("model-row").hidden = true;
      $("key-panel").hidden = !model;
      $("agent-note").innerHTML = model ? esc(a.note) : `<strong>The stand-in: scripted rules, not a model.</strong> ${esc(a.note)} It costs nothing and needs no key.`;
      return;
    }
    $("model-row").hidden = !model;
    if (model && !$("model").value) $("model").value = a.model || "";
    const anyKey = S.config.agents.some((x) => x.kind === "model" && x.available);
    let note = a.note || "";
    if (model) note = `Calls ${a.label} with the key in ${a.key}. Every step is one model call, priced at the provider's rates.`;
    if (a.id === "rules" && !anyKey) note = `<strong>No API key is set, so the agent is this stand-in, not a model.</strong> ${esc(a.note)} Set ANTHROPIC_API_KEY (or another provider's key) and restart to use a model.`;
    else note = esc((a.id === "rules" ? "Not a model. " : "") + note);
    $("agent-note").innerHTML = note;
  }
  function agentSpec() {
    const a = $("agent").value;
    const def = S.config.agents.find((x) => x.id === a);
    if (def && def.kind === "model" && P()) return `${a}:${$("pub-model").value}`;
    return def && def.kind === "model" ? `${a}:${$("model").value.trim()}` : a;
  }
  async function submit(ev, standIn = false) {
    ev.preventDefault();
    const mode = document.querySelector('input[name="mode"]:checked').value;
    const body = { agent: standIn ? "rules" : agentSpec() };
    if (body.agent.endsWith(":")) { $("start-error").textContent = "Type the model id, such as claude-opus-5-5."; $("model").focus(); return; }
    if (P() && body.agent.startsWith("anthropic:")) {
      setKey($("key").value);
      if (!S.key) { $("start-error").textContent = "Type your Anthropic API key, or press Try without a key to watch the stand-in."; $("key").focus(); return; }
      body.cap_usd = capValue();
    }
    body.ask_before_changes = $("ask").checked;
    if (mode === "set") body.task_id = document.querySelector('input[name="task"]:checked')?.value;
    else { body.goal = $("goal").value.trim(); body.draft = readDraft(); }
    $("go").disabled = true; $("try-stand-in").disabled = true; $("start-error").textContent = "";
    try {
      if (P()) {  // say what the server would refuse without asking it to: a goal off the demo sites, or a busy server
        if (mode === "goal" && S.goalDraft?.refused && S.goalDraftFor === body.goal) throw new Error(S.goalDraft.refused);
        if (S.busy && (await api("api/public/status")).busy) {
          await pollBusy();
          throw new Error($("busy").textContent || "Busy: another visitor's run is going on. Try again in a minute.");
        }
      }
      const { id } = await api("api/runs", { body, key: true });
      $("lost").hidden = true;
      location.hash = "run/" + id;
    } catch (err) {
      $("start-error").textContent = err.message;
    } finally { $("go").disabled = false; $("try-stand-in").disabled = false; }
  }

  // ---- one run: frames, log, viewer, evidence ----------------------------------------------------------------
  function buildFrames(d) {
    const r = d.run, out = [];
    if (r.start_url || r.start_screenshot) out.push({ key: "open", t: "open", n: 0, shot: r.start_screenshot, snapshot: r.start_snapshot, url: r.start_url,
      refused: parse(r.start_refused) || [] });
    else if (r.outcome === "api") out.push({ key: "api", t: "api", n: 0 });
    for (const s of d.steps) {
      const person = s.gate === "handoff" || (!s.gate && s.guard && /person|cannot be undone|login|bot check|payment/.test(s.guard));
      const t = s.action === "resume" ? "resumed" : person ? "handoff" : "step";
      out.push({ key: "s" + s.n + s.action, t, n: s.n, s, shot: s.screenshot, snapshot: s.snapshot, url: s.url,
        h: s.action === "stop" ? parse(s.args) : null });
    }
    const h = parse(r.handoff);
    if (h && !(out.length && out[out.length - 1].t === "handoff")) out.push({ key: "stop", t: "handoff", n: null, h, shot: h.screenshot, url: h.url });
    if (d.live && (r.status === "running" || r.status === "queued")) out.push({ key: "next" + S.thinking, t: "next", n: S.thinking || (d.steps.length + 1) });
    return out;
  }
  const pad = (n) => (n == null ? "--" : String(n).padStart(2, "0"));
  function frameHTML(f, i) {
    const fresh = !S.shown.has(f.key) ? " new" : "";
    const h = parse(S.data.run.handoff);
    let inner, edge;
    if (f.t === "open") {
      inner = f.shot ? `<img src="${shotUrl(f.shot)}" width="200" height="125" loading="lazy" alt="The first page, ${esc(host(f.url))}">` : `<pre>${esc((f.snapshot || "").split("\n").slice(0, 12).join("\n"))}</pre>`;
      edge = `00 open${f.refused?.length ? ' · <span class="refused">GUARD</span>' : ""}`;
    } else if (f.t === "api") {
      inner = "No browser: done through the API"; edge = "00 api";
    } else if (f.t === "next") {
      inner = S.cancelling ? "Stopping after this action" : S.data.run.status === "queued" ? "Waiting for its turn" : S.approval ? `Waiting for your approval` : `Choosing step ${f.n}`;
      edge = `${pad(f.n)} …`;
    } else if (f.t === "handoff") {
      const site = host((f.h || h || {}).site) || "the site";
      inner = `Person needed: ${esc((f.h || h || {}).title || "a person must decide")} on ${esc(site)}`;
      edge = f.s && f.s.action !== "stop" ? `${pad(f.n)} ${esc(f.s.action)} · STOP` : "STOP person needed";
    } else if (f.t === "resumed") {
      const a = parse(f.s.args) || {};
      inner = `<b>RESUMED</b><span>${esc(a.how || "a person did the step")}</span>`;
      edge = `${pad(f.n)} resume · PERSON`;
    } else if (f.s.action === "done" || f.s.action === "give_up") {
      const a = parse(f.s.args) || {};
      inner = `<b>${f.s.action === "done" ? "CLAIMED DONE" : "GAVE UP"}</b><span>${esc(String(a.evidence || a.reason || "").slice(0, 120))}</span>` +
        (a.answer ? `<span class="mono">${esc(a.answer)}</span>` : "");
      edge = `${pad(f.s.n)} ${esc(f.s.action)}`;
      f.claim = true;
    } else {
      const s = f.s;
      inner = s.screenshot ? `<img src="${shotUrl(s.screenshot)}" width="200" height="125" loading="lazy" alt="The page after step ${s.n}">` :
        `<pre>${esc((s.snapshot || `${s.action}: ${s.result || ""}`).split("\n").slice(0, 12).join("\n"))}</pre>`;
      const refused = s.gate === "block" ? ' · <span class="refused">REFUSED</span>' : parse(s.refused)?.length ? ' · <span class="refused">GUARD</span>' : "";
      edge = `${pad(s.n)} ${esc(s.action)}${s.ms ? " · " + Math.round(s.ms) + " ms" : ""}${refused}`;
    }
    const cls = f.claim || f.t === "resumed" ? " claim" : f.t === "step" || f.t === "open" ? "" : " " + f.t;
    // every value from a run is escaped where inner and edge are built
    return `<button type="button" class="frame${cls}${fresh}" data-i="${i}" role="listitem" aria-label="Frame ${i + 1} of ${S.frames.length}">` +
      `<span class="shot">${inner}</span><span class="edge">${edge}</span></button>`;
  }
  function logRow(f, i) {
    let action = "", target = "", gate = "", result = "", ms = "", gateCls = "";
    if (f.t === "open") {
      action = "open"; target = host(f.url); result = "the first page";
      if (f.refused?.length) { gate = `guard refused ${f.refused.map(host).join(", ")}`; gateCls = "block"; result += ", which tried to reach another site while it loaded"; }
    }
    else if (f.t === "api") { action = "api"; result = "done through the API; no browser opened"; }
    else if (f.t === "next") { action = "…"; result = S.cancelling ? "stopping after this action" : "choosing"; }
    else if (f.t === "handoff" && !f.s) { action = "stop"; gate = "person"; gateCls = "handoff"; result = (f.h || {}).reason || ""; }
    else {
      const s = f.s, t = parse(s.target) || {}, args = parse(s.args) || {};
      action = `${s.action} ${s.ref || ""}`;
      target = t.role ? `${t.role} "${t.name}"` : args.url || args.text || args.value || args.evidence || args.reason || "";
      gate = s.gate ? GATE[s.gate] || s.gate : (s.action === "done" || s.action === "give_up" ? "" : s.guard ? "refused" : "");
      gateCls = s.gate || (s.guard ? "block" : "");
      const refused = parse(s.refused) || [];
      if (refused.length) gate += ` · guard refused ${refused.map(host).join(", ")}`;
      result = s.guard || s.result || "";
      ms = s.ms ? Math.round(s.ms) : "";
    }
    return `<tr data-i="${i}"${f.t === "handoff" ? ' class="guard"' : ""}><td class="n">${f.n == null ? "--" : f.n}</td><td class="mono">${esc(action)}</td>` +
      `<td>${esc(named(target))}${result ? `<span class="under">${esc(named(result))}</span>` : ""}</td><td class="gate ${esc(gateCls)}">${esc(gate)}</td>` +
      `<td class="result">${esc(named(result))}</td><td class="ms">${ms}</td></tr>`;
  }
  function renderHead() {
    const r = S.data.run;
    const route = parse(r.route) || [];
    const env = parse(r.envelope);
    const stand = STAND_IN.test(r.model || "");
    $("head").innerHTML = `<h2>${esc(r.goal)}</h2>` +
      `<div><dt>Counts as done</dt><dd>${esc(evidenceWords(r.evidence))}</dd></div>` +
      `<div><dt>Starts at</dt><dd class="mono">${esc(host(r.site))}</dd></div>` +
      `<div><dt>Agent</dt><dd>${esc(agentName(r.model))}${stand ? " <span class=\"sub\">(not a model)</span>" : ""}</dd></div>` +
      (env ? `<div><dt>May load</dt><dd class="mono">${esc((env.origins || []).map(host).join(", "))}</dd></div>` +
        `<div><dt>May type · may press</dt><dd>${(env.may_type || []).length ? env.may_type.map((v) => `<code>${esc(v)}</code>`).join(", ") : "nothing"} · ` +
        `${(env.may_press || []).length ? env.may_press.map((v) => `<code>${esc(v)}</code>`).join(", ") : "no buttons that change something"}</dd></div>` : "") +
      (P() && !stand ? `<div><dt>Steps · spend on your key</dt><dd class="mono">${esc(r.steps ?? S.data.steps.length)} · ` +
        `${r.tokens_in == null ? "nothing yet" : `${Number(r.tokens_in).toLocaleString()} tokens in, ${Number(r.tokens_out || 0).toLocaleString()} out, ${usd(r.cost_usd)}`}` +
        `${r.cap_usd != null ? ` <span class="sub">of a ${usd(r.cap_usd, 2)} cap</span>` : ""}</dd></div>` :
      `<div><dt>Steps · cost</dt><dd class="mono">${esc(r.steps ?? S.data.steps.length)} · ${stand ? "none" : LOCAL.test(r.model || "") ? "local model, no API cost" : r.cost_usd == null ? (S.data.live ? "counted at the end" : "unknown") : "$" + Number(r.cost_usd).toFixed(4)}</dd></div>`) +
      (route.length ? `<div class="route" aria-label="Route">${route.map((s, i) => `<span class="${i === route.length - 1 ? "on" : ""}">${esc(s)}</span>`).join("")}</div>` : "");
  }
  function renderStatus() {
    const d = S.data, r = d.run;
    const [w, cls] = word(r);
    let say = "", acts = "";
    if (r.status === "queued") say = "Waiting for the run ahead of it to finish. Runs go one at a time, because each resets the demo sites.";
    else if (r.status === "running") say = S.cancelling ? "Stopping after the current action." : S.thinking ? `Step ${S.thinking}: the agent is choosing its next action.` : "Opening the browser.";
    else if (r.status === "error") say = `<span class="err">${esc(r.error || "The run broke before it finished.")}</span>`;
    else if (r.status === "interrupted") say = esc(r.error || "The server stopped before this run finished.");
    else {
      const ev = d.evidence[0];
      const limit = ["step_limit", "time_limit", "budget"].includes(r.outcome) && r.claim ? ` ${esc(r.claim.replace(/^stopped: /, "Stopped: "))}.` : "";
      say = `Finished after ${esc(r.steps)} step${r.steps === 1 ? "" : "s"}.${limit}` + (ev ? ` The checker: <strong>${ev.passed ? "PASS" : "FAIL"}</strong>.` : "");
    }
    if (d.resumable) say = "Stopped for a person, and waiting: do the step below and the same run goes on from there.";
    if (d.live && S.approval) say = "Waiting for you: approve or decline the change below. The browser stays where it is meanwhile.";
    if (P() && STAND_IN.test(r.model || "")) say = `<span class="word stand">stand-in, not a model</span> ` + say;
    if (d.live && !S.cancelling) acts = `<button type="button" class="plain" id="cancel">${r.status === "queued" ? "Cancel" : "Stop"}</button>`;
    else if (!d.live && S.config.can_start && r.task) acts = `<button type="button" class="plain" id="again">Run again</button>`;
    else if (R && r.task) acts = `<button type="button" class="plain" disabled>Run again</button><span class="sub">${R.note}</span>`;
    $("status").innerHTML = `<span class="word ${esc(cls)}">${esc(w)}</span><span class="say">${say}</span>${acts}`;
  }
  function takeOverActs(res) {
    const r = S.data.run;
    const until = new Date(res.until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    const site = res.site || "this site";
    let acts = "";
    if (res.window) {
      acts = `<button type="button" class="primary" id="resume-window">Resume the run</button>` +
        `<label class="check"><input type="checkbox" id="save-session"${S.config.can_save_sessions ? "" : " disabled"}> Also save this sign-in as the ${esc(site)} session</label>` +
        `<span class="sub">A browser window is open on the computer running the console, at ${esc(host(res.window_url))}. ` +
        `Do the step there, then resume: the run goes on from the page you leave it on, with the window's cookies.` +
        (S.config.can_save_sessions ? " A saved session is encrypted." : " Saving needs BROWSER_AGENT_SESSION_KEY, which is not set.") + `</span>`;
    } else {
      if (res.can_take_over) acts += `<button type="button" class="primary" id="take-over">Take over in a browser window</button>`;
      if (res.session) acts += `<button type="button" class="${res.can_take_over ? "plain" : "primary"}" id="resume-session">Resume with the saved session</button>`;
      acts += `<span class="sub">${res.can_take_over ? "The window opens on the computer running the console, at the page it stopped on and with the run's cookies. " :
        P() ? "Here a person would sign in; on this hosted version the agent's browser has no screen to hand over, so the portal's session is " +
          "prepared for the demo: resume with it" + (STAND_IN.test(r.model || "") ? ". " : ", and your key goes with the request again. ") :
        "No browser window can be opened here: the console runs without a screen (in a container, or on a remote machine). Save a session on a computer with one (<code>browser-agent session</code>), then resume with it. "}` +
        `The same run goes on from where it stopped; it waits until ${esc(until)}.</span>`;
    }
    return acts;
  }
  function renderHandoff() {
    const r = S.data.run, h = parse(r.handoff);
    const box = $("handoff");
    if (!h) { box.hidden = true; box.innerHTML = ""; return; }
    const res = S.data.resumable;
    const canSession = !res && h.kind === "login" && S.config.can_start && (S.config.sessions || []).includes(siteOf(r.site)) && r.task;
    // the demo site it stopped on ran on the recording machine, so the replay shows its screenshot instead of a link
    const page = h.url && h.kind !== "outside" && !R && !P() ? `<a href="${esc(h.url)}" target="_blank" rel="noopener">Open the page it stopped on</a>` : "";
    const replayed = !R ? "" : (h.kind === "login" && r.task ? `<button type="button" class="primary" disabled>Run again with the saved session</button>` : "") +
      `<span class="sub">${R.note}</span>`;
    box.hidden = false;
    box.innerHTML = `<div class="edge-print">PERSON NEEDED · ${esc((h.title || h.kind || "").toUpperCase())}${h.site ? " · " + esc(host(h.site)) : ""}${h.step ? " · AT STEP " + pad(h.step) : ""}</div>` +
      `<div class="body"><h3 id="handoff-title">The agent stopped: ${esc(h.title || "a person must decide")}</h3>` +
      `<p class="needs">${esc(named(h.needs))}</p><p class="why">Why: ${esc(named(h.reason))}.</p><div class="acts">` +
      (res ? takeOverActs(res) : "") +
      (canSession ? `<button type="button" class="primary" id="with-session">Run again with the saved session</button><span class="sub">In the demo the session is prepared for you; on a real site a person signs in once and saves it.</span>` : "") +
      page + replayed + `</div><p class="error" id="handoff-error" role="alert"></p></div>` +
      (h.screenshot ? `<figure><img src="${shotUrl(h.screenshot)}" alt="The page where it stopped" width="244" height="152"><figcaption>${esc(host(h.url))}</figcaption></figure>` : "");
  }
  function renderApproval() {  // a change waiting for a person: the exact request, and Send it / Don't send
    const box = $("approval"), a = S.data && S.data.live ? S.approval : null;
    if (!a) { box.hidden = true; box.innerHTML = ""; return; }
    const until = a.until ? new Date(a.until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
    const rows = [["Site", named(a.site)], ["Request", a.method ? `${a.method} ${a.path}` : "made by the page's script"]]
      .concat((a.fields || []).map((f) => [f[0], f[1]]));
    box.hidden = false;
    box.innerHTML = `<div class="edge-print">APPROVAL NEEDED · A CHANGE${a.step ? " · AT STEP " + pad(a.step) : ""}</div>` +
      `<div class="body"><h3 id="approval-title">Send this change?</h3>` +
      `<p class="needs">The agent is about to press <strong>${esc(a.button || a.action)}</strong>. This is exactly what will be sent, and nothing ` +
      `else will go: anything different the page tries to send is stopped.</p>` +
      `<table class="request"><tbody>${rows.map(([k, v]) => `<tr><th scope="row">${esc(k)}</th><td class="mono">${esc(v)}</td></tr>`).join("")}</tbody></table>` +
      (a.note ? `<p class="why">${esc(a.note)}.</p>` : "") +
      `<p class="why">Allowed by the task: ${esc(a.rule || "")}.${until ? ` The run waits until ${esc(until)}, then stops without sending it.` : ""}</p>` +
      `<div class="acts"><button type="button" class="primary" id="approve">Send it</button><button type="button" class="plain" id="decline">Don't send</button></div>` +
      `<p class="error" id="approval-error" role="alert"></p></div>`;
    const answer = async (yes) => {
      $("approve").disabled = true; $("decline").disabled = true;
      try { await api(`api/runs/${encodeURIComponent(S.data.run.id)}/approve`, { body: { approve: yes } }); }
      catch (err) { $("approval-error").textContent = err.message; $("approve").disabled = false; $("decline").disabled = false; }
    };
    $("approve").onclick = () => answer(true);
    $("decline").onclick = () => answer(false);
  }
  function renderEvidence() {
    const d = S.data, r = d.run, ev = d.evidence[0];
    const found = parse(ev?.found) || {};
    const claim = `<section><h3>The agent's claim</h3><p>${r.outcome ? `<span class="mono">${esc(r.outcome)}</span>: ` : ""}${esc(named(r.claim) || (d.live ? "not yet" : "—"))}</p>` +
      (found.answer != null && found.answer !== "" ? `<p class="mono">answer: ${esc(found.answer)}</p>` : "") + `</section>`;
    if (!ev) {
      $("evidence").innerHTML = claim + `<section><h3>The checker</h3><p class="verdict none">${d.live ? "WAITING" : "NOT RUN"}</p><p>${d.live ? "It tests the evidence once the agent stops." :
        r.status === "error" ? "The run broke before the agent finished, so there was nothing to check." : "No verdict was recorded."}</p></section>`;
      return;
    }
    const wrong = r.status === "wrong_completion";
    const last = [...S.frames].reverse().find((f) => f.shot);
    const file = found.file && r.run_dir ? `<p><a href="files/${encodeURIComponent(r.run_dir)}/${encodeURIComponent(found.file)}">Download ${esc(found.file)}</a>, the file the agent fetched</p>` : "";
    const req = found.request ? `<p class="mono">${esc(found.request.join(" "))}</p>` : "";
    const lens = last ? `<figure class="lens" id="lens"><img src="${shotUrl(last.shot)}" alt="The final frame" width="220" height="137"><span class="loupe" id="loupe" aria-hidden="true" hidden></span>` +
      `<figcaption>final frame, at real size in the loupe; move over it to read</figcaption></figure>` : "";
    $("evidence").innerHTML = claim + `<section><h3>The checker</h3><div class="proof"><div><p class="verdict ${ev.passed ? "pass" : "fail"}">${ev.passed ? "PASS" : "FAIL"}</p>` +
      `<p>${esc(ev.detail)}</p>${file}${req}</div>${lens}</div>` +
      (wrong ? `<p class="caught">Wrong completion caught: the agent said done, the evidence says otherwise.</p>` : "") +
      (d.record ? `<p class="record"><a href="${esc(d.record.url)}" download>Download the signed record</a><span class="sub">: every step, ` +
        `the gate's decisions, the screenshots' hashes and this verdict, hash-chained and signed (key <span class="mono">${esc(d.record.key_id)}</span>); ` +
        `<span class="mono">browser-agent verify</span> shows whether anything in it was changed</span></p>` : "") + `</section>`;
    setupLoupe();
  }
  function setupLoupe() {
    const lens = $("lens"), loupe = $("loupe");
    if (!lens || !loupe) return;
    const img = lens.querySelector("img");
    // The loupe shows the screenshot at its real size, so the page's own text is readable inside it. It is there only while a pointer is
    // over the frame; at rest nothing is being magnified, so nothing is shown. Following a pointer is not animation, so this holds
    // when the visitor prefers reduced motion too.
    const place = (x, y) => {
      const w = img.clientWidth, h = img.clientHeight, nw = img.naturalWidth || w * 2, nh = img.naturalHeight || h * 2;
      loupe.style.backgroundImage = `url("${img.src}")`;
      loupe.style.backgroundSize = `${nw}px ${nh}px`;
      loupe.style.left = `${Math.max(0, Math.min(w - 120, x - 60))}px`;
      loupe.style.top = `${Math.max(0, Math.min(h - 120, y - 60))}px`;
      loupe.style.backgroundPosition = `${-(x * nw / w - 60)}px ${-(y * nh / h - 60)}px`;
    };
    const over = (e) => { const b = img.getBoundingClientRect(); place(e.clientX - b.left, e.clientY - b.top); loupe.hidden = false; };
    img.addEventListener("pointerenter", over);
    img.addEventListener("pointermove", over);
    img.addEventListener("pointerleave", () => { loupe.hidden = true; });
    img.addEventListener("pointercancel", () => { loupe.hidden = true; });
  }
  function renderStrip() {
    S.frames = buildFrames(S.data);
    $("strip").innerHTML = S.frames.map(frameHTML).join("");
    $("strip-count").textContent = `${S.frames.length} frame${S.frames.length === 1 ? "" : "s"}`;
    $("log").innerHTML = `<thead><tr><th>Step</th><th>Action</th><th>Target</th><th>Gate</th><th class="result">Result</th><th class="ms">ms</th></tr></thead><tbody>` +
      S.frames.map(logRow).join("") + `</tbody>`;
    S.frames.forEach((f) => S.shown.add(f.key));
    if (S.follow) S.current = Math.max(0, S.frames.length - 1 - (S.frames.at(-1)?.t === "next" ? 1 : 0));
    select(S.current, false);
  }
  function renderRun() {
    renderHead(); renderStatus(); renderHandoff(); renderStrip(); renderEvidence();
  }
  function select(i, byPerson = true) {
    if (!S.frames.length) { $("viewer").innerHTML = ""; return; }
    S.current = Math.max(0, Math.min(S.frames.length - 1, i));
    if (byPerson) S.follow = S.current >= S.frames.length - 1;
    const f = S.frames[S.current];
    document.querySelectorAll(".frame, #log tr[data-i]").forEach((n) => n.setAttribute("aria-current", String(+n.dataset.i === S.current)));
    const prev = S.frames.slice(0, S.current).reverse().find((x) => x.snapshot);
    const before = prev ? prev.snapshot : null;
    let left, right;
    if (f.t === "open") {
      left = `<h3>The first page, as the agent was shown it</h3><pre>${esc(f.snapshot || "")}</pre>`;
      right = `<h3>Opened ${esc(host(f.url))}</h3>` +
        (f.refused?.length ? `<p class="gateline block">Network guard refused while the page loaded: ${esc(f.refused.join(", "))}</p>` : "") +
        (f.shot ? `<img src="${shotUrl(f.shot)}" alt="The first page">` : "");
    } else if (f.t === "api") {
      left = `<h3>No page</h3><p>The API adapter finished the task, so the browser was never opened.</p>`;
      right = `<h3>Route</h3><pre>${esc((parse(S.data.run.route) || []).join("\n→ "))}</pre>`;
    } else if (f.t === "next") {
      left = `<h3>What the agent is looking at</h3><pre>${esc(before || "")}</pre>`;
      right = `<h3>Step ${esc(f.n)}</h3><p>${S.data.run.status === "queued" ? "Waiting for its turn." : "The agent is choosing its next action."}</p>`;
    } else if (f.t === "resumed") {
      const a = parse(f.s.args) || {};
      left = `<h3>The page where it stopped</h3><pre>${esc(before || "")}</pre>`;
      right = `<h3>Resumed: ${esc(a.how || "")}</h3><p class="gateline">${esc(f.s.result || "")}</p>` +
        (f.shot ? `<img src="${shotUrl(f.shot)}" alt="The page the run went on from">` : "");
    } else if (f.t === "handoff" && (!f.s || f.s.action === "stop")) {
      const h = f.h || {};
      left = `<h3>The page where it stopped</h3><pre>${esc(before || "")}</pre>`;
      right = `<h3>Person needed: ${esc(h.title || "")}</h3><p class="gateline handoff">${esc(named(h.reason))}</p><p>${esc(named(h.needs))}</p>` +
        (h.screenshot ? `<img src="${shotUrl(h.screenshot)}" alt="The page where it stopped">` : "");
    } else {
      const s = f.s, ref = s.ref ? `[${s.ref}]` : null;
      const marked = esc(before || "(no page text)").split("\n").map((l) => (ref && l.startsWith(esc(ref)) ? `<mark>${l}</mark>` : l)).join("\n");
      const refused = parse(s.refused) || [];
      const gate = named(s.gate ? `Gate: ${GATE[s.gate] || s.gate}${s.guard ? " — " + s.guard : ""}` : s.guard ? `Gate: ${s.guard}` : (s.action === "done" || s.action === "give_up" ? "Not gated: the agent stopped acting" : ""));
      left = `<h3>What the agent saw before step ${esc(s.n)}</h3><pre>${marked}</pre>`;
      right = `<h3>Step ${esc(s.n)}: ${esc(s.action)} ${esc(JSON.stringify(parse(s.args) || {}))}</h3>` +
        (gate ? `<p class="gateline ${esc(s.gate || (s.guard ? "block" : ""))}">${esc(gate)}</p>` : "") +
        (refused.length ? `<p class="gateline block">Network guard refused: ${esc(refused.join(", "))}</p>` : "") +
        `<p>${esc(s.result || "")}</p>` + (s.screenshot ? `<img src="${shotUrl(s.screenshot)}" alt="The page after step ${esc(s.n)}">` : "");
    }
    $("viewer").innerHTML = `<section>${left}</section><section>${right}</section>`;
    reveal(document.querySelector(`.frame[data-i="${S.current}"]`));
  }
  function reveal(frame) {  // scroll the strip sideways to the frame; never scroll the page itself
    const strip = $("strip");
    if (!frame) return;
    const left = frame.offsetLeft - 8, right = frame.offsetLeft + frame.offsetWidth + 8;
    if (left < strip.scrollLeft) strip.scrollLeft = left;
    else if (right > strip.scrollLeft + strip.clientWidth) strip.scrollLeft = right - strip.clientWidth;
  }

  // ---- live ----------------------------------------------------------------------------------------------------
  function closeStream() { if (S.es) { S.es.close(); S.es = null; } }
  function stream(id) {
    closeStream();
    const es = new EventSource(`api/runs/${encodeURIComponent(id)}/events`);
    S.es = es;
    const on = (kind, fn) => es.addEventListener(kind, (e) => { if (S.data?.run.id !== id) return; fn(JSON.parse(e.data)); });
    on("queued", () => { S.data.run.status = "queued"; renderStatus(); renderStrip(); });
    on("running", () => { S.data.run.status = "running"; renderStatus(); renderStrip(); list(); });
    on("route", (d) => { S.data.run.route = JSON.stringify(d.route); renderHead(); });
    on("opened", (d) => { Object.assign(S.data.run, { start_url: d.url, start_snapshot: d.snapshot, start_screenshot: d.screenshot, run_dir: d.run_dir,
      start_refused: d.refused }); renderStrip(); });
    on("thinking", (d) => { S.thinking = d.n; renderStatus(); renderStrip(); });
    on("step", (s) => { if (!S.data.steps.some((x) => x.n === s.n && x.action === s.action)) S.data.steps.push(s); S.data.run.steps = s.n; renderHead(); renderStrip(); });
    on("handoff", (h) => { S.data.run.handoff = JSON.stringify(h); renderHandoff(); renderStrip(); });
    on("resumed", (d) => {  // a run going on after a hand-off: what it had so far, then its new steps arrive
      Object.assign(S.data.run, d.run, { handoff: null }); S.data.steps = d.steps || []; S.data.evidence = []; S.data.resumable = null;
      S.shown = new Set(buildFrames(S.data).map((f) => f.key)); renderRun();
    });
    on("cancelling", () => { S.cancelling = true; renderStatus(); renderStrip(); });
    on("approval", (a) => { S.approval = a; renderStatus(); renderApproval(); renderStrip(); });
    for (const kind of ["approved", "declined", "unanswered"]) on(kind, () => { S.approval = null; renderStatus(); renderApproval(); renderStrip(); });
    on("spend", (d) => { Object.assign(S.data.run, { tokens_in: d.input_tokens, tokens_out: d.output_tokens, cost_usd: d.cost_usd, cap_usd: d.cap_usd }); renderHead(); });
    es.onerror = () => {  // closed for good (not just reconnecting): the run, or the session it belonged to, may be gone
      if (es.readyState === EventSource.CLOSED && S.es === es) { closeStream(); open(id); }
    };
    on("error", (d) => { if (d && d.message) { S.data.run.error = d.message; } });
    on("finished", async (d) => {
      closeStream(); S.data = { ...d, live: false }; S.thinking = 0; S.cancelling = false; S.approval = null; renderApproval(); renderRun(); list();
      try {  // the server's word on what follows: the sealed record, and (stopped for a person) whether it waits to be resumed
        const full = await api(`api/runs/${encodeURIComponent(id)}`);
        if (S.data?.run.id === id) {
          S.data.record = full.record; S.data.resumable = full.resumable;
          renderStatus(); renderHandoff(); renderEvidence();
        }
      } catch (_) { /* the card still says what a person must do */ }
    });
  }

  async function open(id) {
    closeStream();
    let d;
    try { d = await api(`api/runs/${encodeURIComponent(id)}`); } catch (err) {
      showStart();
      if (err.status === 404 && P()) lost(err.message); else $("start-error").textContent = err.message;
      return;
    }
    $("start").hidden = true; $("run").hidden = false;
    $("new").removeAttribute("aria-current");
    S.data = d; S.follow = true; S.thinking = 0; S.cancelling = false; S.shown = new Set(); S.approval = null; renderApproval();
    if (d.live) {  // replay the events from the start, so nothing is shown twice
      Object.assign(d.run, { handoff: null, start_url: null, start_screenshot: null, start_snapshot: null, start_refused: null });
      d.steps = []; d.evidence = [];
      renderRun(); stream(id);
    } else {
      S.shown = new Set(buildFrames(d).map((f) => f.key));
      renderRun();
    }
    document.querySelectorAll("#runs a").forEach((a) => a.setAttribute("aria-current", String(a.dataset.id === id)));
  }
  function showStart() {
    closeStream();
    S.data = null; S.approval = null; renderApproval();
    $("run").hidden = true; $("start").hidden = false;
    $("new").setAttribute("aria-current", "page");
    document.querySelectorAll("#runs a").forEach((a) => a.setAttribute("aria-current", "false"));
    if (P()) pollBusy();
  }
  function route() {
    if (R) return R.sheet ? open(R.sheet.run.id) : showStart();
    const h = decodeURIComponent(location.hash.slice(1));
    if (h.startsWith("run/")) open(h.slice(4));
    else if (!S.config.can_start && S.runs.length && h !== "start") open(S.runs[0].id);  // read-only: show the latest run
    else showStart();
  }

  async function rerun(withSession) {
    const r = S.data.run;
    const agent = STAND_IN.test(r.model) ? r.model.replace(/^scripted:/, "") : r.model;
    try {
      const body = { rerun: r.id, session: withSession || null, agent };
      if (P() && r.cap_usd != null) body.cap_usd = r.cap_usd;
      const { id } = await api("api/runs", { body, key: true });
      location.hash = "run/" + id;
      list();
    } catch (err) { $("status").insertAdjacentHTML("beforeend", `<span class="err">${esc(err.message)}</span>`); }
  }

  // ---- wiring ---------------------------------------------------------------------------------------------------
  function wire() {
    document.querySelectorAll('input[name="mode"]').forEach((i) => i.addEventListener("change", () => {
      const goal = document.querySelector('input[name="mode"]:checked').value === "goal";
      $("mode-set").hidden = goal; $("mode-goal").hidden = !goal;
      if (goal) $("goal").focus();
    }));
    $("tasks").addEventListener("change", showTask);
    $("goal").addEventListener("input", () => { clearTimeout(S.goalTimer); S.goalTimer = setTimeout(readGoal, 300); });
    document.querySelectorAll("[data-goal]").forEach((b) => b.addEventListener("click", () => { $("goal").value = b.dataset.goal; S.draftTouched = false; $("g-refill").hidden = true; readGoal(); }));
    const touched = () => { S.draftTouched = true; $("g-refill").hidden = false; };
    ["g-start", "g-type", "g-press", "g-pattern", "g-text", "g-bound", "g-equals", "g-path", "g-value"].forEach((id) => $(id).addEventListener("input", touched));
    ["g-session", "g-mime"].forEach((id) => $(id).addEventListener("change", touched));
    $("g-allow").addEventListener("change", touched);
    $("g-kind").addEventListener("change", () => { touched(); showKind(); });
    $("g-site").addEventListener("change", () => {
      touched();
      const site = $("g-site").value;
      $("g-session").disabled = !(S.config.sessions || []).includes(site);
      if ($("g-session").disabled) $("g-session").checked = false;
      showAllow();
    });
    $("g-refill").addEventListener("click", () => { S.draftTouched = false; $("g-refill").hidden = true; if (S.goalDraft) fillDraft(S.goalDraft); });
    $("agent").addEventListener("change", () => { $("model").value = ""; showAgent(); });
    $("start-form").addEventListener("submit", submit);
    $("try-stand-in").addEventListener("click", (e) => submit(e, true));
    $("key").addEventListener("change", () => setKey($("key").value));
    $("check-key").addEventListener("click", checkKey);
    $("pub-model").addEventListener("change", showEstimate);
    $("cap").addEventListener("input", showEstimate);
    $("end-session").addEventListener("click", endSession);
    $("no-key").addEventListener("click", () => { $("agent").value = "rules"; showAgent(); $("agent").focus(); });
    $("strip").addEventListener("click", (e) => { const b = e.target.closest(".frame"); if (b) select(+b.dataset.i); });
    $("log").addEventListener("click", (e) => { const r = e.target.closest("tr[data-i]"); if (r) select(+r.dataset.i); });
    $("prev").addEventListener("click", () => select(S.current - 1));
    $("next").addEventListener("click", () => select(S.current + 1));
    $("status").addEventListener("click", async (e) => {
      if (e.target.id === "cancel") {
        e.target.disabled = true;
        try { await api(`api/runs/${encodeURIComponent(S.data.run.id)}/cancel`, { body: {} }); } catch (err) { e.target.insertAdjacentHTML("afterend", `<span class="err">${esc(err.message)}</span>`); }
      } else if (e.target.id === "again") rerun(false);
    });
    $("handoff").addEventListener("click", async (e) => {
      const id = e.target.id;
      if (id === "with-session") return rerun(true);
      if (!["take-over", "resume-window", "resume-session"].includes(id)) return;
      const run = S.data.run.id;
      e.target.disabled = true; $("handoff-error").textContent = "";
      try {
        if (id === "take-over") await api(`api/runs/${encodeURIComponent(run)}/takeover`, { body: {} });
        else await api(`api/runs/${encodeURIComponent(run)}/resume`,
          { body: { how: id === "resume-window" ? "takeover" : "session", save_session: !!$("save-session")?.checked }, key: true });
        await open(run); list();
      } catch (err) { $("handoff-error").textContent = err.message; e.target.disabled = false; }
    });
    document.addEventListener("keydown", (e) => {
      if ($("run").hidden || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.target.closest("input, textarea, select, [contenteditable]")) return;
      if (e.key === "ArrowRight") select(S.current + 1); else if (e.key === "ArrowLeft") select(S.current - 1); else return;
      e.preventDefault();
      document.querySelector(`.frame[data-i="${S.current}"]`)?.focus({ preventScroll: true });
    });
    if (!R) window.addEventListener("hashchange", route);
  }
  function freeze() {  // the replay: the form as the console shows it, but nothing in it can start a run; the task list can still be read
    document.querySelectorAll("#start-form :is(input, select, textarea, button)").forEach((el) => { if (el.name !== "task") el.disabled = true; });
    $("go").insertAdjacentHTML("afterend", `<span class="sub">${R.note}</span>`);
  }

  async function boot() {
    try {
      [S.config, S.tasks] = await Promise.all([api("api/config"), api("api/tasks")]);
    } catch (err) {
      document.querySelector("main").innerHTML = `<p class="error">${esc(err.message)}</p>`;
      return;
    }
    renderConfig();
    $("g-site").innerHTML = Object.entries(S.config.sites).filter(([k]) => k !== "outside").map(([k, v]) => `<option value="${esc(k)}">${esc(v.label)}${P() ? "" : ` (${esc(host(v.url))})`}</option>`).join("");
    $("g-allow").innerHTML = `<span class="sub">Other demo sites it may load:</span>` + Object.entries(S.config.sites).filter(([k]) => k !== "outside")
      .map(([k, v]) => `<label class="check"><input type="checkbox" value="${esc(k)}"> ${esc(v.label.replace(/^the /, ""))}</label>`).join("");
    renderTasks(); renderAgents(); showKind(); wire();
    if (R) freeze();
    await list();
    route();
  }
  boot();
})();
