/* citeditor frontend: CodeMirror 5 editor (left) + suggestion panel (right). No build step. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k, d) { try { const v = localStorage.getItem("citeditor:" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem("citeditor:" + k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};

const SRC_ORDER = { review: 0, ideas: 1, manual: 2, live: 3, engine: 4 };
const VERDICT_ORDER = { supports: 0, review: 1, example: 2, method: 3, background: 4, qualifies: 5, differs: 6, contradicts: 7, engine: 8, manual: 8 };
const CONF_ORDER = { high: 0, medium: 1, low: 2 };

const S = {
  file: null, baseHash: null, cleanGen: 0, units: [], marks: [], curMark: null, spanMark: null,
  map: { anchors: {}, suggestions: {} }, data: { suggestions: [], notes: [], comments: [], sentence_notes: [] },
  byId: {}, byUnit: {}, version: null, cur: -1, focused: null, showSkipped: false,
  openEngine: {}, segTimer: null, segInflight: false, segAgain: false, live: {}, tab: "sentence",
  diskBanner: null, files: [], noteOpen: null, selBy: {},
};
// ticked cards, per sentence (file + sentence text), so ticks survive moving to other sentences and page reloads
const SEL_LS = "citeditor.selected.v1";
try { S.selBy = JSON.parse(localStorage.getItem(SEL_LS) || "{}") || {}; } catch (e) { S.selBy = {}; }
function selKey() { const u = S.units[S.cur]; return u ? S.file + "\u0001" + u.norm : ""; }
function saveSel() {
  for (const k of Object.keys(S.selBy)) if (!S.selBy[k] || !S.selBy[k].length) delete S.selBy[k];
  try { localStorage.setItem(SEL_LS, JSON.stringify(S.selBy)); } catch (e) { /* private mode etc. */ }
}
Object.defineProperty(S, "selected", {
  get() { const k = selKey(); if (!k) return []; return S.selBy[k] || (S.selBy[k] = []); },
  set(v) { const k = selKey(); if (k) { S.selBy[k] = v; saveSel(); } },
});

/* ------------------------------------------------------------------ API */
async function api(path, body, method) {
  const opt = { method: method || (body !== undefined ? "POST" : "GET"), headers: {} };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let j = null;
  try { j = await r.json(); } catch (e) { /* empty */ }
  if (!r.ok) { const err = new Error((j && (j.detail || j.error)) || r.statusText); err.status = r.status; err.body = j; throw err; }
  return j;
}

function toast(msg, bad) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (bad ? " bad" : ""); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), bad ? 4500 : 1800);
}

/* ------------------------------------------------------------------ editor */
const cm = CodeMirror.fromTextArea($("#editor"), {
  mode: "stex", lineNumbers: true, lineWrapping: true, matchBrackets: true, indentUnit: 4,
  gutters: ["CodeMirror-linenumbers", "cg", "fg"], viewportMargin: 200,
  extraKeys: {
    "Cmd-S": () => save(), "Ctrl-S": () => save(),
    "Alt-Down": () => moveCard(1), "Alt-Up": () => moveCard(-1),
    "Shift-Alt-Down": () => moveSentence(1), "Shift-Alt-Up": () => moveSentence(-1),
    "Alt-Enter": () => { const s = focusedSugg(); if (s) citeSugg(s, "end"); },
    "Shift-Alt-Enter": () => { if (S.selected.length) citeSelected("cursor"); else { const s = focusedSugg(); if (s) citeSugg(s, "cursor"); } },
    "Esc": () => { cm.getInputField().blur(); $("#panel").focus(); },
  },
});
window.cm = cm;

cm.on("changes", () => {
  updateDirty();
  scheduleSegment(1000);
});
cm.on("cursorActivity", () => { clearTimeout(S.curTimer); S.curTimer = setTimeout(syncCurrentFromCursor, 60); });
cm.on("cursorActivity", () => { clearTimeout(S.selTimer); S.selTimer = setTimeout(selLiveCheck, 700); });
cm.on("gutterClick", (_cm, line, gutter) => {
  if (gutter !== "cg" && gutter !== "fg") return;
  let i = S.units.findIndex((u, k) => unitLine(k) === line);
  if (gutter === "fg") {
    // the line's first sentence that carries feedback
    const j = S.units.findIndex((u, k) => unitLine(k) === line && (S.fbByUnit[k] || []).length);
    if (j >= 0) i = j;
  }
  if (i >= 0) {
    setCurrent(i, { moveCursor: true });
    if (gutter === "fg") { showTab("sentence"); fbScrollTo((S.fbByUnit[i] || [])[0]); }
  }
});

function updateDirty() {
  const dirty = !cm.isClean(S.cleanGen);
  $("#dirty").hidden = !dirty;
  $("#dirty").textContent = S.saveConflict ? "not saved: file changed on disk" : S.autosave ? "saving…" : "unsaved";
  document.title = (dirty ? "• " : "") + (S.file || "citeditor") + " — citeditor";
  return dirty;
}
const isDirty = () => !cm.isClean(S.cleanGen);

function unitRange(i) {
  const m = S.marks[i];
  const r = m && m.find();
  if (r) return { from: cm.indexFromPos(r.from), to: cm.indexFromPos(r.to), fromPos: r.from, toPos: r.to };
  const u = S.units[i];
  return u ? { from: u.start, to: u.end, fromPos: cm.posFromIndex(u.start), toPos: cm.posFromIndex(u.end) } : null;
}
function unitLine(i) { const r = unitRange(i); return r ? r.fromPos.line : -1; }

function unitAtIndex(pos) {
  let best = -1;
  for (let i = 0; i < S.units.length; i++) {
    const r = unitRange(i);
    if (!r) continue;
    if (r.from <= pos && pos <= r.to) return i;
    if (r.from > pos) { best = i; break; }
  }
  if (best >= 0) {
    const line = cm.posFromIndex(pos).line, r = unitRange(best);
    if (r && r.fromPos.line === line) return best;
  }
  return -1;
}

function syncCurrentFromCursor() {
  if (!S.units.length) return;
  const i = unitAtIndex(cm.indexFromPos(cm.getCursor()));
  if (i >= 0 && i !== S.cur) setCurrent(i, {});
}

/* ------------------------------------------------------------------ loading + segmentation */
async function loadFiles() {
  const r = await api("/api/files");
  S.files = r.files;
  const sel = $("#file");
  sel.innerHTML = r.files.map((f) => `<option value="${esc(f.name)}">${f.chapter ? "Ch " + f.chapter + " · " : ""}${esc(f.name)}</option>`).join("");
  const want = store.get("file", null);
  const name = r.files.some((f) => f.name === want) ? want : (r.files[0] && r.files[0].name);
  if (name) await openFile(name);
}

async function openFile(name, keepCursor) {
  if (S.file && isDirty() && name !== S.file && S.autosave && !S.saveConflict) await save(false, true);   // flush
  if (S.file && isDirty() && name !== S.file && !confirm(`Discard unsaved changes in ${S.file}?`)) { $("#file").value = S.file; return; }
  const r = await api("/api/file?name=" + encodeURIComponent(name));
  const prevFile = S.file;
  const cursor = keepCursor ? cm.getCursor() : null, scroll = keepCursor ? cm.getScrollInfo() : null;
  S.file = name; S.baseHash = r.hash; $("#file").value = name; store.set("file", name);
  S.units = []; S.marks.forEach((m) => m.clear()); S.marks = []; S.cur = -1; S.focused = null;
  cm.setValue(r.text);
  cm.clearHistory();
  S.cleanGen = cm.changeGeneration(true);
  updateDirty();
  hideBanner();
  if (cursor) { cm.setCursor(cursor); cm.scrollTo(scroll.left, scroll.top); }
  else {
    const pos = store.get("pos:" + name, null);
    if (pos && prevFile !== name) { cm.setCursor(pos); setTimeout(() => cm.scrollIntoView(null, 200), 0); }
  }
  await fetchData();
  await segmentNow();
  if (S.cur < 0) syncCurrentFromCursor();
  if (S.cur < 0 && S.units.length) setCurrent(0, {});
}

async function fetchData() {
  const d = await api("/api/data?name=" + encodeURIComponent(S.file));
  S.data = d; S.version = d.version;
  S.byId = {};
  for (const s of d.suggestions) S.byId[s.id] = s;
  S.bibKeys = new Set(d.bib_keys || []);
  S.fbById = {};
  for (const f of d.feedback || []) S.fbById[f.id] = f;
  fbFetchAll();
}

function scheduleSegment(ms) { clearTimeout(S.segTimer); S.segTimer = setTimeout(segmentNow, ms); }

async function segmentNow() {
  clearTimeout(S.segTimer);
  if (!S.file) return;
  if (S.segInflight) { S.segAgain = true; return; }
  S.segInflight = true;
  const gen = cm.changeGeneration(), file = S.file;
  try {
    const r = await api("/api/segment", { name: file, text: cm.getValue() });
    if (file !== S.file) return;
    if (gen !== cm.changeGeneration()) { S.segAgain = true; return; }
    if (r.version !== S.version) await fetchData();
    if (gen !== cm.changeGeneration()) { S.segAgain = true; return; }
    applySegmentation(r);
  } catch (e) {
    toast("Segmentation failed: " + e.message, true);
  } finally {
    S.segInflight = false;
    if (S.segAgain) { S.segAgain = false; scheduleSegment(300); }
  }
}

function applySegmentation(r) {
  const oldUnit = S.units[S.cur];
  const oldStart = S.cur >= 0 ? unitRange(S.cur) : null;
  S.units = r.units; S.map = { anchors: r.anchors, suggestions: r.suggestions, feedback: r.feedback || {} };
  setLive(r.live);
  cm.operation(() => {
    S.marks.forEach((m) => m.clear());
    S.marks = S.units.map((u, i) => cm.markText(cm.posFromIndex(u.start), cm.posFromIndex(u.end),
      { className: i % 2 ? "s-b" : "s-a", inclusiveLeft: false, inclusiveRight: true }));
  });
  buildByUnit();
  renderGutter();
  // keep the current sentence: cursor-based, else same text, else same position
  let i = unitAtIndex(cm.indexFromPos(cm.getCursor()));
  if (i < 0 && oldUnit) i = S.units.findIndex((u) => u.norm === oldUnit.norm);
  if (i < 0 && oldStart) i = S.units.findIndex((u) => u.end >= oldStart.from);
  setCurrent(i >= 0 ? i : Math.min(S.cur, S.units.length - 1), { keepFocus: true, keepScroll: true });
  renderOverview();
  renderCounts();
  if (S.tab === "orphans") renderOrphans();
  renderChapFb();
}

