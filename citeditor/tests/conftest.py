"""Shared fixtures. Everything runs on a synthetic thesis (fixtures/thesis) and synthetic refengine data built by
synth.py into a temp dir; a temporary citetools config points both at it (CITETOOLS_CONFIG, set before any citeditor
module is imported, because the modules read the config at import time)."""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent          # citeditor/
sys.path.insert(0, str(ROOT))
FIXTURES = Path(__file__).resolve().parent / "fixtures"
THESIS = FIXTURES / "thesis"                           # pristine synthetic thesis (tests only read it)

# ---------------------------------------------------------------- synthetic environment (before citeditor imports)
for _v in ("CITETOOLS_CONFIG", "CITEDITOR_THESIS", "CITEDITOR_DATA", "REFENGINE_DATA", "REFENGINE_OUT", "THESIS_DIR"):
    os.environ.pop(_v, None)
os.environ["CITEDITOR_BIB_OFFLINE"] = "1"              # never ask doi.org from the tests
_TMP = Path(tempfile.mkdtemp(prefix="citeditor-tests-"))
atexit.register(shutil.rmtree, _TMP, True)

import synth  # noqa: E402  (imports only citeditor.segment, which does not read the config)

REF_DATA, REF_OUT = synth.build(_TMP, THESIS)
CONFIG = _TMP / "citetools.toml"
CONFIG.write_text(f"""
[paths]
thesis = "{THESIS.as_posix()}"
refengine_data = "{REF_DATA.as_posix()}"
refengine_out = "{REF_OUT.as_posix()}"
citeditor_data = "{(_TMP / 'citeditor_data').as_posix()}"
env_files = []

[thesis]
field = "physics"

[chapters]
1 = {{ file = "01_introduction.tex", title = "Introduction" }}
2 = {{ file = "02.tex", title = "Measurement Methods" }}
3 = {{ file = "03.tex", title = "Layered Crystal Preparation" }}
5 = {{ file = "05_conclusion.tex", title = "Conclusion and Outlook" }}

[citeditor]
engine_chapters = [1, 2, 3]
""")
os.environ["CITETOOLS_CONFIG"] = str(CONFIG)
FEEDBACK_DATA = FIXTURES / "feedback"


def feedback_copy(dst: Path) -> Path:
    """dst/ with the synthetic reviewer files (+ img/ and the annotated PDF)."""
    shutil.copytree(FEEDBACK_DATA, dst)
    return dst


@pytest.fixture
def thesis_copy(tmp_path) -> Path:
    """tmp/thesis/{chapters/*.tex, main.tex, *.bib} copied from the synthetic thesis."""
    dst = tmp_path / "thesis"
    shutil.copytree(THESIS / "chapters", dst / "chapters")
    for f in [THESIS / "main.tex", *THESIS.glob("*.bib")]:
        shutil.copy2(f, dst / f.name)
    return dst


@pytest.fixture
def store(tmp_path):
    from citeditor.store import Store
    s = Store(tmp_path / "db" / "citeditor.sqlite")
    yield s
    s.con.close()


@pytest.fixture(scope="session")
def imported_db(tmp_path_factory):
    """A db imported once (synthetic refengine outputs + fixture ideas + feedback) on a pristine chapter copy."""
    from citeditor.importer import Importer
    from citeditor.store import Store
    base = tmp_path_factory.mktemp("imported")
    tex = base / "thesis"
    shutil.copytree(THESIS / "chapters", tex / "chapters")
    st = Store(base / "db" / "citeditor.sqlite")
    Importer(st, tex / "chapters", FIXTURES / "ideas_full", log=lambda *a: None,
             feedback_dir=feedback_copy(base / "feedback")).run()
    st.con.close()
    return base / "db" / "citeditor.sqlite"


@pytest.fixture
def app_client(tmp_path, thesis_copy, imported_db):
    from fastapi.testclient import TestClient

    from citeditor.server import create_app
    db = tmp_path / "appdb" / "citeditor.sqlite"
    db.parent.mkdir()
    shutil.copy2(imported_db, db)
    app = create_app(thesis_copy / "chapters", thesis_copy / "references.bib", db, live=False)
    with TestClient(app) as c:
        c.A = app.state.A
        c.thesis = thesis_copy
        yield c
    app.state.A.store.con.close()
