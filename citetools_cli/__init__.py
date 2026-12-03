"""citetools command line: one command from a LaTeX document and a folder of PDFs to a literature pool, citation
suggestions per sentence and the editor (`uv run citetools start <folder>`). See docs/QUICKSTART-CLI.md."""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REFENGINE = REPO / "refengine"
CITEDITOR = REPO / "citeditor"
