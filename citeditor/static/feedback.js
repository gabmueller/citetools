/* citeditor: supervisor feedback (gutter bubbles, Feedback section per sentence, chapter header, overview tab).
   Loaded after app.js and uses its globals (S, cm, api, esc, $, $$, store, toast, dialog, setCurrent, ...). */
"use strict";

const FB_STATUS = [["open", "Open"], ["addressed", "Addressed"], ["wont_fix", "Won't fix"], ["discuss", "Discuss"]];
const FB_LABEL = Object.fromEntries(FB_STATUS);
const FB_BUBBLE = `<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M2.5 2h11A1.5 1.5 0 0 1 15 3.5v7a1.5 1.5 0 0 1-1.5 1.5H7.2L4 14.8V12H2.5A1.5 1.5 0 0 1 1 10.5v-7A1.5 1.5 0 0 1 2.5 2z" fill="currentColor"/></svg>`;
const fbUnresolved = (f) => f.status === "open" || f.status === "discuss";
S.fbDraft = {}; S.fbSaveT = {}; S.fbHistOpen = new Set(); S.fbMarks = [];
S.fbByUnit = {}; S.fbOrphans = []; S.fbGeneral = []; S.fbById = {};

function fbRevClass(name) {
  let h = 7;
  for (const c of String(name || "")) h = (h * 31 + c.codePointAt(0)) >>> 0;
  return "rev-" + (h % 4);
}

/* ------------------------------------------------------------------ data */
async function fbFetchAll() {
  try {
    S.fbAll = await api("/api/feedback");
  } catch (e) { return; }
  const n = S.fbAll.items.filter(fbUnresolved).length;
  const el = $("#nFeedback");
  el.textContent = S.fbAll.items.length ? `${n} open` : "";
  el.title = "unresolved supervisor feedback (open + discuss), all chapters";
  if (S.tab === "feedback") renderFbOverview();
}

/* ------------------------------------------------------------------ editor: gutter + span marks */
function renderFbGutter() {
  cm.clearGutter("fg");
  const per = {};
  for (const [k, fs] of Object.entries(S.fbByUnit || {})) {
    const line = unitLine(+k);
    if (line >= 0) (per[line] = per[line] || []).push(...fs);
  }
  for (const [line, fs] of Object.entries(per)) {
    const open = fs.filter(fbUnresolved);
    const lead = open[0] || fs[0];
    const el = document.createElement("span");
    el.className = `fgm ${fbRevClass(lead.reviewer)}${open.length ? "" : " dim"}`;
    el.innerHTML = FB_BUBBLE;
    el.title = fs.map((f) => `${f.reviewer} ${f.item_id} · ${FB_LABEL[f.status] || f.status}`).join("\n");
    el.dataset.fb = fs.map((f) => f.id).join(" ");
    cm.setGutterMarker(+line, "fg", el);
  }
}

function fbSpans(i) {
  return (S.fbByUnit[i] || []).map((f) => {
    const m = S.map.feedback[f.id] || {};
    return m.sp ? [m.sp[0], m.sp[1], fbRevClass(f.reviewer), f.id] : null;
  }).filter(Boolean);
}

function updateFbMarks() {
  S.fbMarks.forEach((m) => m.clear());
  S.fbMarks = [];
  if (S.cur < 0) return;
  const r = unitRange(S.cur), u = S.units[S.cur];
  if (!r || !u) return;
  const shift = r.from - u.start;
  for (const f of S.fbByUnit[S.cur] || []) {
    const m = S.map.feedback[f.id] || {};
    if (!m.sr) continue;
    S.fbMarks.push(cm.markText(cm.posFromIndex(m.sr[0] + shift), cm.posFromIndex(m.sr[1] + shift),
      { className: "s-fb " + fbRevClass(f.reviewer) }));
  }
}

