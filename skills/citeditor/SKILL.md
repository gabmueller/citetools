---
name: citeditor
description: Answer the user's comments from the citeditor reference editor — questions on sentences, spans or suggested references — using the refengine pool, search and PDFs, and reply via the comments CLI. Use when the user says "answer citeditor comments", "check my comments", "citeditor inbox", or asks about the citeditor tool.
---

# Answering citeditor comments

The user goes through the thesis in a local editor (`<citetools>/citeditor`, start with `./run.sh`) and leaves
comments for Claude on sentences, spans, suggestion cards or supervisor-feedback items. Your job: answer them,
nothing else.

`<citetools>` is the citetools repository (where this skill lives, `skills/citeditor/`). All paths of the thesis and
of the data directories come from the citetools config (`$CITETOOLS_CONFIG` or `<citetools>/citetools.toml`); print
them with `uv run python citetools_config.py --paths` from `<citetools>`. Below, `<citeditor data>`,
`<refengine data>` and `<refengine out>` are those directories.

## Steps

1. From `<citetools>/citeditor`:

       uv run python -m citeditor.comments list --open

   (or read `<citeditor data>/comments_inbox.md`; add `--json` for machine-readable output). Each comment shows
   chapter, current line, the sentence (plain text and raw tex), the span, the suggestion it is about (key, title,
   reasoning, quote) and the user's notes.
2. Research each question with the refengine tools (see the `refengine` skill):
   - pool search: `cd <citetools>/refengine && uv run python search.py "query" -k 12` (add `--reviews` for reviews),
   - PDFs and text: `<refengine data>/pdf/<key>.pdf`, pool metadata in `<refengine data>/refpool.sqlite` (read only),
   - the citation tables `<refengine out>/ch<N>_citations.*` and idea files `<citeditor data>/ideas/chN.json`.
   Read the relevant pages before claiming what a paper says. Quote exactly when you cite text.
3. Reply, one per comment, short and concrete (keys, page numbers, a verbatim quote if useful, a suggested rewording
   if asked):

       uv run python -m citeditor.comments reply <id> "text" --by claude

   The reply appears in the editor within seconds. Do not resolve comments; the user does that.
4. **Supervisor feedback.** A comment created with "Ask Claude" on a feedback item carries a
   "Supervisor feedback <id> from <reviewer>" block: the reviewer's verbatim comment, the marked text, PDF page,
   category, the automatic addressed-guess and the user's response so far (chapter-level items have no sentence).
   Answer what the user asks about that remark (a rewording, missing definitions, references, a reply to the
   reviewer). More context: `uv run python -m citeditor.feedback show <id>`, the crop
   `<citeditor data>/feedback/img/<id>.png`, the annotated PDF named in the item. Do not change the item's status or
   response (`feedback status/respond`) unless the user asks; the user does that in the editor.
5. If a reply proposes a new reference for a sentence, say so in the reply (key, title, why); you may also add it to the
   matching `<citeditor data>/ideas/chN.json` item in the documented format (`citeditor/SPEC.md`), then tell the user
   to press ↻ (re-import).

## Rules

- Never edit the thesis (`paths.thesis` in the config) or run the editor against it to make changes, unless the user
  explicitly asks for that specific change. The user applies citations in the editor.
- Never modify refengine code or data.
- Follow the workspace's own rules (CLAUDE.md), e.g. where to log AI use and which time zone to report in.
