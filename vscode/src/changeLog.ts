/**
 * Moves a document offset forward through later edits, so a position remembered at document version V (a cursor
 * captured when code actions were computed, the end of a selection the sidebar's Selection box was opened for, the
 * cursor a search QuickPick was opened at) can be used at the current version.
 *
 * Offsets are UTF-16 (VS Code's document.offsetAt). No VS Code imports here (unit-testable in node); the wiring to
 * workspace.onDidChangeTextDocument is in ./docChanges.ts.
 */

/** One content change as VS Code reports it (TextDocumentContentChangeEvent). */
export interface Change {
  rangeOffset: number;
  rangeLength: number;
  text: string;
}

/**
 * Map `offset` through one change. Text inserted exactly at the offset, or a replacement that ends exactly at it,
 * moves it behind the new text (like a cursor while typing). Returns undefined when the offset lay strictly inside
 * a replaced or deleted range: the place it pointed at no longer exists.
 */
export function mapThroughChange(offset: number, c: Change): number | undefined {
  const end = c.rangeOffset + c.rangeLength;
  if (offset < c.rangeOffset) return offset;
  if (offset >= end) return offset + c.text.length - c.rangeLength;
  if (offset === c.rangeOffset) return offset; // start of a replaced range: stays in front of it
  return undefined;
}

/**
 * Map through all changes of one event. VS Code reports the changes of one event so that they can be applied one
 * after the other (multi-cursor edits come in descending position order), so they are applied in sequence.
 */
export function mapThroughChanges(offset: number, changes: readonly Change[]): number | undefined {
  let o: number | undefined = offset;
  for (const c of changes) {
    o = mapThroughChange(o, c);
    if (o === undefined) return undefined;
  }
  return o;
}

interface Entry {
  version: number;
  changes: Change[];
}

/** Per-document log of the recent change events (bounded), keyed by uri string. */
export class ChangeLog {
  private readonly logs = new Map<string, Entry[]>();
  /** highest version dropped from a log by the size limit (mapping from an older version is refused) */
  private readonly trimmed = new Map<string, number>();

  constructor(private readonly limit = 1000) {}

  /** Record one change event; `version` is the document version after it. */
  record(key: string, version: number, changes: readonly Change[]): void {
    if (!changes.length) return;
    let l = this.logs.get(key);
    if (!l) this.logs.set(key, (l = []));
    l.push({ version, changes: changes.map((c) => ({ rangeOffset: c.rangeOffset, rangeLength: c.rangeLength, text: c.text })) });
    if (l.length > this.limit) {
      const gone = l.splice(0, l.length - this.limit);
      this.trimmed.set(key, gone[gone.length - 1].version);
    }
  }

  forget(key: string): void {
    this.logs.delete(key);
    this.trimmed.delete(key);
  }

  /**
   * `offset` (taken at document version `from`) at version `to`. Undefined when the place was edited away, or when
   * the log does not reach back to `from` (too old, or the document was closed and reopened meanwhile).
   */
  map(key: string, offset: number, from: number, to: number): number | undefined {
    if (from === to) return offset;
    if (from > to) return undefined;
    if (from < (this.trimmed.get(key) ?? 0)) return undefined;
    const l = this.logs.get(key) ?? [];
    const later = l.filter((e) => e.version > from && e.version <= to);
    // the change that produced version `to` must have been seen (else the log missed edits)
    if (!later.length || later[later.length - 1].version !== to) return undefined;
    let o: number | undefined = offset;
    for (const e of later) {
      o = mapThroughChanges(o, e.changes);
      if (o === undefined) return undefined;
    }
    return o;
  }
}