/* ------------------------------------------------------------------ panel: one feedback item */
function fbItem(f) {
  const m = S.map.feedback[f.id] || {};
  const cmts = S.data.comments.filter((c) => c.feedback_id === f.id);
  const rc = fbRevClass(f.reviewer);
  const val = S.fbDraft[f.id] !== undefined ? S.fbDraft[f.id] : (f.response || "");
  const hist = (f.history || []).filter((h) => h.status);
  const guess = f.addressed_guess;
  const pdf = f.page ? (f.has_pdf ? `<a class="fb-pdf" href="/api/feedback/${f.id}/pdf#page=${f.page}" target="_blank" rel="noopener" title="Open the annotated PDF at this page">PDF p. ${f.page}</a>` : `<span class="muted small">PDF p. ${f.page}</span>`) : "";
  const showMarked = f.marked_text && !(m.sp && f.span);
  return `<article class="fb ${rc} fst-${f.status}${fbUnresolved(f) ? "" : " resolved"}" data-fb="${f.id}">
    <div class="fb-head">
      <span class="fb-rev">${FB_BUBBLE}<span>${esc(f.reviewer)}</span></span>
      <span class="fb-id">${esc(f.item_id)}</span>
      ${f.category ? `<span class="b fcat" title="category">${esc(f.category)}</span>` : ""}
      ${guess ? `<span class="b hint hint-${esc(guess)}" title="Automatic guess when the feedback was extracted, not your status: ${esc(f.addressed_reason || "")}">guess: ${esc(guess === "yes" ? "addressed" : guess === "no" ? "not addressed" : guess)}</span>` : ""}
      ${f.span && m.so === false ? `<span class="b bib-no" title="the marked span is no longer in the sentence">span lost</span>` : ""}
      <span class="fb-st fs-${f.status}">${esc(FB_LABEL[f.status] || f.status)}</span>
      ${pdf}
    </div>
    <div class="fb-comment">${f.comment ? esc(f.comment) : `<i class="muted">(highlight only, no comment)</i>`}</div>
    ${showMarked ? `<div class="fb-marked"><span class="lbl">Marked</span>“${esc(f.marked_text)}”</div>` : ""}
    ${f.summary ? `<div class="fb-summary" title="summary written when the feedback was extracted">${esc(f.summary)}</div>` : ""}
    ${f.has_image ? `<img class="fb-img" src="/api/feedback/${f.id}/image" alt="${esc(f.item_id)}: annotated PDF crop" loading="lazy" data-act="fbImg" title="Click to enlarge">` : ""}
    ${guess ? `<div class="fb-hint"><b>Hint</b> (automatic, unchecked): ${esc(guess === "yes" ? "looks addressed" : guess === "partly" ? "partly addressed" : "not addressed yet")}${f.addressed_reason ? " · " + esc(f.addressed_reason) : ""}</div>` : ""}
    <div class="fb-actions" role="group" aria-label="Status">
      ${FB_STATUS.map(([st, lbl]) => `<button class="btn sm fsb fsb-${st}${f.status === st ? " on" : ""}" data-act="fbStatus" data-st="${st}" aria-pressed="${f.status === st}">${lbl}</button>`).join("")}
      <span class="right"><button class="btn sm" data-act="fbAsk" title="Create a comment for Claude with this feedback as context">Ask Claude</button></span>
    </div>
    <label class="fb-resp-l"><span>Your response</span><span class="fb-saved muted small" data-fbsaved="${f.id}"></span></label>
    <textarea class="inl fb-resp" data-fbresp="${f.id}" placeholder="What you changed or how you would reply (saved automatically; goes into the status export)">${esc(val)}</textarea>
    ${cmts.map(commentBox).join("")}
    ${hist.length ? `<details class="fb-hist" ${S.fbHistOpen.has(f.id) ? "open" : ""}><summary data-fbhist="${f.id}">History (${hist.length})</summary><ul>${hist.map((h) => `<li><span class="muted">${esc(h.t)}</span> ${esc(FB_LABEL[h.status[0]] || h.status[0])} → <b>${esc(FB_LABEL[h.status[1]] || h.status[1])}</b></li>`).join("")}</ul></details>` : ""}
  </article>`;
}

function fbSection(i) {
  const fs = S.fbByUnit[i] || [];
  if (!fs.length) return "";
  const open = fs.filter(fbUnresolved).length;
  return `<section class="fbsec" aria-label="Supervisor feedback"><div class="fbsec-h"><span>Supervisor feedback</span><span class="count">${open ? open + " open" : "all resolved"}</span></div>${fs.map(fbItem).join("")}</section>`;
}

