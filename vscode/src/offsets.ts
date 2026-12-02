/**
 * The server counts offsets in Unicode code points (Python str indices); VS Code counts UTF-16 code units.
 * They differ only after characters outside the BMP (surrogate pairs). Build one OffsetMap per text you sent
 * to the server and convert every server offset through it before document.positionAt().
 *
 * No VS Code imports (unit-testable in node).
 */
export class OffsetMap {
  /** sorted UTF-16 indices of high surrogates that start a pair; empty for BMP-only text (the usual case) */
  private readonly pairs: number[] = [];

  constructor(text: string) {
    for (let i = 0; i < text.length - 1; i++) {
      const c = text.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff) {
        const d = text.charCodeAt(i + 1);
        if (d >= 0xdc00 && d <= 0xdfff) {
          this.pairs.push(i);
          i++;
        }
      }
    }
  }

  get identity(): boolean {
    return this.pairs.length === 0;
  }

  /** server (code point) offset -> UTF-16 offset */
  toUtf16(cp: number): number {
    if (!this.pairs.length) return cp;
    let off = cp;
    for (const p of this.pairs) {
      // pair at UTF-16 index p occupies code point index p - (#pairs before it)
      if (p < off) off++;
      else break;
    }
    return off;
  }

  /** UTF-16 offset -> server (code point) offset */
  toCodePoint(u16: number): number {
    if (!this.pairs.length) return u16;
    let n = 0;
    for (const p of this.pairs) {
      if (p + 1 < u16) n++;
      else break;
    }
    return u16 - n;
  }
}