function buildByUnit() {
  S.byUnit = {};
  S.orphans = [];
  for (const s of S.data.suggestions) {
    const m = S.map.suggestions[s.id];
    if (!m) continue;
    if (m.u === null || m.u === undefined) { S.orphans.push(s); continue; }
    (S.byUnit[m.u] = S.byUnit[m.u] || []).push(s);
  }
  S.fbByUnit = {}; S.fbOrphans = []; S.fbGeneral = [];
  for (const f of S.data.feedback || []) {
    const m = S.map.feedback[f.id];
    if (f.general) { S.fbGeneral.push(f); continue; }
    if (!m || m.u === null || m.u === undefined) { S.fbOrphans.push(f); continue; }
    (S.fbByUnit[m.u] = S.fbByUnit[m.u] || []).push(f);
  }
  for (const k in S.fbByUnit) S.fbByUnit[k].sort((a, b) => ((S.map.feedback[a.id] || {}).sp || [1e9])[0] - ((S.map.feedback[b.id] || {}).sp || [1e9])[0] || a.ord - b.ord);
}

const eff = (s) => (S.map.suggestions[s.id] || {}).st || s.status;
const unitOf = (anchor) => { const u = S.map.anchors[anchor]; return u === undefined ? null : u; };

function unitState(i) {
  const ss = S.byUnit[i] || [];
  const u = S.units[i];
  let open = 0, engineOpen = 0, cited = 0, skipped = 0;
  for (const s of ss) {
    const st = eff(s);
    if (st === "open") { if (s.source === "engine") engineOpen++; else open++; }
    else if (st === "cited") cited++;
    else skipped++;
  }
  const notes = S.data.sentence_notes.filter((n) => unitOf(n.anchor) === i);
  const needs = notes.some((n) => n.needs_citation) && u && u.cites.length === 0;
  const cmts = S.data.comments.filter((c) => unitOf(c.anchor) === i && c.status !== "resolved").length;
  let state = "";
  if (open) state = "open";
  else if (needs) state = "needs";
  else if (engineOpen && !cited) state = "engine";
  else if (ss.length) state = "done";
  return { open, engineOpen, cited, skipped, needs, cmts, state, total: ss.length };
}

function renderGutter() {
  cm.clearGutter("cg");
  const perLine = {};
  const rank = { open: 4, needs: 3, engine: 2, done: 1, "": 0 };
  S.units.forEach((u, i) => {
    const st = unitState(i);
    if (!st.state && !st.cmts) return;
    const line = unitLine(i);
    const p = perLine[line] || (perLine[line] = { state: "", cmts: 0, n: 0 });
    if (rank[st.state] > rank[p.state]) p.state = st.state;
    p.cmts += st.cmts; p.n += st.open;
  });
  for (const [line, p] of Object.entries(perLine)) {
    const el = document.createElement("span");
    el.className = "gm " + p.state + (p.cmts ? " cmt" : "");
    el.title = { open: `${p.n} open suggestion(s)`, needs: "needs a citation (review)", engine: "engine candidates only", done: "all suggestions handled", "": "" }[p.state] + (p.cmts ? ` · ${p.cmts} comment(s)` : "");
    el.innerHTML = p.state ? "<i></i>" : "";
    cm.setGutterMarker(+line, "cg", el);
  }
  renderFbGutter();
}

/* ------------------------------------------------------------------ current sentence */
function setCurrent(i, opt) {
  opt = opt || {};
  if (i < 0 || i >= S.units.length) { S.cur = -1; renderPanel(); return; }
  const changed = i !== S.cur;
  S.cur = i;
  if (S.curMark) S.curMark.clear();
  const r = unitRange(i);
  if (r) S.curMark = cm.markText(r.fromPos, r.toPos, { className: "s-cur" });
  if (opt.moveCursor && r) {
    cm.setCursor(r.fromPos);
    const info = cm.getScrollInfo();
    const top = cm.charCoords(r.fromPos, "local").top, bot = cm.charCoords(r.toPos, "local").bottom;
    if (top < info.top + 40 || bot > info.top + info.clientHeight - 40) cm.scrollTo(null, Math.max(0, top - info.clientHeight / 3));
  }
  if (changed) { if (!opt.keepFocus) S.focused = null; S.noteOpen = null; }   // ticks stay per sentence
  renderPanel(opt.keepScroll && !changed);
  if (changed) renderOverviewCurrent();
  store.set("pos:" + S.file, cm.getCursor());
}

function moveSentence(d) {
  if (!S.units.length) return;
  const i = Math.max(0, Math.min(S.units.length - 1, (S.cur < 0 ? 0 : S.cur + d)));
  setCurrent(i, { moveCursor: true });
}
function nextOpen() {
  const n = S.units.length;
  for (let k = 1; k <= n; k++) {
    const i = (S.cur + k) % n;
    if (unitState(i).open) { setCurrent(i, { moveCursor: true }); return; }
  }
  toast("No sentence with open suggestions");
}

/* ------------------------------------------------------------------ panel: sentence */
function sortSugg(a, b) {
  const sa = eff(a), sb = eff(b);
  const o = (st) => ({ open: 0, cited: 1, skipped: 2, rejected: 3 }[st] ?? 4);
  return o(sa) - o(sb) || (SRC_ORDER[a.source] ?? 9) - (SRC_ORDER[b.source] ?? 9) || (b.rec || 0) - (a.rec || 0)
    || (VERDICT_ORDER[a.verdict] ?? 9) - (VERDICT_ORDER[b.verdict] ?? 9) || (CONF_ORDER[a.confidence] ?? 3) - (CONF_ORDER[b.confidence] ?? 3)
    || (a.rank || 0) - (b.rank || 0) || a.id - b.id;
}

function groupsFor(i) {
  const u = S.units[i];
  const ss = (S.byUnit[i] || []).slice().sort(sortSugg);
  const groups = new Map();
  groups.set("", { span: null, items: [], pos: -1 });
  for (const s of ss) {
    const m = S.map.suggestions[s.id] || {};
    const key = s.span && m.so ? s.span : "";
    if (!groups.has(key)) groups.set(key, { span: key, items: [], pos: m.sp ? m.sp[0] : 1e9, role: s.role });
    groups.get(key).items.push(s);
  }
  return [...groups.values()].sort((a, b) => a.pos - b.pos);
}

function visibleCards() { return $$("#tab-sentence .card"); }
function focusedSugg() { return S.focused ? S.byId[S.focused] : null; }