/* keep the focused response textarea (value, caret) across re-renders */
function fbFocusState(root) {
  const a = document.activeElement;
  if (!a || !root.contains(a) || !a.matches("textarea[data-fbresp]")) return null;
  return { id: a.dataset.fbresp, s: a.selectionStart, e: a.selectionEnd, top: a.scrollTop };
}
function fbFocusRestore(root, st) {
  if (!st) return;
  const ta = $(`textarea[data-fbresp="${st.id}"]`, root);
  if (!ta) return;
  ta.focus({ preventScroll: true });
  ta.setSelectionRange(st.s, st.e);
  ta.scrollTop = st.top;
}

async function fbSaveResp(id) {
  clearTimeout(S.fbSaveT[id]);
  const v = S.fbDraft[id];
  if (v === undefined) return;
  try {
    await api(`/api/feedback/${id}/response`, { text: v }, "PUT");
    const f = S.fbById[id];
    if (f) f.response = v;
    if (S.fbDraft[id] === v) delete S.fbDraft[id];
    $$(`[data-fbsaved="${id}"]`).forEach((el) => (el.textContent = "saved"));
  } catch (e) { toast("Saving the response failed: " + e.message, true); }
}

function fbRerender() {
  renderPanel(true); renderGutter(); renderChapFb(); renderCounts();
  fbFetchAll();
}

async function fbSetStatus(id, status) {
  try {
    const r = await api(`/api/feedback/${id}/status`, { status });
    const f = S.fbById[id];
    if (f) Object.assign(f, r.item);
    S.version = r.version;
    fbRerender();
  } catch (e) { toast(e.message, true); }
}

function fbAskDialog(f) {
  const where = f.general ? "chapter-level" : (S.units[(S.map.feedback[f.id] || {}).u] || {}).plain || f.sentence_tex || "";
  dialog(`<h3>Ask Claude about ${esc(f.item_id)}</h3>
    <div class="ctx"><b>${esc(f.reviewer)}:</b> ${esc(f.comment || "(highlight only)")}${where ? `<br><b>Sentence:</b> ${esc(where)}` : ""}</div>
    <textarea name="text">How could I address this remark? Suggest a concrete rewording and, if needed, references.</textarea>
    <div class="muted small">The comment carries the feedback item (comment, marked text, page, hint, your response) as context.</div>
    <div class="row"><button class="btn" value="cancel" formnovalidate>Cancel</button><button class="btn primary" value="ok">Add comment</button></div>`,
  async (_v, form) => {
    const text = form.text.value.trim();
    if (!text) return false;
    const m = S.map.feedback[f.id] || {};
    await api(`/api/feedback/${f.id}/ask`, { text, line: m.u !== undefined && m.u !== null ? unitLine(m.u) + 1 : null });
    toast("Comment for Claude added");
    await refreshAll();
  });
}

function fbScrollTo(f) {
  if (!f) return;
  setTimeout(() => {
    const el = $(`#panel [data-fb="${f.id}"]`);
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.add("fb-flash");
    setTimeout(() => el.classList.remove("fb-flash"), 1400);
  }, 30);
}

/* returns true when the click was a feedback action */
async function fbPanelClick(ev, t) {
  const sum = ev.target.closest("summary[data-fbhist]");
  if (sum) {
    const id = +sum.dataset.fbhist;
    setTimeout(() => { if (sum.parentElement.open) S.fbHistOpen.add(id); else S.fbHistOpen.delete(id); }, 0);
    return true;
  }
  const head = ev.target.closest("[data-act=chapFbToggle]");
  if (head) { store.set("chapFbOpen", !store.get("chapFbOpen", false)); renderChapFb(); return true; }
  const fbm = ev.target.closest(".sent-text .fbm");
  if (fbm && !ev.target.closest("mark")) { fbScrollTo(S.fbById[+fbm.dataset.fbSpan.split(" ")[0]]); return true; }
  const el = ev.target.closest("[data-fb]");
  if (!el || !t || !el.contains(t) || !$("#panel").contains(el)) return false;
  const f = S.fbById[+el.dataset.fb];
  if (!f) return false;
  switch (t.dataset.act) {
    case "fbStatus": await fbSetStatus(f.id, t.dataset.st); return true;
    case "fbAsk": fbAskDialog(f); return true;
    case "fbImg": {
      const lb = $("#lightbox");
      $("img", lb).src = t.src; $(".lb-cap", lb).textContent = `${f.reviewer} · ${f.item_id} · PDF p. ${f.page || "?"}`;
      lb.hidden = false; return true;
    }
    case "resolveC": case "reopenC": return false;   // the comment boxes inside an item use the normal handler
  }
  return false;
}

