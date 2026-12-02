#!/bin/sh
# Start citeditor on http://127.0.0.1:8765 (port: citeditor.port in the config; imports suggestions first; idempotent).
# Paths come from the citetools config (CITETOOLS_CONFIG or ../citetools.toml).
# Extra arguments are passed on, e.g. ./run.sh --no-live   or   ./run.sh --tex-root /tmp/copy/chapters --bib /tmp/copy/references.bib
cd "$(dirname "$0")" || exit 1
exec uv run python -m citeditor --import --open "$@"
