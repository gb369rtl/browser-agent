// The page reader: walks the rendered page and returns what can be acted on or read, each with a fresh reference.
// Roles and names follow the accessibility tree's rules closely enough for this purpose: explicit role first,
// then the element's implicit role; the name from aria-labelledby, aria-label, a <label>, alt or title, then text.
// Anything not rendered (display:none, visibility:hidden, aria-hidden, zero size, or placed off-screen) is skipped,
// so text hidden from people is also hidden from the agent.
// Frames: one from the same site is read like the rest of the page, its items indented under a "frame" item and
// carrying the frame's id, so an action can reach them. One from another site cannot be read from here; it is
// named by its origin and title, so the agent (and the gate) can tell that a card form or a bot check is there.
(maxText) => {
  const IMPLICIT = { A: "link", BUTTON: "button", SELECT: "combobox", TEXTAREA: "textbox", H1: "heading", H2: "heading", H3: "heading",
    H4: "heading", H5: "heading", H6: "heading", NAV: "navigation", MAIN: "main", TABLE: "table", TR: "row", TD: "cell", TH: "columnheader",
    UL: "list", OL: "list", LI: "listitem", FORM: "form", DIALOG: "dialog", SUMMARY: "button", IMG: "img", P: "text", LABEL: "", SPAN: "", DIV: "" };
  const INPUT = { checkbox: "checkbox", radio: "radio", submit: "button", button: "button", reset: "button", password: "password",
    search: "searchbox", email: "textbox", text: "textbox", tel: "textbox", url: "textbox", number: "spinbutton", "": "textbox" };
  const INTERACTIVE = new Set(["link", "button", "combobox", "textbox", "searchbox", "checkbox", "radio", "password", "spinbutton", "tab", "menuitem", "option", "switch"]);
  const FROM_CONTENT = new Set(["link", "button", "heading", "cell", "columnheader", "row", "text", "option", "tab", "menuitem", "status", "alert", "listitem"]);
  const KEEP = new Set([...INTERACTIVE, "heading", "navigation", "main", "table", "row", "cell", "columnheader", "dialog", "alert", "status", "text", "img", "group"]);
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    if (el.closest("[aria-hidden=true]") || el.hidden) return false;
    const win = el.ownerDocument.defaultView || window;   // an element in a frame is styled and placed by its frame
    const st = win.getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden" || +st.opacity === 0) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    if (r.right < 0 || r.left > win.innerWidth + 2000) return false;   // pushed off-screen: a classic hiding place
    return true;
  };
  const docOf = (frameEl) => { try { return frameEl.contentDocument; } catch (_) { return null; } };   // null: another site's
  const docs = [document];   // the page and every frame of the same site in it, to clear old references from
  for (let i = 0; i < docs.length; i++) docs[i].querySelectorAll("iframe, frame").forEach((f) => { const d = docOf(f); if (d) docs.push(d); });
  let focusedEl = document.activeElement;
  while (focusedEl && /^I?FRAME$/.test(focusedEl.tagName) && docOf(focusedEl)) focusedEl = docOf(focusedEl).activeElement;
  const roleOf = (el) => {
    const explicit = el.getAttribute("role");
    if (explicit) return explicit.split(" ")[0];
    if (el.tagName === "INPUT") return INPUT[(el.getAttribute("type") || "").toLowerCase()] ?? "textbox";
    if (el.tagName === "A" && !el.hasAttribute("href")) return "";
    return IMPLICIT[el.tagName] ?? "";
  };
  const nameOf = (el, role) => {
    const by = el.getAttribute("aria-labelledby");
    if (by) return clean(by.split(" ").map((id) => el.ownerDocument.getElementById(id)?.textContent || "").join(" "));
    if (el.getAttribute("aria-label")) return clean(el.getAttribute("aria-label"));
    if (["textbox", "searchbox", "combobox", "checkbox", "radio", "password", "spinbutton"].includes(role)) {
      if (el.id) { const l = el.ownerDocument.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) return clean(l.textContent); }
      const wrap = el.closest("label");
      if (wrap) { const c = wrap.cloneNode(true); c.querySelectorAll("input,select,textarea").forEach((n) => n.remove()); return clean(c.textContent); }
      return clean(el.getAttribute("placeholder") || el.getAttribute("title") || el.getAttribute("name"));
    }
    if (role === "img") return clean(el.getAttribute("alt") || el.getAttribute("title"));
    if (el.tagName === "INPUT") return clean(el.value || el.getAttribute("title"));
    if (role === "table") return clean(el.querySelector("caption")?.textContent || el.getAttribute("title"));
    if (!FROM_CONTENT.has(role)) return clean(el.getAttribute("title"));   // landmarks, groups, dialogs: named by a label only
    return clean(el.innerText || el.textContent || el.getAttribute("title")).slice(0, maxText);
  };

  // A form control carries its form: how and where the form sends, and the button Enter would press (the form's first
  // submit button). The gate uses this, so Enter in a field or a change to a select gets the same check as that button.
  const isSubmit = (c) => (c.tagName === "BUTTON" && (c.getAttribute("type") || "submit").toLowerCase() === "submit") ||
    (c.tagName === "INPUT" && ["submit", "image"].includes((c.getAttribute("type") || "").toLowerCase()));
  const controlName = (c) => clean(c.getAttribute("aria-label") || (c.tagName === "INPUT" ? c.value || c.getAttribute("alt") || "Submit" : c.innerText || c.textContent));
  const nameOfDialog = (d) => {
    const ids = (d.getAttribute("aria-labelledby") || "") + " " + (d.getAttribute("aria-describedby") || "");
    const said = ids.split(/\s+/).filter(Boolean).map((id) => d.ownerDocument.getElementById(id)?.textContent || "").join(" ");
    return said.trim() || d.getAttribute("aria-label") || d.innerText;
  };
  const forms = new Map();
  const formOf = (el) => {
    const f = el.form;
    if (!f || !["INPUT", "SELECT", "TEXTAREA", "BUTTON"].includes(el.tagName)) return undefined;
    if (!forms.has(f)) {
      const first = [...f.elements].find(isSubmit);
      // payment: the form has a field whose autocomplete token is a card's (cc-number, cc-csc, ...), in any language
      const payment = [...f.elements].some((c) => (c.getAttribute("autocomplete") || "").trim().toLowerCase().startsWith("cc-"));
      forms.set(f, { method: (f.method || "get").toLowerCase(), action: f.action, submit: first ? controlName(first) : "", payment });
    }
    return forms.get(f);
  };

  docs.forEach((d) => d.querySelectorAll("[data-ba-ref], [data-ba-frame]").forEach((x) => { x.removeAttribute("data-ba-ref"); x.removeAttribute("data-ba-frame"); }));
  const out = [];
  let n = 0, frames = 0;
  const walk = (el, depth, path) => {
    if (el.nodeType !== 1 || !visible(el)) return;
    if (el.tagName === "IFRAME" || el.tagName === "FRAME") {
      const ref = `e${++n}`, inner = docOf(el);
      el.setAttribute("data-ba-ref", ref);
      const src = el.getAttribute("src") ? new URL(el.getAttribute("src"), el.ownerDocument.baseURI).href : "about:blank";
      const item = { ref, depth, role: "frame", name: clean(el.getAttribute("title") || el.getAttribute("name") || el.getAttribute("aria-label")) };
      if (path.length) item.frame = path;
      if (!inner || !inner.body) {
        let origin = "";
        try { origin = new URL(src).origin; } catch (_) { /* no address to name */ }
        Object.assign(item, { cross_origin: true, src: src.slice(0, 300), origin: origin === "null" ? "" : origin });
        out.push(item);
        return;
      }
      const id = `f${++frames}`;
      el.setAttribute("data-ba-frame", id);
      out.push(item);
      for (const child of inner.body.children) walk(child, depth + 1, [...path, id]);
      return;
    }
    const role = roleOf(el);
    let next = depth;
    if (KEEP.has(role)) {
      const name = nameOf(el, role);
      const keepText = role !== "text" || (name && name.length > 0);
      if (keepText && (name || INTERACTIVE.has(role) || role === "table" || role === "row")) {
        const ref = `e${++n}`;
        el.setAttribute("data-ba-ref", ref);
        const item = { ref, depth, role, name };
        if (path.length) item.frame = path;
        if (role === "combobox" && el.tagName === "SELECT") item.value = clean(el.selectedOptions[0]?.textContent);
        else if (["textbox", "searchbox", "spinbutton"].includes(role)) item.value = el.value;
        if (el.disabled || el.getAttribute("aria-disabled") === "true") item.disabled = true;
        if (el.checked) item.checked = true;
        if (el.getAttribute("aria-current")) item.current = true;
        if (role === "heading") item.level = +(el.getAttribute("aria-level") || el.tagName.slice(1)) || undefined;
        if (role === "link") item.href = el.getAttribute("href");
        const ac = (el.getAttribute("autocomplete") || "").trim().toLowerCase();
        if (role === "password" || ac.startsWith("cc-")) item.secret = true;
        if (ac.startsWith("cc-")) item.autocomplete = ac;
        // A control inside a confirmation dialog: role="alertdialog" is the page asking for a decision.
        const dlg = el.closest('[role="alertdialog"]');
        if (dlg && dlg !== el) item.dialog = { role: "alertdialog", name: clean(nameOfDialog(dlg)).slice(0, 200) };
        const form = formOf(el);
        if (form) {
          item.form = form;
          if (isSubmit(el)) item.sends = { method: (el.hasAttribute("formmethod") ? el.formMethod : form.method).toLowerCase(),
            action: el.hasAttribute("formaction") ? el.formAction : form.action };
        }
        if (el === focusedEl) item.focused = true;
        out.push(item);
        next = depth + 1;
        if (["heading", "link", "button", "img"].includes(role)) return;   // their text is their name; cells and paragraphs may hold links
      }
    }
    for (const child of el.children) walk(child, next, path);
  };
  walk(document.body, 0, []);
  return { title: document.title, url: location.href, items: out, text: clean(document.body.innerText).slice(0, 20000),
    focused: out.find((i) => i.focused)?.ref || null };
}