function renderPanel(keepScroll) {
  const tab = $("#tab-sentence");
  const scroll = tab.scrollTop;
  if (S.cur < 0 || !S.units[S.cur]) { tab.innerHTML = `<div class="empty">Click a sentence in the editor.</div>`; return; }
  const i = S.cur, u = S.units[i];
  const groups = groupsFor(i);
  const st = unitState(i);
  const notes = S.data.sentence_notes.filter((n) => unitOf(n.anchor) === i);
  const unotes = S.data.notes.filter((n) => !n.suggestion_id && unitOf(n.anchor) === i);
  const cmts = S.data.comments.filter((c) => unitOf(c.anchor) === i && !c.suggestion_id && !c.feedback_id);
  const spans = groups.filter((g) => g.span).map((g) => (S.map.suggestions[g.items[0].id] || {}).sp).filter(Boolean);
  const hidden = (S.byUnit[i] || []).filter((s) => ["skipped", "rejected"].includes(eff(s))).length;

  let h = `<div class="sent-head">
    <div class="sent-meta"><span class="loc">Line ${unitLine(i) + 1}</span><span>·</span><span class="sec" title="${esc(u.section)}">${esc(u.section || "")}</span>
      <span class="muted">${i + 1}/${S.units.length}${u.kind !== "sentence" ? " · " + u.kind : ""}</span>
      <button class="btn sm ghost" data-act="snote" title="Add a note to this sentence">+ Note</button>
      <button class="btn sm ghost" data-act="scomment" title="Ask Claude about this sentence (uses the editor selection as span)">Comment</button></div>
    <div class="sent-text">${highlightSpans(u.plain, spans, fbSpans(i))}</div>
    ${u.cites.length ? `<div class="chips">${u.cites.map((k) => `<span class="chip${S.bibKeys && !S.bibKeys.has(k) ? " unknown" : ""}" title="${S.bibKeys && !S.bibKeys.has(k) ? "not in the thesis bib files" : "cited"}">${esc(k)}</span>`).join("")}</div>` : ""}
  </div>`;
  h += selLiveBox(i);
  h += fbSection(i);
  for (const n of notes) {
    const lbl = !n.needs_citation ? "Review · no citation needed" : u.cites.length ? "Review · needed a citation · cited ✓" : "Review · needs citation";
    h += `<div class="box review ${n.needs_citation && !u.cites.length ? "" : "nocite"}"><span class="lbl">${lbl}</span>${esc(n.note)}</div>`;
  }
  for (const n of unotes) h += noteBox(n);
  for (const c of cmts) h += commentBox(c);
  const selN = S.selected.length;
  h += `<div class="toolbar"><span class="stats">${st.open} open · ${st.cited} cited${st.engineOpen ? ` · ${st.engineOpen} engine` : ""}${hidden ? ` · ${hidden} skipped/rejected` : ""}</span>
    <button class="btn sm ${S.showSkipped ? "on" : ""}" data-act="toggleSkipped" title="h">Show skipped</button>
    <button class="btn sm primary" data-act="citeSelected" ${selN ? "" : "disabled"} title="g: one \\cite{a,b,c} at the end, in selection order">Cite selected${selN ? ` (${selN})` : ""}</button>
    <button class="btn sm" data-act="citeSelectedCursor" ${selN ? "" : "disabled"} title="G (panel) or Shift+Alt+Enter (editor): one \\cite{a,b,c} at the editor cursor, in selection order">…at cursor</button>
    ${selN ? `<button class="btn sm" data-act="citeSelectedSpan" ${groups.some((g) => g.span) ? "" : "hidden"} title="after the span of the first selected card">…after span</button><button class="btn sm ghost" data-act="clearSel">Clear</button>` : ""}
  </div>`;
  let any = false;
  for (const g of groups) {
    let items = g.items.filter((s) => S.showSkipped || !["skipped", "rejected"].includes(eff(s)));
    const main = items.filter((s) => s.source !== "engine"), engine = items.filter((s) => s.source === "engine");
    if (!main.length && !engine.length) continue;
    any = true;
    const gk = i + "|" + (g.span || "");
    h += `<section class="group">`;
    // block button: cites the cards ticked IN THIS BLOCK (tick order), after the block's span / at the sentence end
    const gKeys = new Set(g.items.map((s) => s.key));
    const gsel = S.selected.filter((k) => gKeys.has(k));
    const gbtn = (act, where) => gsel.length
      ? `<button class="btn sm primary gh-btn" data-act="${act}" data-keys="${esc(gsel.join(","))}"${g.span ? ` data-span="${esc(g.span)}"` : ""} title="one \\cite{${esc(gsel.join(","))}} ${where}">Cite ${gsel.length} ticked ${where}</button>`
      : `<span class="gh-hint">tick cards below to cite them ${where}</span>`;
    if (g.span) h += `<div class="group-h"><span class="span-t" data-span="${esc(g.span)}">${esc(g.span)}</span>${g.role ? `<span class="role">${esc(g.role)}</span>` : ""}<span>${main.length + engine.length}</span>
      ${gbtn("citeGroup", "after this span")}</div>`;
    else if (groups.some((x) => x.span)) h += `<div class="group-h"><span>Whole sentence</span>${gbtn("citeGroup", "at the end")}</div>`;
    h += main.map((s) => card(s)).join("");
    if (engine.length) {
      const open = !!S.openEngine[gk] || !main.length;
      h += `<div class="more"><button class="btn sm ghost" data-act="engine" data-g="${esc(gk)}">${open ? "▾" : "▸"} more (engine) · ${engine.length}</button></div>`;
      if (open) h += engine.map((s) => card(s, true)).join("");
    }
    h += `</section>`;
  }
  if (!any) {
    const live = S.live && S.live.status;
    h += `<div class="empty">${(S.byUnit[i] || []).length ? "All suggestions handled (toggle “Show skipped”)." : "No suggestions for this sentence."}<br>
      <span class="small">${live === "ready" || live === "busy" ? "Live retrieval runs for new sentences with ≥ 6 words." : live === "off" ? "Live suggestions are off." : "Live suggestions offline."} Use the Search tab to find papers.</span></div>`;
  }
  // keep an open note draft, its focus and its caret across re-renders (background refreshes re-render the panel;
  // losing focus would turn the next keystrokes into panel shortcuts)
  const draft = $("textarea[data-act=noteInput]", tab);
  const draftVal = draft ? draft.value : null;
  const draftFocus = !!draft && document.activeElement === draft;
  const caret = draft ? [draft.selectionStart, draft.selectionEnd, draft.scrollTop] : null;
  const fbKeep = fbFocusState(tab);
  tab.innerHTML = h;
  // span-group headers stick right below the sticky sentence head (its height varies with the sentence)
  const head = $(".sent-head", tab);
  if (head) {
    const setH = () => tab.style.setProperty("--sent-h", head.offsetHeight + "px");
    setH();
    if (S.headObs) S.headObs.disconnect();
    S.headObs = new ResizeObserver(setH); S.headObs.observe(head);
  }
  fbFocusRestore(tab, fbKeep);
  if (draftVal !== null) {
    const ta = $("textarea[data-act=noteInput]", tab);
    if (ta) {
      ta.value = draftVal;
      if (draftFocus) { ta.focus({ preventScroll: true }); ta.setSelectionRange(caret[0], caret[1]); ta.scrollTop = caret[2]; }
    }
  }
  if (S.focused && !$(`.card[data-id="${S.focused}"]`, tab)) S.focused = null;
  if (S.focused) markFocused(false); else updateSpanMark();
  updateFbMarks();
  if (keepScroll) tab.scrollTop = scroll; else if (!S.focused) tab.scrollTop = 0;
}

function highlightSpans(plain, spans, fbs) {
  fbs = fbs || [];
  if (!spans.length && !fbs.length) return esc(plain);
  // suggestion spans: non-overlapping, first wins; feedback spans ([a, b, cls, id]) underline on top of them
  const sp = [];
  let k = 0;
  for (const [a, b] of spans.slice().sort((x, y) => x[0] - y[0])) { if (a < k) continue; sp.push([a, b]); k = b; }
  const cuts = [...new Set([0, plain.length, ...sp.flat(), ...fbs.flatMap((f) => [f[0], f[1]])])].sort((x, y) => x - y);
  let out = "";
  for (let q = 0; q < cuts.length - 1; q++) {
    const a = cuts[q], b = cuts[q + 1];
    if (a >= b) continue;
    let t = esc(plain.slice(a, b));
    const s = sp.find(([x, y]) => x <= a && b <= y);
    if (s) t = `<mark data-span-at="${s[0]}">${t}</mark>`;
    const f = fbs.filter(([x, y]) => x <= a && b <= y);
    if (f.length) t = `<span class="fbm ${f[0][2]}" data-fb-span="${f.map((z) => z[3]).join(" ")}" title="marked by the reviewer">${t}</span>`;
    out += t;
  }
  return out;
}

function badge(cls, txt, title) { return `<span class="b ${cls}"${title ? ` title="${esc(title)}"` : ""}>${esc(txt)}</span>`; }

function card(s, compact) {
  const st = eff(s), m = S.map.suggestions[s.id] || {};
  const inBib = S.bibKeys ? S.bibKeys.has(s.key) : s.in_bib;
  const selIdx = S.selected.indexOf(s.key);
  const notes = S.data.notes.filter((n) => n.suggestion_id === s.id);
  const cmts = S.data.comments.filter((c) => c.suggestion_id === s.id);
  const spanOk = s.span && m.so;
  const links = [];
  if (s.has_pdf) links.push(`<a href="/pdf/${encodeURIComponent(s.key)}.pdf${s.page ? "#page=" + s.page : ""}" target="_blank" rel="noopener">PDF${s.page ? " p." + s.page : ""}</a>`);
  if (s.doi) links.push(`<a href="https://doi.org/${esc(s.doi)}" target="_blank" rel="noopener">DOI</a>`);
  if (s.arxiv) links.push(`<a href="https://arxiv.org/abs/${esc(s.arxiv)}" target="_blank" rel="noopener">arXiv</a>`);
  links.push(`<a href="#" data-act="bib">${inBib ? "BibTeX" : "BibTeX / add"}</a>`);
  const meta = [s.authors, s.year, s.venue].filter(Boolean).map(esc).join(" · ");
  return `<article class="card st-${st}${compact ? " compact" : ""}${selIdx >= 0 ? " sel-on" : ""}" data-id="${s.id}" tabindex="-1">
    <div class="c-head">
      <input type="checkbox" data-act="sel" ${selIdx >= 0 ? "checked" : ""} title="x: select for “Cite selected”">${selIdx >= 0 ? `<span class="selno">${selIdx + 1}</span>` : ""}
      <span class="key">${esc(s.key)}</span>
      ${s.placeholder ? badge("ph", "not in pool/bib", "placeholder key generated from author and year") : inBib ? badge("bib-yes", "in bib") : s.staged ? badge("bib-staged", "staged") : badge("bib-no", "not in bib")}
      ${s.verdict ? badge("v-" + s.verdict.replace(/\s+/g, "-"), s.verdict + (s.qual ? " · " + s.qual : "")) : ""}
      ${s.confidence ? badge("conf-" + s.confidence, s.confidence) : ""}
      ${badge("src", s.source, s.source_detail || "")}
      ${s.rec ? badge("rec", "rec", "recommended by the review") : ""}
      ${s.span && !m.so ? badge("bib-no", "span lost", "span “" + s.span + "” no longer in the sentence; sentence level") : ""}
      <span class="c-status ${st}">${st === "cited" ? "✓ cited" : st === "open" ? "" : st}</span>
    </div>
    ${s.title ? `<div class="c-title">${esc(s.title)}</div>` : ""}
    ${meta ? `<div class="c-meta">${meta}</div>` : ""}
    ${s.role && !spanOk ? `<div class="c-meta"><i>${esc(s.role)}</i></div>` : ""}
    ${s.reasoning ? `<div class="c-reason">${esc(s.reasoning)}</div>` : ""}
    ${s.quote ? `<blockquote class="c-quote"><span class="qt">“${esc(s.quote)}”</span><span class="pg">${s.page ? "p. " + s.page : ""}${s.quote_check ? (s.page ? " · " : "") + esc(s.quote_check) : ""}</span></blockquote>` : ""}
    <div class="c-links">${links.join("")}</div>
    <div class="c-notes">${notes.map((n) => `<div class="unote" data-note="${n.id}"><span>${esc(n.text)}</span><button class="btn sm ghost" data-act="editNote">edit</button></div>`).join("")}
      ${cmts.map(commentBox).join("")}
      ${S.noteOpen === s.id ? `<textarea class="inl" data-act="noteInput" placeholder="Your remark (Cmd/Ctrl+Enter to save, Esc to cancel)"></textarea>` : ""}</div>
    <div class="c-actions">
      <button class="btn cite" data-act="end" title="e / Enter">Cite at end</button>
      ${spanOk ? `<button class="btn cite" data-act="span" title="a: insert after “${esc(s.span)}”">After span</button>` : ""}
      <button class="btn" data-act="cursor" title="u: at the editor cursor">At cursor</button>
      ${st === "open" ? `<button class="btn" data-act="skip" title="s">Skip</button><button class="btn" data-act="reject" title="r">Reject</button>` : `<button class="btn" data-act="reopen">Reopen</button>`}
      <span class="right"><button class="btn ghost" data-act="note" title="m">Note</button><button class="btn ghost" data-act="comment" title="c">Comment</button></span>
    </div>
  </article>`;
}

