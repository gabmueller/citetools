// @ts-check
/**
 * Suggestions sidebar webview (feature B). Renders the SentenceView the extension posts ({type:"render"}) and
 * posts user actions back. All state lives in the extension (src/features/sidebar.ts); the protocol is typed in
 * src/features/sidebarProtocol.ts (this file is type-checked against it: npx tsc -p media/sidebar).
 */
/** @typedef {import("../../src/features/sidebarProtocol").ToWebview} ToWebview */
/** @typedef {import("../../src/features/sidebarProtocol").FromWebview} FromWebview */
/** @typedef {import("../../src/features/sidebarProtocol").SentenceView} SentenceView */
/** @typedef {import("../../src/features/sidebarProtocol").CardView} CardView */
/** @typedef {import("../../src/features/sidebarProtocol").GroupView} GroupView */
/** @typedef {import("../../src/features/sidebarProtocol").CommentView} CommentView */
/** @typedef {import("../../src/features/sidebarProtocol").SelectionView} SelectionView */
"use strict";

(function () {
  // @ts-ignore acquireVsCodeApi is injected by VS Code (mocked in the browser test)
  const vscode = acquireVsCodeApi();
  const root = /** @type {HTMLElement} */ (document.getElementById("root"));
  /** @type {SentenceView | null} */
  let view = null;

  /** @param {FromWebview} m */
  const post = (m) => vscode.postMessage(m);

  /** @param {unknown} s */
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => /** @type {Record<string,string>} */ (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  /** @param {string} cls @param {string} txt @param {string | null} [title] */
  const badge = (cls, txt, title) => `<span class="b ${cls}"${title ? ` title="${esc(title)}"` : ""}>${esc(txt)}</span>`;

  // ------------------------------------------------------------------------------------------ rendering

  /** @param {string} plain @param {[number, number][]} spans @param {number | null} hot */
  function highlightSpans(plain, spans, hot) {
    if (!spans.length) return esc(plain);
    const cuts = [...new Set([0, plain.length, ...spans.flat()])].sort((a, b) => a - b);
    let out = "";
    for (let q = 0; q < cuts.length - 1; q++) {
      const a = cuts[q], b = cuts[q + 1];
      if (a >= b) continue;
      const t = esc(plain.slice(a, b));
      const s = spans.find(([x, y]) => x <= a && b <= y);
      out += s ? `<mark data-act="focusSpan" data-span-at="${s[0]}"${s[0] === hot ? ' class="hot"' : ""}>${t}</mark>` : t;
    }
    return out;
  }

  /** @param {CommentView} c */
  function commentBox(c) {
    return `<div class="box cmt" data-cid="${c.id}"><span class="lbl">Comment #${c.id}</span><span class="st-b">${esc(c.status)}</span>
      ${c.span ? `<span class="muted small"> on “${esc(c.span)}”</span>` : ""}<div>${esc(c.text)}</div>
      ${c.reply ? `<div class="reply"><b>${esc(c.replyBy || "reply")}:</b> ${esc(c.reply)}</div>` : ""}</div>`;
  }

  /** @param {CardView} s @param {boolean} focused */
  function card(s, focused) {
    const st = s.status;
    const links = [];
    if (s.hasPdf) links.push(`<a href="#" data-act="pdf" data-page="${s.page ?? ""}">PDF${s.page ? " p." + s.page : ""}</a>`);
    if (s.doi) links.push(`<a href="#" data-act="link" data-url="https://doi.org/${esc(s.doi)}">DOI</a>`);
    if (s.arxiv) links.push(`<a href="#" data-act="link" data-url="https://arxiv.org/abs/${esc(s.arxiv)}">arXiv</a>`);
    const bib = s.placeholder ? badge("ph", "not in pool/bib", "placeholder key generated from author and year")
      : s.inBib ? badge("bib-yes", "in bib") : s.staged ? badge("bib-staged", "staged") : badge("bib-no", "not in bib");
    return `<article class="card st-${esc(st)}${s.compact ? " compact" : ""}${s.tick ? " sel-on" : ""}${focused ? " focused" : ""}" data-id="${s.id}" data-key="${esc(s.key)}" tabindex="-1">
    <div class="c-head">
      <input type="checkbox" data-act="tick" ${s.tick ? "checked" : ""} title="x: tick for “Cite ticked”">${s.tick ? `<span class="selno">${s.tick}</span>` : ""}
      <span class="key">${esc(s.key)}</span>
      ${bib}
      ${s.verdict ? badge("v-" + s.verdict.replace(/\s+/g, "-"), s.verdict + (s.qual ? " · " + s.qual : "")) : ""}
      ${s.confidence ? badge("conf-" + s.confidence, s.confidence) : ""}
      ${badge("src", s.source, s.sourceDetail || "")}
      ${s.rec ? badge("rec", "rec", "recommended by the review") : ""}
      ${s.spanLost ? badge("bib-no", "span lost", "span “" + s.span + "” no longer in the sentence; sentence level") : ""}
      <span class="c-status ${esc(st)}">${st === "cited" ? "✓ cited" : st === "open" ? "" : esc(st)}</span>
    </div>
    ${s.title ? `<div class="c-title">${esc(s.title)}</div>` : ""}
    ${s.meta ? `<div class="c-meta">${esc(s.meta)}</div>` : ""}
    ${s.role && !s.spanOk ? `<div class="c-meta"><i>${esc(s.role)}</i></div>` : ""}
    ${s.reasoning ? `<div class="c-reason">${esc(s.reasoning)}</div>` : ""}
    ${s.quote ? `<blockquote class="c-quote"><span class="qt">“${esc(s.quote)}”</span><span class="pg">${s.page ? "p. " + s.page : ""}${s.quoteCheck ? (s.page ? " · " : "") + esc(s.quoteCheck) : ""}</span></blockquote>` : ""}
    ${links.length ? `<div class="c-links">${links.join("")}</div>` : ""}
    ${s.notes.length || s.comments.length ? `<div class="c-notes">${s.notes.map((n) => `<div class="unote">${esc(n.text)}</div>`).join("")}${s.comments.map(commentBox).join("")}</div>` : ""}
    <div class="c-actions">
      <button class="btn cite" data-act="end" title="Enter / e (Alt+Enter in the editor)">Cite at end</button>
      ${s.spanOk ? `<button class="btn cite" data-act="span" title="a: insert after “${esc(s.span)}”">After span</button>` : ""}
      <button class="btn" data-act="cursor" title="u: at the editor cursor">At cursor</button>
      ${st === "open" ? `<button class="btn" data-act="skip" title="s">Skip</button><button class="btn" data-act="reject" title="r">Reject</button>`
        : `<button class="btn" data-act="reopen">Reopen</button>`}
    </div>
  </article>`;
  }

  /** @param {GroupView} g @param {SentenceView} v */
  function group(g, v) {
    const where = g.header === "span" ? "after this span" : "at the end";
    const gbtn = g.ticked.length
      ? `<button class="btn sm primary gh-btn" data-act="citeGroup" data-group="${esc(g.id)}" title="one \\cite{${esc(g.ticked.join(","))}} ${where}">Cite ${g.ticked.length} ticked ${where}</button>`
      : `<span class="gh-hint">tick cards below to cite them ${where}</span>`;
    let h = `<section class="group" data-group="${esc(g.id)}">`;
    if (g.header === "span")
      h += `<div class="group-h"><span class="span-t">${esc(g.span)}</span>${g.role ? `<span class="role">${esc(g.role)}</span>` : ""}<span class="cnt">${g.count}</span>${gbtn}</div>`;
    else if (g.header === "whole") h += `<div class="group-h"><span>Whole sentence</span>${gbtn}</div>`;
    h += g.main.map((s) => card(s, s.id === v.focused)).join("");
    if (g.engine.length) {
      h += `<div class="more"><button class="btn sm ghost" data-act="engine" data-group="${esc(g.id)}">${g.engineOpen ? "▾" : "▸"} more (engine) · ${g.engine.length}</button></div>`;
      if (g.engineOpen) h += g.engine.map((s) => card(s, s.id === v.focused)).join("");
    }
    return h + `</section>`;
  }

  /** @param {SelectionView} L */
  function selectionBox(L) {
    let h = `<div class="box sel-live"><div class="sl-head"><span class="lbl">Selection</span><span class="sl-text">“${esc(L.text)}”</span>
      ${L.ticked.length ? `<button class="btn sm primary" data-act="selCiteTicked">Cite ${L.ticked.length} ticked after selection</button>` : ""}
      <button class="btn sm ghost" data-act="selClose" title="close">×</button></div>`;
    if (L.status === "loading") h += `<div class="sl-status">Searching the pool and rating the passages…</div>`;
    else if (L.status === "error") h += `<div class="sl-status bad">Live analysis failed: ${esc(L.error || "")}</div>`;
    else {
      h += `<div class="sl-status">${L.results.length} papers · ${esc(L.mode || "")}${L.judged ? " · rated by the local model (P = support for the selection)" : " · not rated (local model offline)"}${L.ms != null ? ` · ${L.ms} ms` : ""}</div>`;
      h += L.results.map((r) => `<article class="card sl-card" data-k="${r.k}" data-key="${esc(r.key)}">
        <div class="c-head"><input type="checkbox" data-act="selTick" ${r.tick ? "checked" : ""}>${r.tick ? `<span class="selno">${r.tick}</span>` : ""}
          <span class="key">${esc(r.key)}</span>${r.inBib ? badge("bib-yes", "in bib") : badge("bib-no", "not in bib")}
          ${r.pSupport != null ? badge(r.pClass, `${r.assessment || ""} · P ${r.pSupport.toFixed(2)}`, "local model: probability that the passage supports the selected text") : ""}
          ${r.match ? badge("src", r.match + " match") : ""}${r.citedHere ? badge("bib-yes", "cited here") : ""}</div>
        <div class="c-title">${esc(r.title)}</div><div class="c-meta">${esc(r.meta)}</div>
        ${r.passage ? `<div class="passage">${esc(r.passage)} <span class="pg">${esc(r.passageKind || "")}${r.page ? " · p. " + r.page : ""}</span></div>` : ""}
        <div class="c-links">${r.hasPdf ? `<a href="#" data-act="pdf" data-page="${r.page ?? ""}">PDF${r.page ? " p." + r.page : ""}</a>` : ""}${r.doi ? `<a href="#" data-act="link" data-url="https://doi.org/${esc(r.doi)}">DOI</a>` : ""}</div>
        <div class="c-actions"><button class="btn cite" data-act="selCite">Cite after selection</button>
          <button class="btn" data-act="selAdd" title="keep as a suggestion card for this span">Add as span suggestion</button></div></article>`).join("")
        || `<div class="empty">No papers found for the selection.</div>`;
    }
    return h + `</div>`;
  }

  /** @param {SentenceView} v */
  function renderView(v) {
    const st = v.stats, n = v.ticked.length;
    let h = `<div class="sent-head">
      <div class="sent-meta"><span class="loc">${esc(v.file)}:${v.line}</span><span>·</span><span class="sec" title="${esc(v.section)}">${esc(v.section)}</span>
        <span class="muted">${v.total ? `${v.unitIndex + 1}/${v.total}` : `#${v.unitIndex + 1}`}${v.kind !== "sentence" ? " · " + esc(v.kind) : ""}</span></div>
      <div class="sent-text">${highlightSpans(v.plain, v.spans, v.hotSpan)}</div>
      ${v.cites.length ? `<div class="chips">${v.cites.map((c) => `<span class="chip${c.inBib ? "" : " unknown"}" title="${c.inBib ? "cited" : "not in the thesis bib files"}">${esc(c.key)}</span>`).join("")}</div>` : ""}
    </div>`;
    if (v.selection) h += selectionBox(v.selection);
    for (const r of v.reviews) h += `<div class="box review${r.needs ? "" : " nocite"}"><span class="lbl">${esc(r.label)}</span>${esc(r.note)}</div>`;
    for (const nt of v.notes) h += `<div class="box note"><span class="lbl">Note</span>${esc(nt.text)}</div>`;
    for (const c of v.comments) h += commentBox(c);
    h += `<div class="toolbar"><span class="stats">${st.open} open · ${st.cited} cited${st.engine ? ` · ${st.engine} engine` : ""}${st.hidden ? ` · ${st.hidden} skipped/rejected` : ""}</span>
      <button class="btn sm${v.showSkipped ? " on" : ""}" data-act="toggleSkipped" title="h">Show skipped</button>
      <button class="btn sm primary" data-act="citeTicked" data-where="end" ${n ? "" : "disabled"} title="g: one \\cite{a,b,c} at the end, in tick order">Cite ticked${n ? ` (${n})` : ""}</button>
      <button class="btn sm" data-act="citeTicked" data-where="cursor" ${n ? "" : "disabled"} title="G (panel) or Shift+Alt+Enter (editor): at the editor cursor">…at cursor</button>
      ${n ? `${v.anySpan ? `<button class="btn sm" data-act="citeTicked" data-where="span" title="after the span of the first ticked card">…after span</button>` : ""}<button class="btn sm ghost" data-act="clearTicks">Clear</button>` : ""}
    </div>`;
    h += v.groups.map((g) => group(g, v)).join("");
    if (v.emptyText) h += `<div class="empty">${esc(v.emptyText)}</div>`;
    return h;
  }

  // the pinned block headers (.group-h) stick right below the pinned sentence head: --sent-h = its height
  // (like the web UI), kept current when the head changes size (wrapping, panel width)
  const setSentH = () => {
    const head = /** @type {HTMLElement | null} */ (root.querySelector(".sent-head"));
    document.documentElement.style.setProperty("--sent-h", (head ? head.offsetHeight : 0) + "px");
  };
  const headObserver = typeof ResizeObserver === "function" ? new ResizeObserver(setSentH) : null;

  /** @param {Extract<ToWebview, {type: "render"}>} m */
  function render(m) {
    const scroll = document.scrollingElement ? document.scrollingElement.scrollTop : 0;
    view = m.view;
    root.innerHTML = view ? renderView(view) : `<div class="empty">${esc(m.empty)}</div>`;
    if (headObserver) headObserver.disconnect();
    const head = root.querySelector(".sent-head");
    if (head && headObserver) headObserver.observe(head);
    setSentH();
    if (document.scrollingElement) document.scrollingElement.scrollTop = m.keepScroll ? scroll : 0;
    if (m.reveal != null) {
      const el = root.querySelector(`.card[data-id="${m.reveal}"]`);
      if (el && el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
    }
    post({
      type: "rendered",
      cards: Array.from(root.querySelectorAll(".card[data-id]")).map((c) => Number(/** @type {HTMLElement} */ (c).dataset.id)),
      selCards: Array.from(root.querySelectorAll(".sl-card")).map((c) => String(/** @type {HTMLElement} */ (c).dataset.key)),
      focused: view ? view.focused : null,
      empty: !view,
    });
  }

  window.addEventListener("message", (ev) => {
    const m = /** @type {ToWebview} */ (ev.data);
    if (m && m.type === "render") render(m);
  });

  // ------------------------------------------------------------------------------------------ actions

  root.addEventListener("click", (ev) => {
    const target = /** @type {HTMLElement} */ (ev.target);
    const t = /** @type {HTMLElement | null} */ (target.closest("[data-act]"));
    const cardEl = /** @type {HTMLElement | null} */ (target.closest(".card[data-id]"));
    const id = cardEl ? Number(cardEl.dataset.id) : null;
    const slEl = /** @type {HTMLElement | null} */ (target.closest(".sl-card"));
    if (!t) {
      if (id !== null && view && view.focused !== id) post({ type: "focus", id });
      return;
    }
    const act = t.dataset.act;
    if (t.tagName === "A") ev.preventDefault();
    switch (act) {
      case "end": case "span": case "cursor": if (id !== null) post({ type: "cite", id, where: act }); break;
      case "skip": if (id !== null) post({ type: "status", id, status: "skipped" }); break;
      case "reject": if (id !== null) post({ type: "status", id, status: "rejected" }); break;
      case "reopen": if (id !== null) post({ type: "status", id, status: "open" }); break;
      case "tick": ev.preventDefault(); if (id !== null) post({ type: "tick", id }); break;
      case "citeGroup": post({ type: "citeGroup", group: String(t.dataset.group) }); break;
      case "citeTicked": post({ type: "citeTicked", where: /** @type {"end"|"span"|"cursor"} */ (t.dataset.where) }); break;
      case "clearTicks": post({ type: "clearTicks" }); break;
      case "toggleSkipped": post({ type: "toggleSkipped" }); break;
      case "engine": post({ type: "toggleEngine", group: String(t.dataset.group) }); break;
      case "focusSpan": post({ type: "focusSpan", spanAt: Number(t.dataset.spanAt) }); break;
      case "pdf": {
        const key = (cardEl || slEl)?.dataset.key;
        if (key) post({ type: "openPdf", key, page: t.dataset.page ? Number(t.dataset.page) : null });
        break;
      }
      case "link": post({ type: "openLink", url: String(t.dataset.url) }); break;
      case "selTick": ev.preventDefault(); if (slEl) post({ type: "selTick", key: String(slEl.dataset.key) }); break;
      case "selCite": if (slEl) post({ type: "selCite", key: String(slEl.dataset.key) }); break;
      case "selAdd": if (slEl) post({ type: "selAdd", k: Number(slEl.dataset.k) }); break;
      case "selCiteTicked": post({ type: "selCiteTicked" }); break;
      case "selClose": post({ type: "selClose" }); break;
    }
  });

  // panel keys (as in the web UI): j/k cards, e/Enter cite at end, a after span, u at cursor, s skip, r reject,
  // x tick, g cite ticked at the end, G at the cursor, h show skipped
  document.addEventListener("keydown", (ev) => {
    if (!view || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    const tag = /** @type {HTMLElement} */ (ev.target).tagName;
    if (tag === "INPUT" && /** @type {HTMLInputElement} */ (ev.target).type !== "checkbox" || tag === "TEXTAREA") return;
    const f = view.focused;
    /** @type {FromWebview | null} */
    let m = null;
    switch (ev.key) {
      case "j": case "ArrowDown": m = { type: "move", delta: 1 }; break;
      case "k": case "ArrowUp": m = { type: "move", delta: -1 }; break;
      case "e": case "Enter": if (f !== null && tag !== "BUTTON") m = { type: "cite", id: f, where: "end" }; break;
      case "a": if (f !== null) m = { type: "cite", id: f, where: "span" }; break;
      case "u": if (f !== null) m = { type: "cite", id: f, where: "cursor" }; break;
      case "s": if (f !== null) m = { type: "status", id: f, status: "skipped" }; break;
      case "r": if (f !== null) m = { type: "status", id: f, status: "rejected" }; break;
      case "x": if (f !== null) m = { type: "tick", id: f }; break;
      case "g": if (view.ticked.length) m = { type: "citeTicked", where: "end" }; break;
      case "G": if (view.ticked.length) m = { type: "citeTicked", where: "cursor" }; break;
      case "h": m = { type: "toggleSkipped" }; break;
    }
    if (m) {
      ev.preventDefault();
      post(m);
    }
  });

  post({ type: "ready" });
})();