$("#panel").addEventListener("input", (ev) => {
  const ta = ev.target.closest("textarea[data-fbresp]");
  if (!ta) return;
  const id = +ta.dataset.fbresp;
  S.fbDraft[id] = ta.value;
  $$(`[data-fbsaved="${id}"]`).forEach((el) => (el.textContent = "…"));
  clearTimeout(S.fbSaveT[id]);
  S.fbSaveT[id] = setTimeout(() => fbSaveResp(id), 900);
});
$("#panel").addEventListener("focusout", (ev) => {
  const ta = ev.target.closest && ev.target.closest("textarea[data-fbresp]");
  if (ta) fbSaveResp(+ta.dataset.fbresp);
});
$("#panel").addEventListener("keydown", (ev) => {
  const ta = ev.target.closest && ev.target.closest("textarea[data-fbresp]");
  if (!ta) return;
  if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); fbSaveResp(+ta.dataset.fbresp); }
  if (ev.key === "Escape") { ta.blur(); $("#panel").focus(); }
  ev.stopPropagation();
}, true);
$("#lightbox").addEventListener("click", () => ($("#lightbox").hidden = true));

function fbNextOpen() {
  const n = S.units.length;
  for (let k = 1; k <= n; k++) {
    const i = (S.cur + k) % n;
    if ((S.fbByUnit[i] || []).some(fbUnresolved)) { setCurrent(i, { moveCursor: true }); showTab("sentence"); fbScrollTo((S.fbByUnit[i] || []).find(fbUnresolved)); return; }
  }
  toast("No sentence with open feedback in this chapter");
}

/* ------------------------------------------------------------------ chapter header (chapter-level items) */
function renderChapFb() {
  const box = $("#chapFb");
  if (!box) return;
  const gen = S.fbGeneral || [];
  if (S.tab !== "sentence" || !gen.length) { box.hidden = true; box.innerHTML = ""; return; }
  const keep = fbFocusState(box);
  const open = store.get("chapFbOpen", false);
  const nOpen = gen.filter(fbUnresolved).length;
  const revs = [...new Set(gen.map((f) => f.reviewer))];
  box.hidden = false;
  box.innerHTML = `<button class="chapfb-h" data-act="chapFbToggle" aria-expanded="${open}">
      <span class="tw">${open ? "▾" : "▸"}</span><span class="t">Chapter-level feedback</span>
      ${revs.map((r) => `<span class="fb-rev ${fbRevClass(r)}">${FB_BUBBLE}<span>${esc(r)}</span></span>`).join("")}
      <span class="count">${gen.length} item${gen.length > 1 ? "s" : ""} · ${nOpen ? nOpen + " open" : "all resolved"}</span></button>
    ${open ? `<div class="chapfb-body">${gen.map(fbItem).join("")}</div>` : ""}`;
  fbFocusRestore(box, keep);
}

