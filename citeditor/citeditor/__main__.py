"""Start the citeditor server.

  uv run python -m citeditor [--tex-root DIR] [--bib FILE] [--db FILE] [--port 8765] [--no-live] [--no-judge] [--import]
"""
from __future__ import annotations

import argparse
import threading
import webbrowser
from pathlib import Path

from .store import BIB_FILE, CFG, CHAPTERS_DIR, DATA


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tex-root", default=str(CHAPTERS_DIR))
    ap.add_argument("--bib", default=str(BIB_FILE))
    ap.add_argument("--db", default=str(DATA / "citeditor.sqlite"))
    ap.add_argument("--port", type=int, default=int(CFG.get("citeditor.port")))
    ap.add_argument("--no-live", action="store_true", help="no background retrieval (no index, no ollama)")
    ap.add_argument("--no-judge", action="store_true", help="live retrieval without the JevK5 judge")
    ap.add_argument("--import", dest="do_import", action="store_true", help="run the (idempotent) importer first")
    ap.add_argument("--open", action="store_true", help="open the browser")
    a = ap.parse_args(argv)
    if a.do_import:
        from .importer import Importer
        from .store import Store
        st = Store(a.db)
        c = Importer(st, Path(a.tex_root)).run()
        print(f"import: {sum(v for k, v in c.items() if 'inserted' in k)} new suggestions")
        st.con.close()
    import uvicorn

    from .server import create_app
    app = create_app(Path(a.tex_root), Path(a.bib), Path(a.db), live=not a.no_live, judge=not a.no_judge)
    url = f"http://127.0.0.1:{a.port}"
    print(f"citeditor: {url}  (tex root {a.tex_root})")
    if a.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
