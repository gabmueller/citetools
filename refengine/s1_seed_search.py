"""Stage 1b: memory seeds (verified against OpenAlex) + structured topic searches (OpenAlex, Semantic Scholar)."""
import json
import sys

from rapidfuzz import fuzz

from lib import CFG, DATA, TOPICS, Http, OpenAlex, S2, ascii_name, db, log, norm_title, oa_to_record, s2_to_record, upsert


MEMFILE = next((a.split('=', 1)[1] for a in sys.argv if a.startswith('--memory-file=')), 'seeds_memory.json')


def verify_memory(con, oa, s2):
    entries = json.load(open(CFG.seeds_dir / MEMFILE))["entries"]
    ok, bad = 0, []
    for author, year, title in entries:
        best, best_s = None, 0
        for w in oa.search(title, n=8):
            s = fuzz.ratio(norm_title(w.get("title")), norm_title(title))
            names = " ".join(ascii_name(((a.get("author") or {}).get("display_name") or "")).lower()
                             for a in (w.get("authorships") or []))
            a_ok = ascii_name(author).lower()[:5] in names
            y_ok = w.get("publication_year") and abs(w["publication_year"] - year) <= 1
            if s >= 85 and (a_ok or y_ok) and s > best_s:
                best, best_s = w, s
        if not best:  # fallback: Semantic Scholar title match
            p = s2.match(title)
            if p and fuzz.ratio(norm_title(p.get("title")), norm_title(title)) >= 85 and (
                    not p.get("year") or abs(p["year"] - year) <= 1 or ascii_name(author).lower()[:5] in
                    " ".join(ascii_name(a.get("name", "")).lower() for a in (p.get("authors") or []))):
                upsert(con, s2_to_record(p), origin="memory", tier=0)
                con.commit()
                ok += 1
                continue
        if best:
            r = oa_to_record(best)
            r.pop("referenced_works")
            upsert(con, r, origin="memory", tier=0)
            con.execute("INSERT OR IGNORE INTO origins SELECT id, ? FROM papers WHERE openalex=?", (f"memory:{MEMFILE}", r["openalex"]))
            con.commit()
            ok += 1
        else:
            bad.append(f"{author} {year} {title}")
    con.commit()
    log(f"memory seeds: {ok} verified, {len(bad)} dropped", "seed")
    for b in bad:
        log(f"  memory unverified (dropped): {b}", "seed")


def run_searches(con, oa, s2, http):
    topics = json.load(open(TOPICS))["topics"]
    extra = DATA / "extra_queries.json"  # optional, from own-paper summaries
    if extra.exists():
        topics["own_paper_suggestions"] = {"queries": json.load(open(extra))}
    for tname, t in topics.items():
        for q in t["queries"]:
            if con.execute("SELECT 1 FROM kv WHERE k=?", (f"query_done:{q}",)).fetchone():
                continue
            n = 0
            for filt, k in ((None, 25), ("from_publication_date:2020-01-01", 15)):
                for w in oa.search(q, n=k, filt=filt):
                    r = oa_to_record(w); r.pop("referenced_works")
                    if r["title"]:
                        upsert(con, r, origin=f"search:{tname}", tier=0); n += 1
            for p in (s2.search(q, limit=25) if n == 0 else []):  # S2 only as fallback (slow without key)
                r = s2_to_record(p)
                if r["title"]:
                    upsert(con, r, origin=f"search:{tname}", tier=0); n += 1
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"query_done:{q}",))
            con.commit()
            log(f"search [{tname}] '{q}': {n} hits", "seed")


def main():
    con, http = db(), Http(min_interval=0.12)
    oa, s2 = OpenAlex(http), S2(Http(min_interval=1.1))
    mkey = "memory_done" if MEMFILE == "seeds_memory.json" else f"memory_done:{MEMFILE}"
    if "--no-memory" not in sys.argv and not con.execute("SELECT 1 FROM kv WHERE k=?", (mkey,)).fetchone():
        verify_memory(con, oa, s2)
        con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (mkey,)); con.commit()
    run_searches(con, oa, s2, http)
    log(f"seed search done: {con.execute('SELECT count(*) FROM papers').fetchone()[0]} papers", "seed")


if __name__ == "__main__":
    main()
