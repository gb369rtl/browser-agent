// The contact sheet: one run as frames on a strip of film, the step log, the viewer and the evidence.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const parse = (s) => { try { return JSON.parse(s); } catch (_) { return s; } };
  let run = null, current = 0;

  async function list() {
    const runs = await (await fetch("api/runs")).json();
    $("runs").innerHTML = runs.map((r) => `<li><button type="button" data-id="${esc(r.id)}">` +
      `<span class="id">${esc(r.task_id)}</span><span class="word ${esc(r.status)}">${esc((r.status || "").replace("_", " "))}</span>` +
      `<span class="goal">${esc(r.goal)}</span></button></li>`).join("") || `<li class="hint" style="padding:12px">No runs yet. Run <code>browser-agent measure</code>.</li>`;
    if (runs.length && !run) open(runs[0].id);
  }

  async function open(id) {
    run = await (await fetch(`api/runs/${id}`)).json();
    document.querySelectorAll("#runs button").forEach((b) => b.setAttribute("aria-current", String(b.dataset.id === id)));
    const r = run.run, ev = run.evidence[0] || {};
    const route = parse(r.route) || [];
    const evidence = parse(r.evidence) || {};
    $("head").innerHTML = `<h2>${esc(r.goal)}</h2>
      <div><dt>Evidence of success</dt><dd class="mono">${esc(evidence.kind)} ${esc(evidence.pattern || evidence.path || "")} ${evidence.equals != null ? "= " + esc(evidence.equals) : ""} ${evidence.bound_to ? "after " + esc(evidence.bound_to) : ""}</dd></div>
      <div><dt>Started at</dt><dd class="mono">${esc(r.site)}</dd></div>
      <div><dt>Model</dt><dd class="mono">${esc(r.model)}</dd></div>
      <div><dt>Steps · cost</dt><dd class="mono">${esc(r.steps)} · ${r.cost_usd == null ? "unknown" : "$" + Number(r.cost_usd).toFixed(4)}</dd></div>
      <div class="route" aria-label="route">${route.map((s, i) => `<span class="${i === route.length - 1 ? "on" : ""}">${esc(s)}</span>`).join("")}</div>`;
    const steps = run.steps;
    $("strip").innerHTML = steps.map((s, i) => {
      const guard = s.guard && /person|cannot be undone|login|bot check|payment/.test(s.guard);
      const shot = s.screenshot ? `<img src="shots/${encodeURI(s.screenshot)}" width="200" height="125" loading="lazy" alt="the page after step ${s.n}">`
        : `<pre>${esc((s.snapshot || "").split("\n").slice(0, 12).join("\n"))}</pre>`;
      return `<button type="button" class="frame${guard ? " handoff" : ""}" data-i="${i}">` +
        (guard ? `<span class="shot">Person needed: ${esc(s.guard)}</span>` : `<span class="shot">${shot}</span>`) +
        `<span class="edge">${String(s.n).padStart(2, "0")} ${esc(s.action)}${s.ms ? " · " + Math.round(s.ms) + " ms" : ""}</span></button>`;
    }).join("");
    $("log").innerHTML = `<thead><tr><th>Step</th><th>Action</th><th>Target</th><th>Result</th><th>ms</th></tr></thead><tbody>` +
      steps.map((s, i) => {
        const t = parse(s.target) || {};
        return `<tr data-i="${i}" class="${s.guard ? "guard" : ""}"><td class="n">${s.n}</td><td class="mono">${esc(s.action)} ${esc(s.ref || "")}</td>` +
          `<td>${esc(t.role ? `${t.role} "${t.name}"` : (parse(s.args) || {}).url || (parse(s.args) || {}).text || "")}</td>` +
          `<td>${esc(s.guard || s.result || "")}</td><td class="ms">${s.ms ? Math.round(s.ms) : ""}</td></tr>`;
      }).join("") + `</tbody>`;
    const found = parse(ev.found) || {};
    const wrong = r.status === "wrong_completion";
    $("evidence").innerHTML = `<section><h3>The agent's claim</h3><p>${esc(r.outcome)}: ${esc(r.claim || "—")}</p>` +
      (found.answer != null ? `<p class="mono">answer: ${esc(found.answer)}</p>` : "") + `</section>` +
      `<section><h3>The checker</h3><p class="verdict ${ev.passed ? "pass" : "fail"}">${ev.passed ? "PASS" : "FAIL"}</p><p>${esc(ev.detail)}</p>` +
      (wrong ? `<p class="caught">Wrong completion caught: the agent said done, the evidence says otherwise.</p>` : "") + `</section>`;
    select(steps.length ? steps.length - 1 : 0);
  }

  function select(i) {
    if (!run || !run.steps.length) { $("viewer").innerHTML = ""; return; }
    current = Math.max(0, Math.min(run.steps.length - 1, i));
    const s = run.steps[current], prev = run.steps[current - 1];
    document.querySelectorAll(".frame, #log tr[data-i]").forEach((n) => n.setAttribute("aria-current", String(+n.dataset.i === current)));
    const before = prev ? prev.snapshot || "" : "(the first page)";
    const ref = s.ref ? `[${s.ref}]` : null;
    const marked = esc(before).split("\n").map((l) => ref && l.startsWith(ref) ? `<mark>${l}</mark>` : l).join("\n");
    $("viewer").innerHTML = `<section><h3>What the agent saw before step ${s.n}</h3><pre>${marked}</pre></section>` +
      `<section><h3>Step ${s.n}: ${esc(s.action)} ${esc(JSON.stringify(parse(s.args) || {}))}</h3><p>${esc(s.guard || s.result || "")}</p>` +
      (s.screenshot ? `<img src="shots/${encodeURI(s.screenshot)}" alt="the page after step ${s.n}">` : `<pre>${esc(s.snapshot || "")}</pre>`) + `</section>`;
    document.querySelector(`.frame[data-i="${current}"]`)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  $("runs").addEventListener("click", (e) => { const b = e.target.closest("button[data-id]"); if (b) open(b.dataset.id); });
  $("strip").addEventListener("click", (e) => { const b = e.target.closest(".frame"); if (b) select(+b.dataset.i); });
  $("log").addEventListener("click", (e) => { const r = e.target.closest("tr[data-i]"); if (r) select(+r.dataset.i); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight") select(current + 1); else if (e.key === "ArrowLeft") select(current - 1); else return;
    e.preventDefault();
  });
  list();
})();