function noteBox(n) {
  return `<div class="box note" data-note="${n.id}"><span class="lbl">Note</span><span class="ntext">${esc(n.text)}</span>
    <button class="btn sm ghost" data-act="editNote">edit</button></div>`;
}
function commentBox(c) {
  return `<div class="box cmt" data-cid="${c.id}"><span class="lbl">Comment #${c.id}</span><span class="st-b cst-${c.status}">${c.status}</span>
    ${c.span && !c.feedback_id ? `<span class="muted small"> on “${esc(c.span)}”</span>` : ""}<div>${esc(c.text)}</div>
    ${c.reply ? `<div class="reply"><b>${esc(c.reply_by || "reply")}:</b> ${esc(c.reply)}</div>` : ""}
    <div class="row" style="margin-top:4px">${c.status !== "resolved" ? `<button class="btn sm ghost" data-act="resolveC">Resolve</button>` : `<button class="btn sm ghost" data-act="reopenC">Reopen</button>`}</div></div>`;
}

function markFocused(scroll) {
  $$("#tab-sentence .card.focused").forEach((c) => c.classList.remove("focused"));
  const el = S.focused && $(`#tab-sentence .card[data-id="${S.focused}"]`);
  if (el) { el.classList.add("focused"); if (scroll) el.scrollIntoView({ block: "nearest", behavior: "smooth" }); }
  updateSpanMark();
}

function updateSpanMark() {
  if (S.spanMark) { S.spanMark.clear(); S.spanMark = null; }
  $$(".sent-text mark.hot").forEach((m) => m.classList.remove("hot"));
  const s = focusedSugg();
  if (!s || !s.span) return;
  const m = S.map.suggestions[s.id] || {};
  if (!m.sr || !m.so) return;
  // map raw range through the unit mark (edits since the last segmentation shift it)
  const r = unitRange(S.cur), u = S.units[S.cur];
  if (!r || !u) return;
  const shift = r.from - u.start;
  S.spanMark = cm.markText(cm.posFromIndex(m.sr[0] + shift), cm.posFromIndex(m.sr[1] + shift), { className: "s-span" });
  $$(`.sent-text mark[data-span-at="${m.sp[0]}"]`).forEach((mk) => mk.classList.add("hot"));
}

function moveCard(d) {
  const cards = visibleCards();
  if (!cards.length) return;
  let k = cards.findIndex((c) => +c.dataset.id === S.focused);
  k = k < 0 ? (d > 0 ? 0 : cards.length - 1) : Math.max(0, Math.min(cards.length - 1, k + d));
  S.focused = +cards[k].dataset.id;
  markFocused(true);
}

function focusNextOpen(afterId) {
  const cards = visibleCards();
  const k = cards.findIndex((c) => +c.dataset.id === afterId);
  for (let j = k + 1; j < cards.length; j++) {
    const s = S.byId[+cards[j].dataset.id];
    if (s && eff(s) === "open") { S.focused = s.id; markFocused(true); return; }
  }
  for (let j = 0; j < cards.length; j++) {
    const s = S.byId[+cards[j].dataset.id];
    if (s && eff(s) === "open") { S.focused = s.id; markFocused(true); return; }
  }
  S.focused = null; markFocused(false);
}

/* ------------------------------------------------------------------ actions */
async function citeKeys(keys, mode, span, cursorIdx) {
  if (S.cur < 0) return;
  const u = S.units[S.cur], r = unitRange(S.cur);
  const text = cm.getValue();
  try {
    const res = await api("/api/cite", { name: S.file, text, anchor: u.norm, start: r ? r.from : u.start, mode, keys, span,
      cursor: cursorIdx != null ? cursorIdx : cm.indexFromPos(cm.getCursor()) });
    if (!res.edit) { toast("Already cited there"); return false; }
    const e = res.edit;
    const a = cm.posFromIndex(e.from), b = cm.posFromIndex(e.to);
    cm.replaceRange(e.text, a, b, "+cite");
    const end = cm.posFromIndex(e.from + e.text.length);
    const fl = cm.markText(a, end, { className: "s-flash" });
    setTimeout(() => fl.clear(), 1300);
    await segmentNow();
    toast(`Inserted ${keys.join(", ")} — save with ⌘/Ctrl+S`);
    return { end: e.from + e.text.length };   // truthy; where the inserted text ends
  } catch (err) { toast("Cite failed: " + err.message, true); return false; }
}

async function citeSugg(s, mode) {
  const ok = await citeKeys([s.key], mode, mode === "span" ? s.span : undefined);
  if (ok !== false) focusNextOpen(s.id);
}

async function setStatus(s, status) {
  try {
    await api(`/api/suggestions/${s.id}/status`, { status });
    s.status = status;
    if (S.map.suggestions[s.id] && S.map.suggestions[s.id].st !== "cited") S.map.suggestions[s.id].st = status;
    const id = s.id;
    renderPanel(true); renderGutter(); renderOverview();
    if (status === "skipped" || status === "rejected") focusNextOpen(id);
  } catch (err) { toast(err.message, true); }
}

async function refreshAll() { await fetchData(); await segmentNow(); }

function toggleSelect(s) {
  const k = S.selected.indexOf(s.key);
  if (k >= 0) S.selected.splice(k, 1); else S.selected.push(s.key);
  saveSel();
  S.focused = s.id;
  renderPanel(true);
}

async function citeSelected(where, spanText) {   // where: "end" | "span" | "cursor" (true/false kept for "span"/"end")
  if (!S.selected.length) return;
  const mode = where === true ? "span" : where === false || !where ? "end" : where;
  const span = mode === "span";
  let sp = spanText;
  if (span && !sp) {
    const first = Object.values(S.byId).find((s) => s.key === S.selected[0] && S.byUnit[S.cur]?.includes(s) && s.span);
    sp = first ? first.span : null;
    if (!sp) { toast("No span on the first selected card", true); return; }
  }
  const keys = S.selected.slice();
  const ok = await citeKeys(keys, mode, sp);
  if (ok) { S.selected = []; renderPanel(true); }
}

/* ------------------------------------------------------------------ live analysis of a marked part of a sentence */
// S.selLive = {seq, text, norm (sentence), end (index after the selection), status, results, mode, judged, ticked, error}
function selLiveCheck() {
  const sp = selectionSpan();
  if (!sp || S.cur < 0) return;
  const words = sp.split(/\s+/).filter(Boolean);
  if (words.length < 2 && sp.length < 6) return;
  const u = S.units[S.cur];
  if (S.selLive && S.selLive.text === sp && S.selLive.norm === u.norm) return;
  const seq = (S.selSeq = (S.selSeq || 0) + 1);
  S.selLive = { seq, text: sp, norm: u.norm, end: cm.indexFromPos(cm.getCursor("to")), status: "loading", results: [], ticked: [] };
  renderPanel(true);
  api("/api/live/selection", { selection: sp, sentence: u.plain }).then((r) => {
    if (!S.selLive || S.selLive.seq !== seq) return;            // a newer selection superseded this one
    Object.assign(S.selLive, { status: "done", results: r.results, mode: r.mode, judged: r.judged, ms: r.ms });
    renderPanel(true);
  }).catch((e) => {
    if (!S.selLive || S.selLive.seq !== seq) return;
    Object.assign(S.selLive, { status: "error", error: e.message });
    renderPanel(true);
  });
}

