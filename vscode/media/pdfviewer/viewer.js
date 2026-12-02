// Built-in PDF viewer (webview): pdf.js loaded from blob: URLs, lazy page rendering, quote highlighting via the text layer.
(function () {
  const vscode = acquireVsCodeApi();
  const BASE = document.body.dataset.pdfjs;
  const $ = (id) => document.getElementById(id);
  const pagesEl = $("pages");
  let lib = null, doc = null, cur = null, scale = 1, fitScale = 1, rendered = new Map(), hlEls = [], hlIdx = 0;

  const post = (m) => vscode.postMessage(m);
  const log = (message) => post({ type: "log", message });

  async function loadLib() {
    if (lib) return lib;
    const [code, wcode] = await Promise.all([fetch(`${BASE}/pdf.min.mjs`).then((r) => r.text()),
      fetch(`${BASE}/pdf.worker.min.mjs`).then((r) => r.text())]);
    lib = await import(URL.createObjectURL(new Blob([code], { type: "text/javascript" })));
    lib.GlobalWorkerOptions.workerPort = new Worker(URL.createObjectURL(new Blob([wcode], { type: "text/javascript" })), { type: "module" });
    return lib;
  }

  // ---------------------------------------------------------------- quote matching on a page's text items
  const norm = (s) => s.normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/ﬀ/g, "ff").replace(/ﬁ/g, "fi")
    .replace(/ﬂ/g, "fl").replace(/ﬃ/g, "ffi").replace(/ﬄ/g, "ffl").toLowerCase().replace(/[^a-z0-9]/g, "");
  /** item index ranges [first, last] covering the quote (whole, else its beginning, else its end); null if not found */
  function findQuote(items, quote) {
    const q = norm(quote || "");
    if (q.length < 8) return null;
    let text = "";
    const owner = [];
    items.forEach((s, i) => { const n = norm(s); text += n; for (let k = 0; k < n.length; k++) owner.push(i); });
    for (const probe of [q, q.slice(0, 80), q.slice(-80), q.slice(0, 40)]) {
      if (probe.length < 8) continue;
      const at = text.indexOf(probe);
      if (at >= 0) return [owner[at], owner[at + probe.length - 1]];
    }
    return null;
  }

  // ---------------------------------------------------------------- pages
  function pageBox(n) { return pagesEl.querySelector(`.page[data-n="${n}"]`); }

  async function renderPage(n) {
    if (!doc || rendered.get(n) === scale) return;
    rendered.set(n, scale);
    const page = await doc.getPage(n);
    const vp = page.getViewport({ scale });
    const box = pageBox(n);
    box.style.width = `${vp.width}px`; box.style.height = `${vp.height}px`;
    box.innerHTML = "";
    const canvas = document.createElement("canvas");
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.floor(vp.width * ratio); canvas.height = Math.floor(vp.height * ratio);
    canvas.style.width = `${vp.width}px`; canvas.style.height = `${vp.height}px`;
    box.appendChild(canvas);
    await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp, transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined }).promise;
    const tl = document.createElement("div");
    tl.className = "textLayer";
    box.appendChild(tl);
    box.style.setProperty("--scale-factor", String(scale));
    const layer = new lib.TextLayer({ textContentSource: page.streamTextContent(), container: tl, viewport: vp });
    await layer.render();
    if (cur && n === cur.page) {
      const r = findQuote(layer.textContentItemsStr, cur.quote);
      hlEls = [];
      if (r) for (let i = r[0]; i <= r[1]; i++) { const el = layer.textDivs[i]; if (el) { el.classList.add("hl"); hlEls.push(el); } }
      return hlEls.length;
    }
  }

  const io = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) renderPage(Number(e.target.dataset.n)); }),
    { root: null, rootMargin: "600px 0px" });

  async function layout(keepPage) {
    rendered = new Map();
    pagesEl.innerHTML = "";
    const first = await doc.getPage(1);
    const vp = first.getViewport({ scale });
    for (let n = 1; n <= doc.numPages; n++) {
      const box = document.createElement("div");
      box.className = "page"; box.dataset.n = String(n);
      box.style.width = `${vp.width}px`; box.style.height = `${vp.height}px`;
      pagesEl.appendChild(box);
    }
    const target = keepPage || cur.page;
    const hl = await renderPage(target);          // before lazy rendering starts: this render does the highlighting
    pagesEl.querySelectorAll(".page").forEach((b) => io.observe(b));
    if (hlEls.length) hlEls[0].scrollIntoView({ block: "center" }); else pageBox(target).scrollIntoView({ block: "start" });
    return hl || 0;
  }

  function info() {
    $("title").textContent = cur ? cur.key : "";
    const n = currentPage();
    $("pageinfo").textContent = doc ? `p. ${n} / ${doc.numPages}` : "";
    $("hlNext").hidden = !hlEls.length;
  }
  function currentPage() {
    const boxes = [...pagesEl.querySelectorAll(".page")];
    const mid = window.scrollY + window.innerHeight / 2;   // the page in the middle of the view
    let n = 1;
    for (const b of boxes) if (b.offsetTop <= mid) n = Number(b.dataset.n);
    return n;
  }

  async function open(m) {
    try {
      $("msg").textContent = "Loading…";
      await loadLib();
      if (doc) { try { await doc.destroy(); } catch (e) { /* ignore */ } }
      doc = await lib.getDocument({ data: m.data }).promise;
      cur = { key: m.key, page: Math.min(Math.max(1, m.page || 1), doc.numPages), quote: m.quote || "" };
      const p1 = await doc.getPage(1);
      fitScale = Math.max(0.5, (document.documentElement.clientWidth - 32) / p1.getViewport({ scale: 1 }).width);
      scale = fitScale;
      const n = await layout();
      $("msg").textContent = cur.quote && !n ? "Quote not found on this page (text may differ from the extracted version)." : "";
      info();
      post({ type: "status", key: cur.key, page: cur.page, numPages: doc.numPages, highlights: n });
    } catch (e) {
      $("msg").textContent = "Could not open the PDF: " + e;
      log(String(e && e.stack || e));
      post({ type: "status", key: m.key, page: m.page || 1, numPages: 0, highlights: 0, error: String(e) });
    }
  }

  async function zoom(f) { if (!doc) return; const keep = currentPage(); scale = f === "fit" ? fitScale : Math.min(4, Math.max(0.3, scale * f)); await layout(keep); info(); }
  $("zoomIn").onclick = () => zoom(1.2);
  $("zoomOut").onclick = () => zoom(1 / 1.2);
  $("fit").onclick = () => zoom("fit");
  $("prev").onclick = () => { const n = Math.max(1, currentPage() - 1); pageBox(n)?.scrollIntoView({ block: "start" }); };
  $("next").onclick = () => { const n = Math.min(doc ? doc.numPages : 1, currentPage() + 1); pageBox(n)?.scrollIntoView({ block: "start" }); };
  $("hlNext").onclick = () => { if (hlEls.length) { hlEls[hlIdx % hlEls.length].scrollIntoView({ block: "center" }); hlIdx++; } };
  window.addEventListener("scroll", () => info(), { passive: true });
  window.addEventListener("message", (e) => { if (e.data && e.data.type === "open") open(e.data); });
  post({ type: "ready" });
})();
