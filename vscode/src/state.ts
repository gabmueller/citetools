/**
 * Shared state + event bus between the feature modules.
 *
 *  - DocAnalysis: the latest /api/segment + /api/data result for an open chapter document. Feature A
 *    (editorMarks) owns segmentation (debounced on edits) and publishes it here; B and C read it instead of
 *    segmenting again.
 *  - CurrentSentence: the unit the editor cursor is in (A publishes, B renders the cards for it).
 *  - server version changes (polled from /api/state by extension.ts) and server (re)starts.
 */
import * as vscode from "vscode";
import type { DataResponse, SegmentResponse, Suggestion, SuggestionMap, Unit } from "./api";
import { OffsetMap } from "./offsets";

export interface DocAnalysis {
  uri: vscode.Uri;
  /** server file name (basename in texRoot, e.g. "02.tex") */
  file: string;
  /** document.version the segmentation was computed for */
  docVersion: number;
  /** the exact text sent to /api/segment */
  text: string;
  /** code point <-> UTF-16 conversion for `text` */
  offsets: OffsetMap;
  segment: SegmentResponse;
  data: DataResponse;
}

/** A suggestion together with its mapping in the current segmentation. */
export interface MappedSuggestion {
  s: Suggestion;
  map: SuggestionMap;
  /** VS Code range of the span in the document, when the span was found */
  spanRange?: vscode.Range;
}

export interface CurrentSentence {
  uri: vscode.Uri;
  file: string;
  unitIndex: number;
  /** unit.norm: the anchor suggestions/notes/comments are stored under */
  anchor: string;
  /** VS Code range of the unit in the document (converted from code points) */
  range: vscode.Range;
  plain: string;
  unit: Unit;
  /** suggestions mapped to this unit (any status; effective status in .map.st) */
  suggestions: MappedSuggestion[];
}

export type ServerStatus = "stopped" | "starting" | "ready" | "error";

export class CiteditorState implements vscode.Disposable {
  private readonly _onDidChangeCurrent = new vscode.EventEmitter<CurrentSentence | undefined>();
  /** cursor moved to another unit, or the current unit's suggestions changed */
  readonly onDidChangeCurrent = this._onDidChangeCurrent.event;

  private readonly _onDidChangeAnalysis = new vscode.EventEmitter<DocAnalysis>();
  /** a document was (re-)segmented / its data refreshed */
  readonly onDidChangeAnalysis = this._onDidChangeAnalysis.event;

  private readonly _onDidChangeVersion = new vscode.EventEmitter<number>();
  /** the server's data version changed (status change, import, comments CLI, ...): refetch what you show */
  readonly onDidChangeVersion = this._onDidChangeVersion.event;

  private readonly _onDidChangeServer = new vscode.EventEmitter<ServerStatus>();
  /** server started/stopped/restarted (the ApiClient's baseUrl may have changed) */
  readonly onDidChangeServer = this._onDidChangeServer.event;

  private readonly analyses = new Map<string, DocAnalysis>();
  private _current: CurrentSentence | undefined;
  private _version: number | undefined;
  private _server: ServerStatus = "stopped";

  get current(): CurrentSentence | undefined {
    return this._current;
  }
  get version(): number | undefined {
    return this._version;
  }
  get serverStatus(): ServerStatus {
    return this._server;
  }

  setCurrent(c: CurrentSentence | undefined): void {
    this._current = c;
    this._onDidChangeCurrent.fire(c);
  }

  getAnalysis(uri: vscode.Uri): DocAnalysis | undefined {
    return this.analyses.get(uri.toString());
  }
  setAnalysis(a: DocAnalysis): void {
    this.analyses.set(a.uri.toString(), a);
    this._onDidChangeAnalysis.fire(a);
  }
  deleteAnalysis(uri: vscode.Uri): void {
    this.analyses.delete(uri.toString());
  }

  setVersion(v: number): void {
    if (v === this._version) return;
    const first = this._version === undefined;
    this._version = v;
    if (!first) this._onDidChangeVersion.fire(v);
  }

  setServerStatus(s: ServerStatus): void {
    this._server = s;
    if (s !== "ready") this._version = undefined;
    void vscode.commands.executeCommand("setContext", "citeditor.serverReady", s === "ready");
    this._onDidChangeServer.fire(s);
  }

  dispose(): void {
    this._onDidChangeCurrent.dispose();
    this._onDidChangeAnalysis.dispose();
    this._onDidChangeVersion.dispose();
    this._onDidChangeServer.dispose();
  }
}

// ------------------------------------------------------------------------------------------------ helpers

/** VS Code range of server code-point offsets [from, to) in the analysed text. */
export function rangeOf(doc: vscode.TextDocument, offsets: OffsetMap, from: number, to: number): vscode.Range {
  return new vscode.Range(doc.positionAt(offsets.toUtf16(from)), doc.positionAt(offsets.toUtf16(to)));
}

/** Suggestions of an analysis grouped by unit index (orphans under -1). */
export function suggestionsByUnit(a: DocAnalysis): Map<number, MappedSuggestion[]> {
  const out = new Map<number, MappedSuggestion[]>();
  for (const s of a.data.suggestions) {
    const map = a.segment.suggestions[String(s.id)];
    if (!map) continue;
    const u = map.u ?? -1;
    if (!out.has(u)) out.set(u, []);
    out.get(u)!.push({ s, map });
  }
  return out;
}