/* ------------------------------------------------------------------ overview tab */
function renderFbOverview() {
  const box = $("#tab-feedback");
  if (!S.fbAll) { box.innerHTML = `<div class="empty">Loading…</div>`; fbFetchAll(); return; }
  const F = store.get("fbF", {});
  const all = S.fbAll.items;
  const pass = (f, skip) => (skip === "rev" || !F.rev || f.reviewer === F.rev) && (skip === "ch" || !F.ch || f.chapter_file === F.ch)
    && (skip === "st" || !F.st || f.status === F.st) && (skip === "cat" || !F.cat || (f.category || "") === F.cat);
  const items = all.filter((f) => pass(f));
  const forCounts = all.filter((f) => pass(f, "st"));
  const cnt = Object.fromEntries(FB_STATUS.map(([s]) => [s, forCounts.filter((f) => f.status === s).length]));
  const opt = (k, vals, label) => `<label class="small">${label} <select data-ff="${k}"><option value="">all</option>${vals.map(([v, t]) => `<option value="${esc(v)}" ${F[k] === v ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></label>`;
  const chs = S.fbAll.chapters.map(([n, file]) => [file, n ? `Ch ${n} · ${file}` : file]);
  items.sort((a, b) => (b.general - a.general) || ((a.chapter || 0) - (b.chapter || 0)) || a.chapter_file.localeCompare(b.chapter_file)
    || ((a.current_line ?? 1e9) - (b.current_line ?? 1e9)) || (a.ord - b.ord));
  const row = (f) => `<div class="fbo-row ${fbRevClass(f.reviewer)}${fbUnresolved(f) ? "" : " resolved"}" data-fbo="${f.id}" tabindex="0" role="button" title="Go to ${f.general ? "the chapter header" : "the sentence"}">
      <div class="fbo-top"><span class="fb-rev">${FB_BUBBLE}<span>${esc(f.reviewer)}</span></span><span class="fb-id">${esc(f.item_id)}</span>
        <span class="fb-st fs-${f.status}">${esc(FB_LABEL[f.status] || f.status)}</span>
        ${f.category ? `<span class="b fcat">${esc(f.category)}</span>` : ""}
        ${f.addressed_guess ? `<span class="b hint hint-${esc(f.addressed_guess)}" title="automatic guess: ${esc(f.addressed_reason || "")}">guess: ${esc(f.addressed_guess)}</span>` : ""}
        <span class="fbo-loc muted small">${f.chapter ? "Ch " + f.chapter : esc(f.chapter_file)} · ${f.general ? "chapter-level" : f.orphaned ? `<span class="lost">sentence not found</span>` : "line " + f.current_line}${f.page ? " · p. " + f.page : ""}${f.comments.n ? ` · ${f.comments.n} comment${f.comments.n > 1 ? "s" : ""}${f.comments.answered ? " (" + f.comments.answered + " answered)" : ""}` : ""}</span></div>
      <div class="fbo-text">${esc(f.comment || "(highlight only) “" + (f.marked_text || "") + "”")}</div>
      ${f.response ? `<div class="fbo-resp"><b>Response:</b> ${esc(f.response)}</div>` : ""}
    </div>`;
  const gen = items.filter((f) => f.general), rest = items.filter((f) => !f.general);
  box.innerHTML = `<div class="filters fb-filters">
      ${opt("rev", S.fbAll.reviewers.map((r) => [r, r]), "Reviewer")}
      ${opt("ch", chs, "Chapter")}
      ${opt("cat", S.fbAll.categories.filter(Boolean).map((c) => [c, c]), "Category")}
    </div>
    <div class="fb-counts" role="group" aria-label="Filter by status">
      <button class="btn sm ${!F.st ? "on" : ""}" data-fst="">All ${forCounts.length}</button>
      ${FB_STATUS.map(([s, l]) => `<button class="btn sm fsb-${s} ${F.st === s ? "on" : ""}" data-fst="${s}">${l} ${cnt[s]}</button>`).join("")}
      <button class="btn sm fb-export" data-fx="export" title="Write data/feedback_status.md (grouped by section, with your statuses and responses) to send a reply">Export feedback status</button>
    </div>
    ${S.fbExport ? `<div class="box note small">Exported to <code>${esc(S.fbExport)}</code></div>` : ""}
    ${gen.length ? `<h4 class="fbo-h">Chapter-level</h4>${gen.map(row).join("")}` : ""}
    ${rest.length ? `<h4 class="fbo-h">By sentence</h4>${rest.map(row).join("")}` : ""}
    ${items.length ? "" : `<div class="empty">${all.length ? "No items match the filters." : "No supervisor feedback imported (data/feedback/*.json)."}</div>`}`;
}

$("#tab-feedback").addEventListener("change", (ev) => {
  const s = ev.target.closest("select[data-ff]");
  if (!s) return;
  const F = store.get("fbF", {});
  F[s.dataset.ff] = s.value || undefined;
  store.set("fbF", F);
  renderFbOverview();
});
$("#tab-feedback").addEventListener("click", async (ev) => {
  const st = ev.target.closest("[data-fst]");
  if (st) { const F = store.get("fbF", {}); F.st = st.dataset.fst || undefined; store.set("fbF", F); renderFbOverview(); return; }
  if (ev.target.closest("[data-fx=export]")) {
    try { const r = await api("/api/feedback/export", {}); S.fbExport = r.path; toast("Feedback status exported"); renderFbOverview(); }
    catch (e) { toast("Export failed: " + e.message, true); }
    return;
  }
  const row = ev.target.closest("[data-fbo]");
  if (row) { const f = S.fbAll.items.find((x) => x.id === +row.dataset.fbo); if (f) await fbJump(f); }
});
$("#tab-feedback").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && ev.target.matches("[data-fbo]")) { ev.preventDefault(); ev.stopPropagation(); ev.target.click(); }
});

async function fbJump(f) {
  if (f.chapter_file !== S.file) {
    await openFile(f.chapter_file);
    if (S.file !== f.chapter_file) return;      // the user kept unsaved changes
  }
  if (f.general) {
    store.set("chapFbOpen", true);
    showTab("sentence");
    fbScrollTo(f);
    return;
  }
  const m = S.map.feedback[f.id];
  if (!m || m.u === null || m.u === undefined) { toast(`${f.item_id}: sentence not found — see Orphaned`, true); showTab("orphans"); return; }
  setCurrent(m.u, { moveCursor: true });
  showTab("sentence");
  fbScrollTo(f);
}

/* ------------------------------------------------------------------ orphaned feedback */
function fbOrphansHtml() {
  const fs = S.fbOrphans || [];
  if (!fs.length) return "";
  return `<h4 class="fbo-h">Feedback whose sentence was not found</h4>` + fs.map((f) => `<div class="cm-item ${fbRevClass(f.reviewer)}" data-fbo-id="${f.id}">
      <span class="fb-rev">${FB_BUBBLE}<span>${esc(f.reviewer)}</span></span> <b>${esc(f.item_id)}</b> <span class="fb-st fs-${f.status}">${esc(FB_LABEL[f.status])}</span>
      <div class="ctx">was: ${esc(f.sentence_tex || "")} <span class="muted small">(line ~${f.line_hint ? Math.round(f.line_hint) : "?"})</span></div>
      <div class="small">${esc(f.comment || "")}</div>
      <div class="c-actions"><button class="btn sm" data-fo="attach">Attach to current sentence${S.cur >= 0 ? " (line " + (unitLine(S.cur) + 1) + ")" : ""}</button></div></div>`).join("");
}
async function fbOrphanClick(ev) {
  const b = ev.target.closest("[data-fo]");
  if (!b) return false;
  if (S.cur < 0) { toast("Pick a sentence first", true); return true; }
  const id = +b.closest("[data-fbo-id]").dataset.fboId;
  await api(`/api/feedback/${id}/reanchor`, { anchor: S.units[S.cur].norm, line: unitLine(S.cur) + 1 });
  await refreshAll(); renderOrphans();
  return true;
}

// unsaved response drafts (typed within the debounce) are flushed when the page goes away: reload, tab close,
// navigation or a hidden tab. fetch keepalive outlives the page; focusout does not fire on unload.
function fbFlushDrafts() {
  for (const [id, v] of Object.entries(S.fbDraft)) {
    clearTimeout(S.fbSaveT[id]);
    try {
      fetch(`/api/feedback/${id}/response`, { method: "PUT", keepalive: true,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: v }) });
      const f = S.fbById[id];
      if (f) f.response = v;
    } catch (e) { /* page is going away */ }
  }
  S.fbDraft = {};
}
window.addEventListener("pagehide", fbFlushDrafts);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") fbFlushDrafts(); });
