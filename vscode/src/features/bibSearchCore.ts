/**
 * Feature D helpers without VS Code imports (unit-tested in test/unit/bibSearch.test.ts): bib summaries and the
 * quiet-notification rule of the save hook, search result formatting, key validation, a per-key serial queue.
 */
import type { BibAddMissingResult, SearchResult } from "../api";

/** Result of POST /api/bib/sync (server.py): the bib step of /api/save, without writing the .tex. */
export interface BibSyncResponse {
  ok: boolean;
  hash: string;
  on_disk: boolean;
  bib: BibAddMissingResult & { same_as?: Record<string, string> };
}

/** Same wording as the web UI's bibSummary(): " · added to references.bib: A, B · NO bib entry found for: C ..." */
export function bibSummary(b: BibSyncResponse["bib"] | undefined): string {
  if (!b) return "";
  let s = "";
  if ((b.added || []).length) s += ` · added to references.bib: ${b.added.map((a) => a.key).join(", ")}`;
  if ((b.missing || []).length) s += ` · NO bib entry found for: ${b.missing.join(", ")}`;
  const same = Object.entries(b.same_as || {});
  if (same.length) s += ` · ${same.map(([k, v]) => `${k} is ${v} in your bib — cite ${v} instead`).join("; ")}`;
  const rc = Object.entries(b.removed_chars || {});
  if (rc.length) s += ` · removed characters in ${rc.map(([k, c]) => `${k} (${String(c)})`).join(", ")}`;
  if (b.error) s += ` · bib update failed: ${b.error}`;
  return s;
}

/**
 * The web UI's auto-save rule: stay quiet, except when entries were added or a problem appears that was not
 * already reported on the previous save of the same file (missing keys, same_as, error).
 */
export function quietRule(b: BibSyncResponse["bib"] | undefined, lastNote: string | undefined):
    { notify: boolean; bad: boolean; note: string } {
  const bad = !!(b && ((b.missing || []).length || Object.keys(b.same_as || {}).length || b.error));
  const note = JSON.stringify([b?.missing ?? null, b?.same_as ?? null, b?.error ?? null]);
  const added = !!(b && (b.added || []).length);
  return { notify: added || (bad && note !== lastNote), bad, note };
}

/** authors as stored in the pool (JSON list or plain string) -> "A, B, C" or "A et al." */
export function authorsShort(authors: unknown): string {
  if (!authors) return "";
  if (Array.isArray(authors)) return authors.length > 3 ? `${authors[0]} et al.` : authors.join(", ");
  if (typeof authors === "string") {
    try {
      const a = JSON.parse(authors);
      if (Array.isArray(a)) return authorsShort(a);
    } catch {
      /* plain string */
    }
    return authors;
  }
  return String(authors);
}

export interface Passage {
  text: string;
  page?: number | null;
  kind?: string;
}

export function passages(r: SearchResult): Passage[] {
  const p = (r as { passages?: unknown }).passages;
  return Array.isArray(p) ? (p as Passage[]) : [];
}

/** label / description / detail of a search result row (QuickPickItem without VS Code types). */
export function resultRow(r: SearchResult & { p_support?: number | null }): { label: string; description: string; detail: string } {
  const bits = [authorsShort(r.authors), r.year ? String(r.year) : "", r.in_bib ? "in bib" : "not in bib"];
  if (r.match && r.match !== "text") bits.push(`${r.match} match`);
  if (r.is_review) bits.push("review");
  if (typeof r.p_support === "number") bits.push(`P(support) ${r.p_support.toFixed(2)}`);
  const p = passages(r)[0];
  const snippet = p?.text ? ` — “${p.text.replace(/\s+/g, " ").slice(0, 160)}${p.text.length > 160 ? "…" : ""}”${p.page ? ` (p. ${p.page})` : ""}` : "";
  return {
    label: r.key,
    description: bits.filter(Boolean).join(" · "),
    detail: `${r.title || ""}${snippet}`,
  };
}

/** keys the server accepts for pasted entries (bib.PASTE_KEY_RE is stricter than this; the server has the last word) */
export const KEY_RE = /^[A-Za-z0-9_.:+\-]{1,80}$/;

export function validKey(k: string): string | undefined {
  const t = k.trim();
  if (!t) return "key must not be empty";
  if (!KEY_RE.test(t)) return "only letters, digits and _ . : + - (no spaces)";
  return undefined;
}

export function looksLikeBibtex(text: string | undefined): boolean {
  return !!text && /@\s*[A-Za-z]+\s*[{(]/.test(text);
}

/**
 * Runs jobs per key one at a time; while one runs, further submissions for the same key coalesce into one
 * follow-up run with the latest argument (rapid saves -> at most one extra sync).
 */
export class SerialQueue<A, R> {
  private running = new Map<string, Promise<R | undefined>>();
  private pending = new Map<string, A>();

  constructor(private readonly job: (key: string, arg: A) => Promise<R>) {}

  submit(key: string, arg: A): Promise<R | undefined> {
    const cur = this.running.get(key);
    if (cur) {
      this.pending.set(key, arg);
      return cur; // the running loop picks up the pending argument before it resolves
    }
    const p: Promise<R | undefined> = (async () => {
      let a: A | undefined = arg;
      let last: R | undefined;
      while (a !== undefined) {
        this.pending.delete(key);
        try {
          last = await this.job(key, a);
        } catch {
          last = undefined;
        }
        a = this.pending.get(key);
      }
      return last;
    })().finally(() => this.running.delete(key));
    this.running.set(key, p);
    return p;
  }

  /** resolves when nothing is running */
  async idle(): Promise<void> {
    while (this.running.size) await Promise.all([...this.running.values()]);
  }
}
