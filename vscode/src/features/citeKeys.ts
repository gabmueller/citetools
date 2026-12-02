/**
 * Pure helpers of feature C (no vscode import, unit-tested in test/unit/citeKeys.test.ts): \cite key parsing with
 * offsets, the /api/bib/keys response shape, which quick fixes a key gets, the diagnostic message.
 */

// ------------------------------------------------------------------------------------------------ parsing

/** One cited key in the text (UTF-16 offsets into the document text). */
export interface CiteOcc {
  key: string;
  start: number;
  end: number;
  /** offset of the \cite command and the end of its {...} argument */
  cmdStart: number;
  cmdEnd: number;
}

// same commands as citeditor/bib.py CITE_RE (\cite, \parencite, \textcite*, \cites, optional [..][..] args)
export const CITE_RE = /\\[A-Za-z]*cite[a-z]*\*?\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]*)\}/g;

/** Text with LaTeX comments blanked out (same length, so offsets stay valid). */
export function maskComments(text: string): string {
  return text.replace(/(^|[^\\])(%[^\n]*)/gm, (_m, pre: string, c: string) => pre + " ".repeat(c.length));
}

/** All keys of \cite-like commands outside comments, with their offsets. */
export function parseCites(text: string): CiteOcc[] {
  const masked = maskComments(text);
  const out: CiteOcc[] = [];
  CITE_RE.lastIndex = 0;
  for (let m = CITE_RE.exec(masked); m; m = CITE_RE.exec(masked)) {
    const argStart = m.index + m[0].length - 1 - m[1].length;
    let pos = 0;
    for (const part of m[1].split(",")) {
      const lead = part.length - part.trimStart().length;
      const key = part.trim();
      if (key && key !== "*")
        out.push({ key, start: argStart + pos + lead, end: argStart + pos + lead + key.length,
          cmdStart: m.index, cmdEnd: m.index + m[0].length });
      pos += part.length + 1;
    }
  }
  return out;
}

// ------------------------------------------------------------------------------------------------ server shapes

export interface KeyInfo {
  key: string;
  valid: boolean;
  in_bib: boolean;
  bib_file?: string | null;
  staged?: boolean;
  in_pool?: boolean;
  known?: boolean;
  title?: string | null;
  authors?: string[];
  year?: number | null;
  venue?: string | null;
  doi?: string | null;
  arxiv?: string | null;
  has_pdf?: boolean;
  close?: { key: string; in_bib: boolean; dist: number }[];
  resolve?: string | null;
  same_as?: string | null;
  addable?: boolean;
  add_origin?: string | null;
}

/** Quick fixes offered for a key (pure: unit-testable). */
export interface FixSpec {
  kind: "replace" | "add";
  title: string;
  key: string;
  preferred?: boolean;
}

export function fixesFor(info: KeyInfo): FixSpec[] {
  const out: FixSpec[] = [];
  const seen = new Set<string>();
  if (info.same_as) {
    out.push({ kind: "replace", key: info.same_as, title: `Did you mean ${info.same_as}? (same paper, in the bib)` });
    seen.add(info.same_as);
  }
  for (const c of info.close ?? [])
    if (c.in_bib && !seen.has(c.key)) {
      out.push({ kind: "replace", key: c.key, title: `Did you mean ${c.key}?` });
      seen.add(c.key);
    }
  if (info.addable) out.push({ kind: "add", key: info.key, title: `Add bib entry for ${info.key}` });
  // close pool keys only when the bib has no close key (a typo of a bib key should not list look-alike pool papers)
  const poolClose = seen.size ? [] : (info.close ?? []).filter((c) => !c.in_bib).slice(0, 3).map((c) => c.key);
  const pool = [info.resolve, ...poolClose];
  for (const k of pool)
    if (k && !seen.has(k)) {
      out.push({ kind: "replace", key: k, title: `Resolve to ${k} (pool paper, not in the bib yet)` });
      seen.add(k);
    }
  if (out.length) out[0].preferred = true;
  return out;
}

export function diagnosticMessage(info: KeyInfo): string {
  let msg = `citeditor: "${info.key}" is not in any thesis bib file`;
  if (!info.valid) return msg + " (not a valid key)";
  if (info.same_as) msg += `; the paper is in the bib as ${info.same_as}`;
  else if (info.close?.some((c) => c.in_bib)) msg += `; did you mean ${info.close.filter((c) => c.in_bib)[0].key}?`;
  else if (info.addable) msg += info.in_pool ? " (in the reference pool; an entry can be added)" : " (an entry can be added)";
  else if (info.resolve) msg += `; matches pool paper ${info.resolve}`;
  else msg += " and is unknown to the reference pool";
  return msg;
}
