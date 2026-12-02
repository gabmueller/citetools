"""SQLite store (data/citeditor.sqlite) and the versionable user-state export (data/user_state.json)."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent              # citeditor/ (static/, tests/)
REPO = ROOT.parent
sys.path.insert(0, str(REPO))
from citetools_config import CFG  # noqa: E402  (shared config, see citetools.example.toml)

DATA = Path(os.environ.get("CITEDITOR_DATA") or CFG.citeditor_data)
REFENGINE = REPO / "refengine"                                # refengine code (llm.py, s7_match.py)
REF_DATA = Path(os.environ.get("REFENGINE_DATA") or CFG.refengine_data)   # refpool.sqlite, text.sqlite, pdf/
REF_OUT = Path(os.environ.get("REFENGINE_OUT") or CFG.refengine_out)      # citation tables, shortlists, reviews
_thesis = os.environ.get("CITEDITOR_THESIS") or CFG.thesis
THESIS = Path(_thesis) if _thesis else Path.cwd()
CHAPTERS_DIR = THESIS / CFG.get("paths.chapters_dir")
BIB_FILE = THESIS / CFG.get("paths.bib")
TZ = ZoneInfo(CFG.get("thesis.timezone")) if CFG.get("thesis.timezone") else datetime.now().astimezone().tzinfo

SCHEMA = """
CREATE TABLE IF NOT EXISTS suggestions (
  id INTEGER PRIMARY KEY,
  chapter_file TEXT NOT NULL, anchor TEXT NOT NULL, anchor_line_hint REAL, span TEXT,
  key TEXT NOT NULL, title TEXT, authors TEXT, year INTEGER, venue TEXT, doi TEXT, arxiv TEXT, in_pool INTEGER,
  verdict TEXT, qual TEXT, confidence TEXT, reasoning TEXT, quote TEXT, page INTEGER, quote_check TEXT,
  source TEXT NOT NULL, source_detail TEXT, status TEXT NOT NULL DEFAULT 'open',
  created TEXT, updated TEXT, history_json TEXT DEFAULT '[]',
  rec INTEGER, role TEXT, placeholder INTEGER DEFAULT 0, rank REAL, orig_key TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS ix_s_file ON suggestions(chapter_file, anchor);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY, suggestion_id INTEGER, chapter_file TEXT, anchor TEXT, text TEXT, created TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY, chapter_file TEXT, anchor TEXT, line_hint REAL, span TEXT, suggestion_id INTEGER,
  text TEXT, status TEXT DEFAULT 'open', created TEXT, reply TEXT, reply_by TEXT, replied TEXT
);
CREATE TABLE IF NOT EXISTS sentence_notes (
  id INTEGER PRIMARY KEY, chapter_file TEXT, anchor TEXT, line_hint REAL, source TEXT, needs_citation INTEGER,
  note TEXT, orig_key TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS live_done (chapter_file TEXT, anchor TEXT, created TEXT, n INTEGER,
  PRIMARY KEY (chapter_file, anchor));
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY, fid TEXT UNIQUE NOT NULL, source_file TEXT, source_path TEXT, source_pdf TEXT,
  reviewer TEXT, chapter INTEGER, chapter_file TEXT NOT NULL, item_id TEXT, page INTEGER, annot_types TEXT,
  comment TEXT, marked_text TEXT, pdf_context TEXT, sentence_tex TEXT, line_hint REAL, span TEXT, match TEXT,
  category TEXT, summary TEXT, addressed_guess TEXT, addressed_reason TEXT, image TEXT, thread_json TEXT,
  anchor TEXT NOT NULL DEFAULT '', general INTEGER DEFAULT 0, ord INTEGER,
  status TEXT NOT NULL DEFAULT 'open', response TEXT DEFAULT '', history_json TEXT DEFAULT '[]', created TEXT,
  updated TEXT
);
CREATE INDEX IF NOT EXISTS ix_f_file ON feedback(chapter_file, anchor);
"""
FEEDBACK_STATUS = ("open", "addressed", "wont_fix", "discuss")
# columns added after the first release (ALTER TABLE on older databases)
MIGRATIONS = [("comments", "feedback_id", "INTEGER")]

SUGG_COLS = ["id", "chapter_file", "anchor", "anchor_line_hint", "span", "key", "title", "authors", "year", "venue",
             "doi", "arxiv", "in_pool", "verdict", "qual", "confidence", "reasoning", "quote", "page", "quote_check",
             "source", "source_detail", "status", "created", "updated", "history_json", "rec", "role", "placeholder",
             "rank", "orig_key"]
SOURCE_PRIO = {"review": 0, "ideas": 1, "manual": 2, "live": 3, "engine": 4}


def now() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


class Store:
    def __init__(self, path: Path | str | None = None, export_path: Path | str | None = None):
        self.path = Path(path or DATA / "citeditor.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fresh = not self.path.exists()
        self.export_path = Path(export_path) if export_path else self.path.parent / "user_state.json"
        self.lock = threading.RLock()
        self.con = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)
        for tab, col, typ in MIGRATIONS:
            have = {r[1] for r in self.con.execute(f"PRAGMA table_info({tab})")}
            if col not in have:
                self.con.execute(f"ALTER TABLE {tab} ADD COLUMN {col} {typ}")
        self.con.commit()
        self.version = int(time.time() * 1000)
        self.on_comments_change = None   # callback (set by server/CLI) to regenerate comments_inbox.md
        self._export_enabled = True

    # ------------------------------------------------------------------ basics
    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.con.execute(sql, args).fetchall()

    def x(self, sql: str, args=()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.con.execute(sql, args)
            self.con.commit()
            return cur

    def bump(self):
        self.version += 1

    def meta_get(self, k: str, default=None):
        r = self.q("SELECT v FROM meta WHERE k=?", (k,))
        return r[0]["v"] if r else default

    def meta_set(self, k: str, v: str):
        self.x("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))

    # ------------------------------------------------------------------ suggestions
    def suggestions(self, chapter_file: str | None = None) -> list[dict]:
        if chapter_file:
            rows = self.q("SELECT * FROM suggestions WHERE chapter_file=?", (chapter_file,))
        else:
            rows = self.q("SELECT * FROM suggestions")
        return [dict(r) for r in rows]

    def suggestion(self, sid: int) -> dict | None:
        r = self.q("SELECT * FROM suggestions WHERE id=?", (sid,))
        return dict(r[0]) if r else None

    def find_suggestion(self, chapter_file: str, anchor: str, span: str | None, key: str) -> dict | None:
        r = self.q("SELECT * FROM suggestions WHERE chapter_file=? AND anchor=? AND IFNULL(span,'')=? AND key=? "
                   "ORDER BY id", (chapter_file, anchor, span or "", key))
        return dict(r[0]) if r else None

    def insert_suggestion(self, rec: dict, export: bool = True) -> int:
        rec = dict(rec)
        rec.setdefault("created", now())
        rec.setdefault("updated", rec["created"])
        rec.setdefault("status", "open")
        rec.setdefault("history_json", "[]")
        cols = [c for c in SUGG_COLS if c in rec and c != "id"]
        with self.lock:
            cur = self.con.execute(f"INSERT INTO suggestions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                                   [rec[c] for c in cols])
            self.con.commit()
        self.bump()
        if export:
            self.export()
        return cur.lastrowid

    def set_status(self, sid: int, status: str, export: bool = True):
        assert status in ("open", "cited", "skipped", "rejected")
        s = self.suggestion(sid)
        if not s:
            raise KeyError(sid)
        if s["status"] == status:
            return
        hist = json.loads(s["history_json"] or "[]")
        hist.append({"t": now(), "status": [s["status"], status]})
        self.x("UPDATE suggestions SET status=?, updated=?, history_json=? WHERE id=?",
               (status, now(), json.dumps(hist), sid))
        self.bump()
        if export:
            self.export()

    def reanchor(self, chapter_file: str, old: str, new: str, line: float | None, score: float, how: str = "fuzzy"):
        """Move everything anchored at `old` to `new` (suggestions keep the old anchor in their history)."""
        if old == new:
            return
        t = now()
        with self.lock:
            rows = self.con.execute("SELECT id, history_json FROM suggestions WHERE chapter_file=? AND anchor=?",
                                    (chapter_file, old)).fetchall()
            for r in rows:
                hist = json.loads(r["history_json"] or "[]")
                hist.append({"t": t, "anchor_from": old, "score": round(score, 3), "how": how})
                self.con.execute("UPDATE suggestions SET anchor=?, anchor_line_hint=?, history_json=? WHERE id=?",
                                 (new, line, json.dumps(hist), r["id"]))
            for r in self.con.execute("SELECT id, history_json FROM feedback WHERE chapter_file=? AND anchor=? AND "
                                      "general=0", (chapter_file, old)).fetchall():
                hist = json.loads(r["history_json"] or "[]")
                hist.append({"t": t, "anchor_from": old, "score": round(score, 3), "how": how})
                self.con.execute("UPDATE feedback SET anchor=?, line_hint=?, history_json=? WHERE id=?",
                                 (new, line, json.dumps(hist), r["id"]))
            for tab, col in (("notes", None), ("comments", "line_hint"), ("sentence_notes", "line_hint")):
                if col:
                    self.con.execute(f"UPDATE {tab} SET anchor=?, {col}=? WHERE chapter_file=? AND anchor=?",
                                     (new, line, chapter_file, old))
                else:
                    self.con.execute(f"UPDATE {tab} SET anchor=? WHERE chapter_file=? AND anchor=?",
                                     (new, chapter_file, old))
            self.con.commit()
        self.bump()

    def prior_anchors(self, chapter_file: str) -> dict[str, list[str]]:
        """{current anchor: earlier anchors from the suggestions' history, most recent first}."""
        out: dict[str, list[str]] = {}
        for r in self.q("SELECT anchor, history_json FROM suggestions WHERE chapter_file=? AND "
                        "history_json LIKE '%anchor_from%' UNION ALL SELECT anchor, history_json FROM feedback WHERE "
                        "chapter_file=? AND general=0 AND history_json LIKE '%anchor_from%'",
                        (chapter_file, chapter_file)):
            lst = out.setdefault(r["anchor"], [])
            for h in reversed(json.loads(r["history_json"] or "[]")):
                p = h.get("anchor_from")
                if p and p != r["anchor"] and p not in lst:
                    lst.append(p)
        return out

    def set_line_hints(self, chapter_file: str, pairs: list[tuple[str, float]]):
        with self.lock:
            self.con.executemany("UPDATE suggestions SET anchor_line_hint=? WHERE chapter_file=? AND anchor=? AND "
                                 "IFNULL(anchor_line_hint,-1)<>?", [(l, chapter_file, a, l) for a, l in pairs])
            self.con.executemany("UPDATE comments SET line_hint=? WHERE chapter_file=? AND anchor=?",
                                 [(l, chapter_file, a) for a, l in pairs])
            self.con.executemany("UPDATE feedback SET line_hint=? WHERE chapter_file=? AND anchor=? AND general=0",
                                 [(l, chapter_file, a) for a, l in pairs])
            self.con.commit()

    def anchors(self, chapter_file: str) -> list[tuple[str, float | None]]:
        rows = self.q("""SELECT anchor, MIN(anchor_line_hint) AS h FROM suggestions WHERE chapter_file=? GROUP BY anchor
                         UNION SELECT anchor, MIN(line_hint) FROM comments WHERE chapter_file=? GROUP BY anchor
                         UNION SELECT anchor, MIN(line_hint) FROM sentence_notes WHERE chapter_file=? GROUP BY anchor
                         UNION SELECT anchor, NULL FROM notes WHERE chapter_file=? GROUP BY anchor
                         UNION SELECT anchor, MIN(line_hint) FROM feedback WHERE chapter_file=? AND general=0
                           GROUP BY anchor""",
                      (chapter_file,) * 5)
        best: dict[str, float | None] = {}
        for r in rows:
            if not r["anchor"]:
                continue        # chapter-level feedback and its comments have no sentence
            if r["anchor"] not in best or (best[r["anchor"]] is None and r[1] is not None):
                best[r["anchor"]] = r[1]
        return list(best.items())

    # ------------------------------------------------------------------ notes
    def notes(self, chapter_file: str | None = None) -> list[dict]:
        if chapter_file:
            return [dict(r) for r in self.q("SELECT * FROM notes WHERE chapter_file=? ORDER BY id", (chapter_file,))]
        return [dict(r) for r in self.q("SELECT * FROM notes ORDER BY id")]

    def add_note(self, chapter_file: str, anchor: str, text: str, suggestion_id: int | None = None) -> int:
        t = now()
        cur = self.x("INSERT INTO notes (suggestion_id, chapter_file, anchor, text, created, updated) VALUES "
                     "(?,?,?,?,?,?)", (suggestion_id, chapter_file, anchor, text, t, t))
        self.bump()
        self.export()
        return cur.lastrowid

    def update_note(self, nid: int, text: str):
        if text.strip():
            self.x("UPDATE notes SET text=?, updated=? WHERE id=?", (text, now(), nid))
        else:
            self.x("DELETE FROM notes WHERE id=?", (nid,))
        self.bump()
        self.export()

    def delete_note(self, nid: int):
        self.x("DELETE FROM notes WHERE id=?", (nid,))
        self.bump()
        self.export()

    # ------------------------------------------------------------------ comments
    def comments(self, chapter_file: str | None = None, only_open: bool = False) -> list[dict]:
        sql, args = "SELECT * FROM comments WHERE 1=1", []
        if chapter_file:
            sql += " AND chapter_file=?"
            args.append(chapter_file)
        if only_open:
            sql += " AND status='open'"
        return [dict(r) for r in self.q(sql + " ORDER BY id", args)]

    def comment(self, cid: int) -> dict | None:
        r = self.q("SELECT * FROM comments WHERE id=?", (cid,))
        return dict(r[0]) if r else None

    def add_comment(self, chapter_file: str, anchor: str, text: str, line_hint=None, span=None,
                    suggestion_id=None, feedback_id=None) -> int:
        cur = self.x("INSERT INTO comments (chapter_file, anchor, line_hint, span, suggestion_id, text, status, created, "
                     "feedback_id) VALUES (?,?,?,?,?,?, 'open', ?, ?)",
                     (chapter_file, anchor, line_hint, span or None, suggestion_id, text, now(), feedback_id))
        self._comments_changed()
        return cur.lastrowid

    def reply_comment(self, cid: int, text: str, by: str = "claude"):
        if not self.comment(cid):
            raise KeyError(cid)
        self.x("UPDATE comments SET reply=?, reply_by=?, replied=?, status='answered' WHERE id=?",
               (text, by, now(), cid))
        self._comments_changed()

    def set_comment_status(self, cid: int, status: str):
        assert status in ("open", "answered", "resolved")
        if not self.comment(cid):
            raise KeyError(cid)
        self.x("UPDATE comments SET status=? WHERE id=?", (status, cid))
        self._comments_changed()

    def delete_comment(self, cid: int):
        self.x("DELETE FROM comments WHERE id=?", (cid,))
        self._comments_changed()

    def _comments_changed(self):
        self.bump()
        self.export()
        if self.on_comments_change:
            try:
                self.on_comments_change()
            except Exception:  # noqa: BLE001  (inbox is a convenience, never block a write)
                pass

    # ------------------------------------------------------------------ supervisor feedback
    def feedback(self, chapter_file: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM feedback", ()
        if chapter_file:
            sql, args = sql + " WHERE chapter_file=?", (chapter_file,)
        return [dict(r) for r in self.q(sql + " ORDER BY chapter_file, general DESC, ord, id", args)]

    def feedback_item(self, ref) -> dict | None:
        """By db id (int or digits) or by fid ('<file stem>:<item id>') or bare item id if unique."""
        ref = str(ref)
        if ref.isdigit():
            r = self.q("SELECT * FROM feedback WHERE id=?", (int(ref),))
        else:
            r = self.q("SELECT * FROM feedback WHERE fid=?", (ref,)) or self.q(
                "SELECT * FROM feedback WHERE item_id=?", (ref,))
            if len(r) > 1:
                return None
        return dict(r[0]) if r else None

    def set_feedback_status(self, fid: int, status: str):
        assert status in FEEDBACK_STATUS
        f = self.feedback_item(fid)
        if not f:
            raise KeyError(fid)
        if f["status"] == status:
            return
        hist = json.loads(f["history_json"] or "[]")
        hist.append({"t": now(), "status": [f["status"], status]})
        self.x("UPDATE feedback SET status=?, updated=?, history_json=? WHERE id=?",
               (status, now(), json.dumps(hist), f["id"]))
        self._feedback_changed()

    def set_feedback_response(self, fid: int, text: str):
        f = self.feedback_item(fid)
        if not f:
            raise KeyError(fid)
        if (f["response"] or "") == text:
            return
        self.x("UPDATE feedback SET response=?, updated=? WHERE id=?", (text, now(), f["id"]))
        self._feedback_changed()

    def reanchor_feedback(self, fid: int, anchor: str, line: float | None):
        f = self.feedback_item(fid)
        if not f:
            raise KeyError(fid)
        hist = json.loads(f["history_json"] or "[]")
        hist.append({"t": now(), "anchor_from": f["anchor"], "how": "manual"})
        self.x("UPDATE feedback SET anchor=?, line_hint=?, general=0, history_json=? WHERE id=?",
               (anchor, line, json.dumps(hist), f["id"]))
        self.x("UPDATE comments SET anchor=?, line_hint=? WHERE feedback_id=?", (anchor, line, f["id"]))
        self._feedback_changed()

    def _feedback_changed(self):
        self.bump()
        self.export()
        if self.on_comments_change:     # the inbox shows the feedback status next to linked comments
            try:
                self.on_comments_change()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ sentence notes
    def sentence_notes(self, chapter_file: str) -> list[dict]:
        return [dict(r) for r in self.q("SELECT * FROM sentence_notes WHERE chapter_file=?", (chapter_file,))]

    # ------------------------------------------------------------------ live bookkeeping
    def live_done(self, chapter_file: str, anchor: str) -> bool:
        return bool(self.q("SELECT 1 FROM live_done WHERE chapter_file=? AND anchor=?", (chapter_file, anchor)))

    def mark_live_done(self, chapter_file: str, anchor: str, n: int):
        self.x("INSERT OR REPLACE INTO live_done VALUES (?,?,?,?)", (chapter_file, anchor, now(), n))

    def purge_live(self, chapter_file: str, anchors: list[str]) -> int:
        """Delete untouched live suggestions (status open, no note/comment) on these anchors and their live_done
        marks. Called for anchors that are orphaned in the file as saved on disk. Returns the number deleted."""
        n = 0
        for a in anchors:
            cur = self.x(
                "DELETE FROM suggestions WHERE chapter_file=? AND anchor=? AND source='live' AND status='open' AND "
                "id NOT IN (SELECT suggestion_id FROM notes WHERE suggestion_id IS NOT NULL) AND "
                "id NOT IN (SELECT suggestion_id FROM comments WHERE suggestion_id IS NOT NULL)", (chapter_file, a))
            n += cur.rowcount
            self.x("DELETE FROM live_done WHERE chapter_file=? AND anchor=?", (chapter_file, a))
        return n

    # ------------------------------------------------------------------ export / restore
    def export(self):
        """Write user state (statuses, notes, comments, non-imported suggestions) to user_state.json."""
        if not self._export_enabled:
            return
        with self.lock:
            sugg = [dict(r) for r in self.con.execute(
                "SELECT * FROM suggestions WHERE status<>'open' OR source IN ('manual') OR "
                "id IN (SELECT suggestion_id FROM notes WHERE suggestion_id IS NOT NULL) OR "
                "id IN (SELECT suggestion_id FROM comments WHERE suggestion_id IS NOT NULL) ORDER BY id")]
            notes = [dict(r) for r in self.con.execute("SELECT * FROM notes ORDER BY id")]
            comments = [dict(r) for r in self.con.execute("SELECT * FROM comments ORDER BY id")]
            fb = [dict(r) for r in self.con.execute(
                "SELECT id, fid, chapter_file, anchor, general, status, response, history_json, updated FROM feedback "
                "WHERE status<>'open' OR IFNULL(response,'')<>'' OR history_json LIKE '%anchor_from%' OR "
                "id IN (SELECT feedback_id FROM comments WHERE feedback_id IS NOT NULL) ORDER BY fid")]
        ref = {s["id"]: _sref(s) for s in sugg}
        fref = {f["id"]: f["fid"] for f in fb}
        for n in notes + comments:
            n["suggestion_ref"] = ref.get(n.get("suggestion_id"))
        for c in comments:
            c["feedback_ref"] = fref.get(c.get("feedback_id"))
        state = {
            "format": "citeditor-user-state/1",
            "exported": now(),
            "suggestions": [{**_sref(s), "status": s["status"], "updated": s["updated"],
                             "history_json": s["history_json"],
                             "record": {k: s[k] for k in SUGG_COLS if k != "id"}} for s in sugg],
            "notes": notes,
            "comments": comments,
            "feedback": [{k: f[k] for k in f if k != "id"} for f in fb],
        }
        tmp = self.export_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
        os.replace(tmp, self.export_path)

    def restore(self, path: Path | None = None) -> dict:
        """Apply user_state.json (after the sqlite was deleted). Idempotent."""
        path = Path(path or self.export_path)
        if not path.exists():
            return {"suggestions": 0, "notes": 0, "comments": 0, "feedback": 0}
        st = json.loads(path.read_text())
        n_s = n_n = n_c = n_f = 0
        self._export_enabled = False
        try:
            idmap = {}
            for s in st.get("suggestions", []):
                cur = None
                if s.get("orig_key"):
                    r = self.q("SELECT * FROM suggestions WHERE orig_key=?", (s["orig_key"],))
                    cur = dict(r[0]) if r else None
                if cur is None:
                    cur = self.find_suggestion(s["chapter_file"], s["anchor"], s.get("span"), s["key"])
                if cur is None:
                    rec = dict(s["record"])
                    sid = self.insert_suggestion(rec, export=False)
                else:
                    sid = cur["id"]
                    self.x("UPDATE suggestions SET status=?, updated=?, history_json=?, anchor=? WHERE id=?",
                           (s["status"], s.get("updated"), s.get("history_json") or "[]",
                            s["record"].get("anchor", cur["anchor"]), sid))
                idmap[json.dumps(_sref(s), sort_keys=True)] = sid
                n_s += 1

            def sid_of(ref):
                if not ref:
                    return None
                k = json.dumps(ref, sort_keys=True)
                if k in idmap:
                    return idmap[k]
                s = self.find_suggestion(ref["chapter_file"], ref["anchor"], ref.get("span"), ref["key"])
                return s["id"] if s else None

            for n in st.get("notes", []):
                if self.q("SELECT 1 FROM notes WHERE chapter_file=? AND anchor=? AND text=? AND created=?",
                          (n["chapter_file"], n["anchor"], n["text"], n["created"])):
                    continue
                self.x("INSERT INTO notes (suggestion_id, chapter_file, anchor, text, created, updated) VALUES "
                       "(?,?,?,?,?,?)", (sid_of(n.get("suggestion_ref")), n["chapter_file"], n["anchor"], n["text"],
                                         n["created"], n.get("updated")))
                n_n += 1
            for f in st.get("feedback", []):
                cur = self.q("SELECT id, anchor FROM feedback WHERE fid=?", (f["fid"],))
                if not cur:
                    continue        # item no longer in any feedback file
                moved = "anchor_from" in (f.get("history_json") or "") and f.get("anchor") and not f.get("general")
                self.x("UPDATE feedback SET status=?, response=?, history_json=?, updated=?, anchor=? WHERE id=?",
                       (f.get("status") or "open", f.get("response") or "", f.get("history_json") or "[]",
                        f.get("updated"), f["anchor"] if moved else cur[0]["anchor"], cur[0]["id"]))
                n_f += 1

            def fb_of(ref):
                if not ref:
                    return None
                r = self.q("SELECT id FROM feedback WHERE fid=?", (ref,))
                return r[0]["id"] if r else None

            for c in st.get("comments", []):
                if self.q("SELECT 1 FROM comments WHERE chapter_file=? AND anchor=? AND text=? AND created=?",
                          (c["chapter_file"], c["anchor"], c["text"], c["created"])):
                    continue
                self.x("INSERT INTO comments (id, chapter_file, anchor, line_hint, span, suggestion_id, text, status, "
                       "created, reply, reply_by, replied, feedback_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (c["id"] if not self.comment(c["id"]) else None, c["chapter_file"], c["anchor"],
                        c.get("line_hint"), c.get("span"), sid_of(c.get("suggestion_ref")), c["text"], c["status"],
                        c["created"], c.get("reply"), c.get("reply_by"), c.get("replied"),
                        fb_of(c.get("feedback_ref"))))
                n_c += 1
        finally:
            self._export_enabled = True
        self.bump()
        return {"suggestions": n_s, "notes": n_n, "comments": n_c, "feedback": n_f}


def _sref(s: dict) -> dict:
    return {"chapter_file": s["chapter_file"], "anchor": s["anchor"], "span": s.get("span"), "key": s["key"],
            "source": s["source"], "orig_key": s.get("orig_key")}
