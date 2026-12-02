"""Driver: run one time-boxed chunk of the pipeline and print a JSON status line (last line of output).

  python drive.py status
  python drive.py pool    [--minutes 9]   # seed search -> S2/OpenAlex expansion -> score -> select (resumable)
  python drive.py process [--minutes 9]   # download (parallel) + text + claims + index, by relevance
  python drive.py index-all [--minutes 9] # embed every citation-free sentence (round 2)
  python drive.py match   [--minutes 9]   # s7_match (JevK5 results cached -> resumable)

Every stage is idempotent; a chunk killed by the time box loses at most the uncommitted last item.
"""
import argparse
import json
import subprocess
import sys
import time

from lib import DATA, db, log, tdb

PY = [sys.executable]
(DATA / "logs").mkdir(parents=True, exist_ok=True)


def run(cmd, minutes):
    """Run a stage with a time box. Returns exit code (124 = time box hit)."""
    t0 = time.time()
    p = subprocess.Popen(PY + cmd, stdout=open(DATA / "logs" / "drive_stages.out", "a"), stderr=subprocess.STDOUT)
    try:
        return p.wait(timeout=max(minutes * 60, 5))
    except subprocess.TimeoutExpired:
        p.terminate()
        try:
            p.wait(30)
        except subprocess.TimeoutExpired:
            p.kill()
        return 124
    finally:
        log(f"drive: {' '.join(cmd)} took {time.time() - t0:.0f}s", "drive")


def status():
    con, t = db(), tdb()
    q = lambda c, s: c.execute(s).fetchone()[0]
    st = {"papers": q(con, "SELECT count(*) FROM papers"),
          "selected": q(con, "SELECT count(*) FROM papers WHERE selected=1"),
          "kv_pool_done": bool(con.execute("SELECT 1 FROM kv WHERE k='pool_done'").fetchone()),
          "topup_done": bool(con.execute("SELECT 1 FROM kv WHERE k='topup_done'").fetchone()),
          "pdf_ok": q(con, "SELECT count(*) FROM papers WHERE selected=1 AND pdf_status='ok'"),
          "pdf_manual": q(con, "SELECT count(*) FROM papers WHERE selected=1 AND pdf_status='manual'"),
          "pdf_pending": q(con, "SELECT count(*) FROM papers WHERE selected=1 AND pdf_status IS NULL")}
    try:
        st["text_done"] = q(t, "SELECT count(*) FROM text_done")
        st["claims_done"] = q(t, "SELECT count(*) FROM claims_done")
        st["claims"] = q(t, "SELECT count(*) FROM claims")
        st["units"] = q(t, "SELECT count(*) FROM units")
        st["units_unembedded"] = q(t, "SELECT count(*) FROM units u LEFT JOIN vec v ON v.unit_id=u.id WHERE v.unit_id IS NULL")
    except Exception:  # noqa: BLE001 - tables not created yet
        pass
    ok = st["pdf_ok"]
    st["pending_text"] = max(ok - st.get("text_done", 0), 0)
    st["pending_claims"] = max(st.get("text_done", 0) - st.get("claims_done", 0), 0)
    st["process_done"] = (st["kv_pool_done"] and st["pdf_pending"] == 0 and st["pending_text"] == 0
                          and st["pending_claims"] == 0 and st.get("units_unembedded", 1) == 0)
    return st


def pool(minutes):
    con = db()
    deadline = time.time() + minutes * 60
    left = lambda: (deadline - time.time()) / 60
    steps = [("search", ["s1_seed_search.py"]), ("fetch", ["s2_expand.py", "fetch_oc"]),
             ("score", ["s2_expand.py", "score"]), ("select", ["s2_expand.py", "select", "--target", "2000"])]
    for name, cmd in steps:
        if con.execute("SELECT 1 FROM kv WHERE k=?", (f"pool:{name}",)).fetchone():
            continue
        if left() < 0.5:
            return
        rc = run(cmd, left())
        if rc != 0:
            log(f"drive pool: step {name} exit {rc} (rerun to continue)", "drive")
            return
        con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"pool:{name}",)); con.commit()
    con.execute("INSERT OR IGNORE INTO kv VALUES ('pool_done', '1')"); con.commit()


def process(minutes):
    deadline = time.time() + minutes * 60
    left = lambda: (deadline - time.time()) / 60
    dl = subprocess.Popen(PY + ["s3_download.py", "--max-minutes", f"{minutes - 0.5:.1f}", "--workers", "8"],
                          stdout=open(DATA / "logs" / "drive_stages.out", "a"), stderr=subprocess.STDOUT)
    while left() > 2:
        run(["s4_text.py"], min(3, left() - 1))
        run(["s5_claims.py", "--max-minutes", f"{min(6, left() - 1.5):.1f}"], left() - 1)
        run(["s6_index.py", "--max-minutes", f"{min(3, max(left() - 0.5, 0.2)):.1f}"], max(left(), 0.3))
        st = status()
        log(f"drive process: {json.dumps(st)}", "drive")
        if st["pending_claims"] == 0 and st["pending_text"] == 0 and dl.poll() is not None:
            break
    try:
        dl.wait(timeout=max(left(), 1) * 60)
    except subprocess.TimeoutExpired:
        dl.terminate()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "pool", "topup", "process", "index-all", "match"])
    ap.add_argument("--minutes", type=float, default=9)
    a = ap.parse_args()
    if a.cmd == "pool":
        pool(a.minutes)
    elif a.cmd == "topup":  # rerun searches + expansion for new seeds, add papers up to 2300 (never removes)
        con = db()
        if not con.execute("SELECT 1 FROM kv WHERE k='topup_started'").fetchone():
            con.execute("DELETE FROM kv WHERE k IN ('pool:fetch','pool:score','pool:select','pool_done')")
            con.execute("INSERT INTO kv VALUES ('topup_started','1')"); con.commit()
        deadline = time.time() + a.minutes * 60
        if not con.execute("SELECT 1 FROM kv WHERE k='pool:search'").fetchone():
            rc = run(["s1_seed_search.py"], a.minutes - 0.5)
            if rc == 0:
                con.execute("INSERT OR IGNORE INTO kv VALUES ('pool:search','1')"); con.commit()
        rest = (deadline - time.time()) / 60
        if rest > 1 and con.execute("SELECT 1 FROM kv WHERE k='pool:search'").fetchone():
            steps_target = "2300"
            for name, cmd in [("fetch", ["s2_expand.py", "fetch_oc"]), ("score", ["s2_expand.py", "score"]),
                              ("select", ["s2_expand.py", "select", "--target", steps_target])]:
                if con.execute("SELECT 1 FROM kv WHERE k=?", (f"pool:{name}",)).fetchone():
                    continue
                rest = (deadline - time.time()) / 60
                if rest < 0.5 or run(cmd, rest) != 0:
                    break
                con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"pool:{name}",)); con.commit()
            else:
                con.execute("INSERT OR IGNORE INTO kv VALUES ('pool_done','1')")
                con.execute("INSERT OR IGNORE INTO kv VALUES ('topup_done','1')"); con.commit()
    elif a.cmd == "process":
        process(a.minutes)
    elif a.cmd == "index-all":
        run(["s6_index.py", "--all", "--max-minutes", f"{a.minutes - 0.3:.1f}"], a.minutes)
    elif a.cmd == "match":
        rc = run(["s7_match.py"], a.minutes)
        print(json.dumps({"match_exit": rc}))
    print(json.dumps(status()))


if __name__ == "__main__":
    main()