function selLiveBox(i) {
  const L = S.selLive;
  if (!L || !S.units[i] || L.norm !== S.units[i].norm) return "";
  const cited = new Set(S.units[i].cites || []);
  let h = `<div class="box sel-live"><div class="sl-head"><span class="lbl">Selection</span><span class="sl-text">“${esc(L.text)}”</span>
    ${L.ticked.length ? `<button class="btn sm primary" data-act="selCiteTicked">Cite ${L.ticked.length} ticked after selection</button>` : ""}
    <button class="btn sm ghost" data-act="selClose" title="close">×</button></div>`;
  if (L.status === "loading") h += `<div class="sl-status">Searching the pool and rating the passages…</div>`;
  else if (L.status === "error") h += `<div class="sl-status bad">Live analysis failed: ${esc(L.error || "")}</div>`;
  else {
    h += `<div class="sl-status">${L.results.length} papers · ${esc(L.mode || "")}${L.judged ? " · rated by the local model (P = support for the selection)" : " · not rated (local model offline)"} · ${L.ms} ms</div>`;
    h += L.results.map((r, k) => {
      let authors = r.authors;
      try { const a = JSON.parse(r.authors || "[]"); authors = a.length > 3 ? a[0] + " et al." : a.join(", "); } catch (e) { /* plain */ }
      const inBib = S.bibKeys ? S.bibKeys.has(r.key) : r.in_bib, p = r.passages && r.passages[0];
      const tick = L.ticked.indexOf(r.key);
      const pcls = r.p_support == null ? "" : r.p_support >= 0.8 ? "v-supports" : r.p_support >= 0.6 ? "v-review" : "v-background";
      return `<article class="card sl-card" data-k="${k}">
        <div class="c-head"><input type="checkbox" data-act="selTick" ${tick >= 0 ? "checked" : ""}>${tick >= 0 ? `<span class="selno">${tick + 1}</span>` : ""}
          <span class="key">${esc(r.key)}</span>${inBib ? badge("bib-yes", "in bib") : badge("bib-no", "not in bib")}
          ${r.p_support != null ? badge(pcls, `${r.assessment} · P ${r.p_support.toFixed(2)}`, "local model: probability that the passage supports the selected text") : ""}
          ${r.match && r.match !== "text" ? badge("src", r.match + " match") : ""}${cited.has(r.key) ? badge("bib-yes", "cited here") : ""}</div>
        <div class="c-title">${esc(r.title || "")}</div><div class="c-meta">${[authors, r.year, r.venue].filter(Boolean).map(esc).join(" · ")}</div>
        ${p ? `<div class="passage">${esc(p.text.slice(0, 420))}${p.text.length > 420 ? "…" : ""} <span class="pg">${esc(p.kind || "")}${p.page ? " · p. " + p.page : ""}</span></div>` : ""}
        <div class="c-links">${r.has_pdf ? `<a href="/pdf/${encodeURIComponent(r.key)}.pdf${p && p.page ? "#page=" + p.page : ""}" target="_blank">PDF${p && p.page ? " p." + p.page : ""}</a>` : ""}${r.doi ? `<a href="https://doi.org/${esc(r.doi)}" target="_blank">DOI</a>` : ""}</div>
        <div class="c-actions"><button class="btn cite" data-act="selCite">Cite after selection</button>
          <button class="btn" data-act="selAdd" title="keep as a suggestion card for this span">Add as span suggestion</button></div></article>`;
    }).join("") || `<div class="empty">No papers found for the selection.</div>`;
  }
  return h + `</div>`;
}

function selPlain(s) {   // selection (tex) -> plain span text as the sentence panel shows it
  return s.replace(/~?\\cite[a-z]*\*?(\[[^\]]*\])*\{[^}]*\}/g, "").replace(/\\[a-zA-Z]+\*?\{([^}]*)\}/g, "$1")
    .replace(/[{}$\\]/g, "").replace(/~/g, " ").replace(/\s+/g, " ").trim();
}

async function selCite(keys) {
  const L = S.selLive;
  if (!L) return;
  const res = await citeKeys(keys, "cursor", undefined, L.end);
  if (res) { L.end = res.end; L.ticked = L.ticked.filter((k) => !keys.includes(k)); renderPanel(true); }
}

async function selPanelClick(t) {
  const L = S.selLive;
  if (!L) return false;
  const act = t.dataset.act;
  if (!["selTick", "selCite", "selAdd", "selCiteTicked", "selClose"].includes(act)) return false;
  if (act === "selClose") { S.selLive = null; renderPanel(true); return true; }
  if (act === "selCiteTicked") { await selCite(L.ticked.slice()); return true; }
  const r = L.results[+t.closest(".sl-card").dataset.k];
  if (act === "selTick") {
    const k = L.ticked.indexOf(r.key);
    if (k >= 0) L.ticked.splice(k, 1); else L.ticked.push(r.key);
    renderPanel(true);
  } else if (act === "selCite") await selCite([r.key]);
  else if (act === "selAdd") {
    const u = S.units[S.cur], p = (r.passages || [])[0] || {};
    let authors = r.authors;
    try { const a = JSON.parse(r.authors || "[]"); authors = a.length > 3 ? a[0] + " et al." : a.join(", "); } catch (e) { /* plain */ }
    const x = await api("/api/suggestions", { name: S.file, anchor: u.norm, line: unitLine(S.cur) + 1, span: selPlain(L.text),
      query: "selection: " + L.text, result: { ...r, authors, quote: p.text, page: p.page } });
    await refreshAll();
    toast(x.duplicate ? `${r.key} is already a suggestion for this span` : `Added ${r.key} as a suggestion for “${selPlain(L.text)}”`);
  }
  return true;
}

function selectionSpan() {
  const sel = cm.getSelection();
  if (!sel || S.cur < 0) return null;
  const a = cm.indexFromPos(cm.getCursor("from")), b = cm.indexFromPos(cm.getCursor("to"));
  const r = unitRange(S.cur);
  if (r && a >= r.from && b <= r.to + 1) return sel.replace(/\s+/g, " ").trim().slice(0, 300);
  return null;
}

function dialog(html, onSubmit) {
  const dlg = $("#dlg"), form = $("#dlgForm");
  form.innerHTML = html;
  dlg.showModal();
  const ta = $("textarea", form);
  if (ta) setTimeout(() => ta.focus(), 30);
  form.onsubmit = async (ev) => {
    const v = ev.submitter && ev.submitter.value;
    if (v === "cancel" || !onSubmit) return;
    ev.preventDefault();
    if (await onSubmit(v, form) !== false) dlg.close();
  };
  form.onkeydown = (ev) => { if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); form.requestSubmit($("button[value=ok]", form)); } };
}

function commentDialog(s) {
  if (S.cur < 0) return;
  const u = S.units[S.cur];
  // a card comment refers to the card's own span; only a sentence comment takes the editor selection
  const span = s ? (s.span || null) : selectionSpan();
  dialog(`<h3>Comment for Claude</h3>
    <div class="ctx">${esc(u.plain)}${span ? `<br><b>Span:</b> “${esc(span)}”` : ""}${s ? `<br><b>Suggestion:</b> ${esc(s.key)} — ${esc(s.title || "")}` : ""}</div>
    <textarea name="text" placeholder="Question or request for Claude (answered later via the comments CLI)…"></textarea>
    <div class="row"><button class="btn" value="cancel" formnovalidate>Cancel</button><button class="btn primary" value="ok">Add comment</button></div>`,
  async (_v, form) => {
    const text = form.text.value.trim();
    if (!text) return false;
    await api("/api/comments", { name: S.file, anchor: u.norm, line: unitLine(S.cur) + 1, span, suggestion_id: s ? s.id : null, text });
    toast("Comment added");
    await refreshAll();
  });
}

function sentenceNoteDialog(existing) {
  if (S.cur < 0) return;
  const u = S.units[S.cur];
  dialog(`<h3>${existing ? "Edit note" : "Note on this sentence"}</h3><div class="ctx">${esc(u.plain)}</div>
    <textarea name="text">${esc(existing ? existing.text : "")}</textarea>
    <div class="row">${existing ? `<button class="btn" value="delete">Delete</button>` : ""}<button class="btn" value="cancel" formnovalidate>Cancel</button><button class="btn primary" value="ok">Save</button></div>`,
  async (v, form) => {
    const text = form.text.value.trim();
    if (existing) await api(`/api/notes/${existing.id}`, { text: v === "delete" ? "" : text }, "PUT");
    else if (text) await api("/api/notes", { name: S.file, anchor: u.norm, text });
    await refreshAll();
  });
}

async function bibDialog(s) {
  const r = await api(`/api/bib/${encodeURIComponent(s.key)}${s.id ? "?sid=" + s.id : ""}`);
  dialog(`<h3>BibTeX · ${esc(s.key)}</h3>
    <div class="ctx">${r.in_bib ? "Already in the thesis bib (" + esc(r.origin.replace(/^thesis /, "")) + ")." : r.staged ? "Staged in data/additions.bib." : "Not in the thesis bib."} Source: ${esc(r.origin)}</div>
    <pre>${esc(r.bibtex || "no BibTeX available")}</pre>
    <div class="row"><button class="btn" value="copy" ${r.bibtex ? "" : "disabled"}>Copy BibTeX</button>
      ${r.in_bib ? "" : `<button class="btn" value="stage" ${r.bibtex && !r.staged ? "" : "disabled"}>Add to staging bib</button>
      <button class="btn" value="append" ${r.bibtex ? "" : "disabled"}>Append to thesis references.bib…</button>`}
      <button class="btn primary" value="cancel">Close</button></div>`,
  async (v) => {
    if (v === "copy") { try { await navigator.clipboard.writeText(r.bibtex); toast("BibTeX copied"); } catch (e) { toast("Copy failed (clipboard blocked)", true); } return false; }
    if (v === "stage") { const x = await api("/api/bib/stage", { key: s.key, sid: s.id }); toast("Staging bib: " + x.result); await refreshAll(); return true; }
    if (v === "append") {
      if (!confirm(`Append ${s.key} to the thesis references.bib?\nA backup is kept in citeditor/data/backups/.`)) return false;
      const x = await api("/api/bib/append", { key: s.key, sid: s.id, confirm: true }); toast("references.bib: " + x.result); await refreshAll(); return true;
    }
  });
}

/* paste BibTeX -> preview (keys, duplicates) -> append to references.bib, optionally cite */
function pasteBibDialog(prefill) {
  dialog(`<h3>Add BibTeX</h3>
    <div class="ctx">Paste one or more BibTeX entries (e.g. from Google Scholar or a publisher page). You can check
      the proposed keys before anything is written.</div>
    <textarea name="bib" rows="12" spellcheck="false" placeholder="@article{key,&#10;  title = {...},&#10;  author = {...},&#10;  year = {...}&#10;}">${esc(prefill || "")}</textarea>
    <div class="row"><button class="btn" value="cancel">Cancel</button><button class="btn primary" value="ok">Check</button></div>`,
  async (v, form) => {
    if (v !== "ok") return true;
    const text = form.elements.bib.value;
    if (!text.trim()) { toast("Nothing pasted", true); return false; }
    let r;
    try { r = await api("/api/bib/paste/preview", { text }); } catch (e) { toast("Check failed: " + e.message, true); return false; }
    if (!r.items.length) { toast("No BibTeX entry found in the pasted text", true); return false; }
    pasteBibStep2(form, text, r.items);
    return false;   // stay open on the preview step
  });
}

function pasteBibStep2(form, text, items) {
  const canCite = S.cur >= 0;
  form.innerHTML = `<h3>Add BibTeX · ${items.length} entr${items.length === 1 ? "y" : "ies"}</h3>
    ${items.map((it, k) => it.error ? `<div class="pb-item bad">${esc(it.orig_key)}: ${esc(it.error)}</div>` : `
      <div class="pb-item" data-k="${k}">
        <label class="pb-row"><input type="checkbox" name="use${k}" ${it.duplicate_of ? "" : "checked"}>
          key <input name="key${k}" value="${esc(it.key)}" spellcheck="false" ${it.duplicate_of ? "disabled" : ""}>
          <span class="pb-title">${esc(it.title || "")}${it.year ? " (" + esc(it.year) + ")" : ""}</span></label>
        <div class="pb-status">${it.duplicate_of ? `<b>Already in your bib as ${esc(it.duplicate_of)}</b> — nothing to add; cite ${esc(it.duplicate_of)}.`
          : it.pool_key ? `In the refengine pool as ${esc(it.pool_key)} (${it.pool_pdf ? "PDF available" : "no PDF → keywords = {nopdf}"}); its key is proposed.`
          : "New paper (not in the pool) → keywords = {nopdf}."}${it.orig_key !== it.key ? ` Pasted key: ${esc(it.orig_key)}.` : ""}
          ${it.removed_chars ? ` Removed characters LaTeX cannot set: ${esc(it.removed_chars)}.` : ""}</div>
        <pre>${esc(it.entry)}</pre></div>`).join("")}
    <div class="pb-cite">After adding:
      <label><input type="radio" name="cite" value="none" checked> only add to references.bib</label>
      <label><input type="radio" name="cite" value="end" ${canCite ? "" : "disabled"}> cite at the end of the current sentence</label>
      <label><input type="radio" name="cite" value="cursor" ${canCite ? "" : "disabled"}> cite at the editor cursor</label></div>
    <div class="row"><button class="btn" value="back">Back</button><button class="btn" value="cancel">Cancel</button>
      <button class="btn primary" value="ok">Add to references.bib</button></div>`;
  form.onsubmit = async (ev) => {
    const v = ev.submitter && ev.submitter.value;
    if (v === "cancel") return;
    ev.preventDefault();
    if (v === "back") { $("#dlg").close(); pasteBibDialog(text); return; }
    const chosen = items.map((it, k) => ({ it, k })).filter(({ it, k }) => !it.error && form.elements["use" + k] && form.elements["use" + k].checked);
    const dupKeys = items.filter((it, k) => it.duplicate_of && form.elements["use" + k] && form.elements["use" + k].checked).map((it) => it.duplicate_of);
    const payload = chosen.filter(({ it }) => !it.duplicate_of).map(({ it, k }) => ({ key: form.elements["key" + k].value.trim(), entry: it.entry, pool_key: it.pool_key }));
    let res = { added: [], refused: [] };
    try { if (payload.length) res = await api("/api/bib/paste/add", { items: payload }); } catch (e) { toast("Adding failed: " + e.message, true); return; }
    if (res.refused.length) { toast("Not added: " + res.refused.map((x) => `${x.key} (${x.reason})`).join(", "), true); if (!res.added.length) return; }
    $("#dlg").close();
    await refreshAll();
    const how = form.elements.cite.value, toCite = res.added.concat(dupKeys);
    if (how !== "none" && toCite.length && S.cur >= 0) await citeKeys(toCite, how);
    else if (res.added.length) toast("Added to references.bib: " + res.added.join(", "));
  };
}

$("#pasteBib").onclick = () => pasteBibDialog("");

/* panel click delegation */
$("#panel").addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-act]");
  const cardEl = ev.target.closest(".card");
  const s = cardEl ? S.byId[+cardEl.dataset.id] : null;
  if (cardEl && s && S.focused !== s.id && !(t && t.dataset.act === "sel")) { S.focused = s.id; markFocused(false); }
  if (await fbPanelClick(ev, t)) return;
  if (t && await selPanelClick(t)) return;
  const mark = ev.target.closest(".sent-text mark, .span-t");
  if (mark && !t) {
    const span = mark.dataset.span || mark.textContent;
    const first = (S.byUnit[S.cur] || []).find((x) => x.span === span || (S.map.suggestions[x.id] || {}).sp?.[0] === +mark.dataset.spanAt);
    if (first) { S.focused = first.id; markFocused(true); }
    return;
  }
  if (!t) return;
  const act = t.dataset.act;
  if (t.tagName === "A") ev.preventDefault();
  switch (act) {
    case "end": case "span": case "cursor": if (s) await citeSugg(s, act); break;
    case "skip": if (s) await setStatus(s, "skipped"); break;
    case "reject": if (s) await setStatus(s, "rejected"); break;
    case "reopen": if (s) await setStatus(s, "open"); break;
    case "sel": if (s) toggleSelect(s); break;
    case "citeSelected": await citeSelected(false); break;
    case "citeSelectedSpan": await citeSelected(true); break;
    case "citeSelectedCursor": await citeSelected("cursor"); break;
    case "citeGroup": {   // ticked cards of one block, after its span (or at the end for the whole-sentence block)
      const keys = t.dataset.keys.split(",").filter(Boolean);
      if (await citeKeys(keys, t.dataset.span ? "span" : "end", t.dataset.span || undefined)) {
        S.selected = S.selected.filter((k) => !keys.includes(k)); renderPanel(true);
      }
      break;
    }
    case "clearSel": S.selected = []; renderPanel(true); break;
    case "toggleSkipped": S.showSkipped = !S.showSkipped; renderPanel(true); break;
    case "engine": S.openEngine[t.dataset.g] = !S.openEngine[t.dataset.g]; renderPanel(true); break;
    case "note": if (s) { S.noteOpen = S.noteOpen === s.id ? null : s.id; renderPanel(true); const ta = $(`.card[data-id="${s.id}"] textarea`); if (ta) ta.focus(); } break;
    case "editNote": {
      const nid = +t.closest("[data-note]").dataset.note;
      const n = S.data.notes.find((x) => x.id === nid);
      if (n && n.suggestion_id) {
        const txt = prompt("Edit note (empty deletes it):", n.text);
        if (txt !== null) { await api(`/api/notes/${nid}`, { text: txt }, "PUT"); await refreshAll(); }
      } else if (n) sentenceNoteDialog(n);
      break;
    }
    case "comment": commentDialog(s); break;
    case "scomment": commentDialog(null); break;
    case "snote": sentenceNoteDialog(null); break;
    case "bib": if (s) await bibDialog(s); break;
    case "resolveC": case "reopenC": {
      const cid = +t.closest("[data-cid]").dataset.cid;
      await api(`/api/comments/${cid}/status`, { status: act === "resolveC" ? "resolved" : "open" });
      await refreshAll(); if (S.tab === "comments") renderComments(); break;
    }
  }
});

$("#panel").addEventListener("keydown", async (ev) => {
  if (ev.target.matches("textarea[data-act=noteInput]")) {
    const s = S.byId[S.noteOpen];
    if (ev.key === "Escape") { S.noteOpen = null; renderPanel(true); ev.stopPropagation(); }
    if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey) && s) {
      const text = ev.target.value.trim();
      if (text) await api("/api/notes", { name: S.file, anchor: s.anchor, suggestion_id: s.id, text });
      S.noteOpen = null; await refreshAll();
    }
    ev.stopPropagation();
  }
}, true);

/* ------------------------------------------------------------------ global keys */
document.addEventListener("keydown", async (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && !ev.altKey && ev.key.toLowerCase() === "s") {
    // CodeMirror's extraKeys already handled (and preventDefault-ed) Cmd/Ctrl+S typed in the editor
    if (ev.defaultPrevented) return;
    ev.preventDefault(); save(); return;
  }
  if (cm.hasFocus() || $("#dlg").open) return;
  if (ev.target.matches("input:not([type=checkbox]):not([type=radio]), textarea, select")) return;   // ticked checkboxes keep focus
  if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
  const s = focusedSugg();
  const k = ev.key;
  const handled = {
    j: () => moveCard(1), k: () => moveCard(-1), ArrowDown: () => moveCard(1), ArrowUp: () => moveCard(-1),
    n: () => moveSentence(1), p: () => moveSentence(-1), o: () => nextOpen(), f: () => fbNextOpen(),
    e: () => s && citeSugg(s, "end"), Enter: () => s && citeSugg(s, "end"),
    a: () => s && s.span && (S.map.suggestions[s.id] || {}).so && citeSugg(s, "span"),
    u: () => s && citeSugg(s, "cursor"),
    s: () => s && setStatus(s, eff(s) === "skipped" ? "open" : "skipped"), r: () => s && setStatus(s, "rejected"),
    x: () => s && toggleSelect(s), g: () => citeSelected("end"), G: () => citeSelected("cursor"), m: () => { if (s) { S.noteOpen = s.id; renderPanel(true); const ta = $(`.card[data-id="${s.id}"] textarea`); if (ta) ta.focus(); } },
    c: () => commentDialog(s), h: () => { S.showSkipped = !S.showSkipped; renderPanel(true); },
    "/": () => { showTab("search"); $("#q").focus(); }, i: () => cm.focus(), "?": () => ($("#help").hidden = false),
    Escape: () => { $("#help").hidden = true; $("#lightbox").hidden = true; },
  }[k];
  if (handled) { ev.preventDefault(); await handled(); }
});

/* ------------------------------------------------------------------ save + disk sync */
let saving = null;   // single flight: a second save while one runs waits for it and then saves the newest buffer
async function save(force, auto) {
  if (saving) { const p = saving; await p.catch(() => {}); if (saving === p) saving = null; if (saving) return saving; }
  if (auto && !isDirty()) return;
  saving = doSave(force, auto);
  try { return await saving; } finally { saving = null; }
}
function bibSummary(b) {
  if (!b) return "";
  let s = "";
  if ((b.added || []).length) s += ` · added to references.bib: ${b.added.map((a) => a.key).join(", ")}`;
  if ((b.missing || []).length) s += ` · NO bib entry found for: ${b.missing.join(", ")}`;
  const same = Object.entries(b.same_as || {});
  if (same.length) s += ` · ${same.map(([k, v]) => `${k} is ${v} in your bib — cite ${v} instead`).join("; ")}`;
  const rc = Object.entries(b.removed_chars || {});
  if (rc.length) s += ` · removed characters in ${rc.map(([k, c]) => k + " (" + c + ")").join(", ")}`;
  if (b.error) s += ` · bib update failed: ${b.error}`;
  return s;
}

async function doSave(force, auto) {
  if (!S.file) return;
  const text = cm.getValue();
  const gen = cm.changeGeneration();
  try {
    const r = await api("/api/save", { name: S.file, text, base_hash: S.baseHash, force: !!force });
    S.baseHash = r.hash; S.cleanGen = gen; S.saveConflict = false; updateDirty(); hideBanner();
    const bad = !!(r.bib && ((r.bib.missing || []).length || Object.keys(r.bib.same_as || {}).length));
    if (!auto) toast(r.unchanged ? "No changes" : "Saved " + S.file + bibSummary(r.bib), bad);
    else {
      // auto-save: quiet, except when the bib changed or a new problem appeared (not on every save)
      const note = JSON.stringify([r.bib && r.bib.missing, r.bib && r.bib.same_as, r.bib && r.bib.error]);
      if ((r.bib && (r.bib.added || []).length) || (bad && note !== S.lastBibNote))
        toast("Auto-saved " + S.file + bibSummary(r.bib), bad);
      S.lastBibNote = note;
      $("#save").title = `Save (Ctrl/Cmd+S) · auto-saved ${new Date().toLocaleTimeString()}`;
    }
    if (r.bib && (r.bib.added || []).length) await fetchData();   // in-bib badges
    await refreshAll();
  } catch (e) {
    if (e.status === 409) {
      S.saveConflict = true; updateDirty();   // auto-save pauses until this is resolved
      showBanner(`<b>${esc(S.file)} changed on disk</b> since it was loaded. Saving now would overwrite those changes${S.autosave ? " (auto-save is paused)" : ""}.`,
        [["Reload from disk (discard mine)", () => { S.saveConflict = false; return openFile(S.file, true).then(() => toast("Reloaded")); }],
          ["Overwrite with my version", () => { S.saveConflict = false; return save(true); }], ["Cancel", hideBanner]], true);
    } else {
      toast((auto ? "Auto-save failed: " : "Save failed: ") + e.message, true);
      if (auto) scheduleAutosave(10000);   // retry later (server restarting, network)
    }
  }
}

function showBanner(html, buttons, bad) {
  const b = $("#banner");
  b.className = "banner" + (bad ? " bad" : "");
  b.innerHTML = `<span>${html}</span>` + buttons.map((x, k) => `<button class="btn sm" data-k="${k}">${esc(x[0])}</button>`).join("");
  b.hidden = false;
  $$("button", b).forEach((btn) => (btn.onclick = () => buttons[+btn.dataset.k][1]()));
}
function hideBanner() { $("#banner").hidden = true; S.diskBanner = null; }

async function pollDisk() {
  if (!S.file || document.hidden) return;
  try {
    const r = await api("/api/filestat?name=" + encodeURIComponent(S.file));
    if (r.hash !== S.baseHash && S.diskBanner !== r.hash) {
      S.diskBanner = r.hash;
      if (!isDirty()) showBanner(`${esc(S.file)} was changed on disk (e.g. in another editor).`,
        [["Reload", () => openFile(S.file, true).then(() => toast("Reloaded"))], ["Ignore", () => { $("#banner").hidden = true; }]]);
      else showBanner(`${esc(S.file)} changed on disk and you have unsaved changes.`,
        [["Reload (discard mine)", () => openFile(S.file, true)], ["Keep mine (overwrite on save)", () => { S.baseHash = r.hash; hideBanner(); }]], true);
    }
  } catch (e) { /* server restarting */ }
}

async function pollState() {
  if (!S.file || document.hidden) return;
  try {
    const r = await api("/api/state");
    setLive(r.live);
    if (r.version !== S.version && !S.segInflight) {
      await fetchData();
      await segmentNow();
      if (S.tab === "comments") renderComments();
      if (S.tab === "feedback") renderFbOverview();
    }
  } catch (e) { setLive({ status: "offline", error: "server not reachable" }); }
}

function setLive(l) {
  if (!l) return;
  S.live = l;
  const el = $("#live");
  const st = l.status || "off";
  el.className = "live " + (st.startsWith("loading") ? "loading" : st);
  const label = { ready: "live ready", busy: "live: searching…", off: "live off", offline: "live suggestions offline" }[st] || "live: " + st;
  $("span", el).textContent = label + (l.queue ? ` · ${l.queue} queued` : "");
  el.title = (l.busy ? "Working on: " + l.busy + "\n" : "") + (l.error ? "Last issue: " + l.error + "\n" : "") + `${l.done || 0} sentences processed`;
}

/* ------------------------------------------------------------------ overview strip */
function sectionStats() {
  const secs = [];
  S.units.forEach((u, i) => {
    let s = secs[secs.length - 1];
    if (!s || s.name !== u.section) { s = { name: u.section || "(start)", first: i, o: 0, c: 0, k: 0, units: [] }; secs.push(s); }
    s.units.push(i);
    for (const x of S.byUnit[i] || []) {
      if (x.source === "engine") continue;
      const st = eff(x);
      if (st === "open") s.o++; else if (st === "cited") s.c++; else s.k++;
    }
  });
  return secs;
}
function renderOverview() {
  const secs = sectionStats();
  $("#overview").innerHTML = secs.map((s, k) => {
    const t = s.o + s.c + s.k || 1;
    return `<div class="ov" data-k="${k}" data-first="${s.first}" title="${esc(s.name)}\n${s.o} open · ${s.c} cited · ${s.k} skipped/rejected">
      <span class="ov-name">${esc(s.name)}</span>
      <span class="ov-bar"><span class="o" style="width:${100 * s.o / t}%"></span><span class="c" style="width:${100 * s.c / t}%"></span><span class="s" style="width:${100 * s.k / t}%"></span></span>
      <span class="ov-num">${s.o} open · ${s.c} ✓ · ${s.k} skip</span></div>`;
  }).join("");
  S.secs = secs;
  renderOverviewCurrent();
}
function renderOverviewCurrent() {
  $$(".ov").forEach((el) => {
    const s = S.secs && S.secs[+el.dataset.k];
    el.classList.toggle("cur", !!s && s.units.includes(S.cur));
  });
}
$("#overview").addEventListener("click", (ev) => {
  const el = ev.target.closest(".ov");
  if (!el) return;
  const s = S.secs[+el.dataset.k];
  const i = s.units.find((j) => unitState(j).open) ?? s.first;
  setCurrent(i, { moveCursor: true });
});

/* ------------------------------------------------------------------ tabs: search, comments, orphans */
function showTab(name) {
  S.tab = name;
  $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  for (const t of ["sentence", "search", "comments", "orphans", "feedback"]) $("#tab-" + t).hidden = t !== name;
  if (name === "comments") renderComments();
  if (name === "orphans") renderOrphans();
  if (name === "feedback") renderFbOverview();
  renderChapFb();
}
$$(".tab-btn").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));

function renderCounts() {
  const open = S.data.comments.filter((c) => c.status === "open").length;
  const ans = S.data.comments.filter((c) => c.status === "answered").length;
  const nc = $("#nComments");
  nc.textContent = open || ans ? [open ? `${open} open` : "", ans ? `${ans} answered` : ""].filter(Boolean).join(" · ") : "";
  nc.title = "open = waiting for Claude, answered = reply available (resolve when done)";
  $("#nOrphans").textContent = ((S.orphans || []).length + (S.fbOrphans || []).length) || "";
}

$("#searchForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const q = $("#q").value.trim();
  if (q.length < 2) return;
  $("#searchInfo").textContent = "Searching…";
  try {
    const r = await api("/api/search?q=" + encodeURIComponent(q) + "&k=15");
    S.search = { q, results: r.results };
    $("#searchInfo").textContent = `${r.results.length} papers · ${r.mode}${S.cur >= 0 ? " · actions apply to line " + (unitLine(S.cur) + 1) : ""}`;
    renderSearch();
  } catch (e) { $("#searchInfo").textContent = "Search failed: " + e.message; }
});

function renderSearch() {
  const box = $("#searchResults");
  if (!S.search) { box.innerHTML = ""; return; }
  box.innerHTML = S.search.results.map((r, k) => {
    let authors = r.authors;
    try { const a = JSON.parse(r.authors || "[]"); authors = a.length > 3 ? a[0] + " et al." : a.join(", "); } catch (e) { /* plain */ }
    const inBib = S.bibKeys ? S.bibKeys.has(r.key) : r.in_bib;
    return `<article class="card" data-k="${k}">
      <div class="c-head"><span class="key">${esc(r.key)}</span>${inBib ? badge("bib-yes", "in bib") : badge("bib-no", "not in bib")}${r.is_review ? badge("v-review", "review") : ""}${r.match ? badge("src", r.match + " match", "matched by citation key / author name / year / title words") : ""}</div>
      <div class="c-title">${esc(r.title || "")}</div><div class="c-meta">${[authors, r.year, r.venue].filter(Boolean).map(esc).join(" · ")}</div>
      ${r.passages.map((p) => `<div class="passage">${esc(p.text.slice(0, 420))}${p.text.length > 420 ? "…" : ""} <span class="pg">${p.kind}${p.page ? " · p. " + p.page : ""}</span></div>`).join("")}
      <div class="c-links">${r.has_pdf ? `<a href="/pdf/${encodeURIComponent(r.key)}.pdf${r.passages[0] && r.passages[0].page ? "#page=" + r.passages[0].page : ""}" target="_blank">PDF</a>` : ""}${r.doi ? `<a href="https://doi.org/${esc(r.doi)}" target="_blank">DOI</a>` : ""}${r.arxiv ? `<a href="https://arxiv.org/abs/${esc(r.arxiv)}" target="_blank">arXiv</a>` : ""}<a href="#" data-sact="bib">BibTeX / add</a></div>
      <div class="c-actions"><button class="btn cite" data-sact="end">Cite at end</button><button class="btn" data-sact="cursor">At cursor</button>
        <button class="btn" data-sact="add" title="Attach as a suggestion card to the current sentence">Add as suggestion</button></div></article>`;
  }).join("") || `<div class="empty">No results.</div>`;
}
$("#searchResults").addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-sact]");
  if (!t) return;
  ev.preventDefault();
  const r = S.search.results[+t.closest(".card").dataset.k];
  const act = t.dataset.sact;
  if (act === "end" || act === "cursor") await citeKeys([r.key], act);
  else if (act === "bib") await bibDialog({ key: r.key });
  else if (act === "add") {
    if (S.cur < 0) return;
    const u = S.units[S.cur], p = r.passages[0] || {};
    const cur = S.cur;
    const x = await api("/api/suggestions", { name: S.file, anchor: u.norm, line: unitLine(S.cur) + 1, query: S.search.q,
      result: { ...r, authors: (() => { try { const a = JSON.parse(r.authors || "[]"); return a.length > 3 ? a[0] + " et al." : a.join(", "); } catch (e) { return r.authors; } })(), quote: p.text, page: p.page } });
    await refreshAll();
    if (x.duplicate) {
      // already a card here (often a collapsed engine candidate): show it instead
      if (x.source === "engine") S.openEngine[cur + "|"] = true;
      if (S.cur === cur) { S.focused = x.id; showTab("sentence"); renderPanel(true); markFocused(true); }
      toast(`${r.key} is already suggested here (${x.source}${x.status !== "open" ? ", " + x.status : ""}) — shown in the Sentence tab`);
    } else toast("Added to the sentence");
  }
});

async function renderComments() {
  const box = $("#tab-comments");
  const all = store.get("cAll", false), openOnly = store.get("cOpen", false);
  let r;
  try { r = await api("/api/comments" + (all ? "" : "?name=" + encodeURIComponent(S.file))); } catch (e) { box.textContent = e.message; return; }
  const cs = r.comments.filter((c) => !openOnly || c.status !== "resolved");
  box.innerHTML = `<div class="filters"><button class="btn sm ${all ? "on" : ""}" data-f="all">All chapters</button>
    <button class="btn sm ${openOnly ? "on" : ""}" data-f="open">Hide resolved</button><span class="muted small">${cs.length} comment(s). Claude answers via <code>python -m citeditor.comments</code>.</span></div>` +
    (cs.map((c) => { const chap = !!(c.feedback && c.feedback.general) || (!!c.feedback_id && !c.anchor);
      return `<div class="cm-item" data-cid="${c.id}"><div><b>#${c.id}</b> <span class="st-b cst-${c.status}">${c.status}</span>
      <span class="muted small">${esc(c.chapter_file)} · ${chap ? "chapter-level" : `line ${c.current_line || "?"}${c.orphaned ? " · sentence not found" : ""}`} · ${esc(c.created)}</span></div>
      <div class="ctx${chap ? " muted" : ""}">${chap ? "(none: chapter-level supervisor feedback)" : esc(c.sentence || c.anchor)}</div>${c.span ? `<div class="small">Span: “${esc(c.span)}”</div>` : ""}
      ${c.suggestion ? `<div class="small">On suggestion <b>${esc(c.suggestion.key)}</b> — ${esc(c.suggestion.title || "")}</div>` : ""}
      ${c.feedback ? `<div class="small fb-ref">On feedback <b>${esc(c.feedback.item_id)}</b> (${esc(c.feedback.reviewer)}${c.feedback.general ? ", chapter-level" : ""}): ${esc((c.feedback.comment || "").slice(0, 160))}</div>` : ""}
      <div>${esc(c.text)}</div>${c.reply ? `<div class="reply"><b>${esc(c.reply_by || "reply")}</b> <span class="muted small">${esc(c.replied || "")}</span><br>${esc(c.reply)}</div>` : ""}
      <div class="c-actions"><button class="btn sm" data-c="go">Go to sentence</button>
      ${c.status !== "resolved" ? `<button class="btn sm" data-c="resolve">Resolve</button>` : `<button class="btn sm" data-c="reopen">Reopen</button>`}
      <button class="btn sm ghost" data-c="delete">Delete</button></div></div>`; }).join("") || `<div class="empty">No comments yet. Use “Comment” on a sentence or card.</div>`);
  S.commentsCache = r.comments;
}
$("#tab-comments").addEventListener("click", async (ev) => {
  const f = ev.target.closest("[data-f]");
  if (f) { const k = f.dataset.f === "all" ? "cAll" : "cOpen"; store.set(k, !store.get(k, false)); renderComments(); return; }
  const b = ev.target.closest("[data-c]");
  if (!b) return;
  const cid = +b.closest("[data-cid]").dataset.cid;
  const c = (S.commentsCache || []).find((x) => x.id === cid);
  if (b.dataset.c === "go" && c) {
    if (c.chapter_file !== S.file) await openFile(c.chapter_file);
    if (c.feedback_id && S.fbById[c.feedback_id]) { await fbJump(S.fbById[c.feedback_id]); return; }
    const i = unitOf(c.anchor);
    if (i !== null) { setCurrent(i, { moveCursor: true }); showTab("sentence"); } else toast("Sentence not found (orphaned)", true);
  } else if (b.dataset.c === "delete") {
    if (confirm("Delete comment #" + cid + "?")) { await api("/api/comments/" + cid, undefined, "DELETE"); await refreshAll(); renderComments(); }
  } else {
    await api(`/api/comments/${cid}/status`, { status: b.dataset.c === "resolve" ? "resolved" : "open" });
    await refreshAll(); renderComments();
  }
});

function renderOrphans() {
  const box = $("#tab-orphans");
  const groups = {};
  for (const s of S.orphans || []) (groups[s.anchor] = groups[s.anchor] || []).push(s);
  const ents = Object.entries(groups);
  box.innerHTML = `<p class="muted small">Suggestions whose sentence no longer exists (deleted or rewritten beyond recognition). Attach them to the current sentence${S.cur >= 0 ? ` (line ${unitLine(S.cur) + 1})` : ""} or reject them.</p>` +
    (ents.map(([a, ss]) => `<section class="group"><div class="box"><span class="lbl">was</span>${esc(a)} <span class="muted small">(line ~${ss[0].anchor_line_hint ? Math.round(ss[0].anchor_line_hint) : "?"})</span>
      <div class="c-actions"><button class="btn sm" data-o="attach" data-a="${esc(a)}">Attach all to current sentence</button></div></div>
      ${ss.map((s) => `<div class="cm-item" data-id="${s.id}"><span class="key">${esc(s.key)}</span> ${badge("src", s.source)} ${s.verdict ? badge("v-" + s.verdict.replace(/\s+/g, "-"), s.verdict) : ""} <span class="muted small">${esc(s.title || "")}</span>
        <div class="c-actions"><button class="btn sm" data-o="one">Attach to current</button><button class="btn sm" data-o="reject">${s.status === "rejected" ? "rejected" : "Reject"}</button></div></div>`).join("")}</section>`).join("")
    || `<div class="empty">No orphaned suggestions.</div>`) + fbOrphansHtml();
}
$("#tab-orphans").addEventListener("click", async (ev) => {
  if (await fbOrphanClick(ev)) return;
  const b = ev.target.closest("[data-o]");
  if (!b || S.cur < 0) return;
  const u = S.units[S.cur];
  const ids = b.dataset.o === "attach" ? (S.orphans || []).filter((s) => s.anchor === b.dataset.a).map((s) => s.id) : [+b.closest("[data-id]").dataset.id];
  for (const id of ids) {
    if (b.dataset.o === "reject") await api(`/api/suggestions/${id}/status`, { status: "rejected" });
    else await api(`/api/suggestions/${id}/reanchor`, { anchor: u.norm, line: unitLine(S.cur) + 1 });
  }
  await refreshAll(); renderOrphans();
});

/* ------------------------------------------------------------------ misc UI */
$("#file").onchange = (e) => openFile(e.target.value);
$("#save").onclick = () => save();

/* auto-save: ~1.5 s after the last change; paused while the file changed on disk (conflict banner) */
const AUTOSAVE_LS = "citeditor.autosave";
try { S.autosave = localStorage.getItem(AUTOSAVE_LS) !== "0"; } catch (e) { S.autosave = true; }
$("#autosave").checked = S.autosave;
$("#autosave").onchange = () => {
  S.autosave = $("#autosave").checked;
  try { localStorage.setItem(AUTOSAVE_LS, S.autosave ? "1" : "0"); } catch (e) { /* private mode */ }
  updateDirty();
  if (S.autosave) scheduleAutosave(200);
};
function scheduleAutosave(ms) {
  clearTimeout(S.asTimer);
  if (!S.autosave) return;
  S.asTimer = setTimeout(() => { if (S.autosave && !S.saveConflict && isDirty()) save(false, true); }, ms || 1500);
}
cm.on("changes", () => scheduleAutosave());
document.addEventListener("visibilitychange", () => {
  if (document.hidden && S.autosave && !S.saveConflict && isDirty()) save(false, true);   // leaving the tab: flush
});
$("#prevSent").onclick = () => moveSentence(-1);
$("#nextSent").onclick = () => moveSentence(1);
$("#nextOpen").onclick = () => nextOpen();
$("#reimport").onclick = async () => {
  toast("Importing…");
  try { const r = await api("/api/import", {}); toast(`Import: ${r.inserted} new, ${r.updated} refreshed`); await refreshAll(); }
  catch (e) { toast("Import failed: " + e.message, true); }
};
$("#helpBtn").onclick = () => ($("#help").hidden = false);
$("#helpClose").onclick = () => ($("#help").hidden = true);
$("#help").onclick = (e) => { if (e.target.id === "help") $("#help").hidden = true; };
window.addEventListener("beforeunload", (e) => { if (isDirty()) { e.preventDefault(); e.returnValue = ""; } });

(function divider() {
  const d = $("#divider"), pane = $("#editorPane");
  const w = store.get("split", null);
  if (w) pane.style.flexBasis = w + "%";
  d.addEventListener("mousedown", (ev) => {
    ev.preventDefault(); d.classList.add("drag");
    const move = (e) => { const pct = Math.max(25, Math.min(80, 100 * e.clientX / window.innerWidth)); pane.style.flexBasis = pct + "%"; store.set("split", pct); cm.refresh(); };
    const up = () => { d.classList.remove("drag"); document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); cm.refresh(); };
    document.addEventListener("mousemove", move); document.addEventListener("mouseup", up);
  });
})();

setInterval(pollState, 2500);
setInterval(pollDisk, 3000);
// start after feedback.js (loaded after this file) has defined its functions
window.addEventListener("DOMContentLoaded", () => loadFiles().catch((e) => toast("Could not load: " + e.message, true)));
