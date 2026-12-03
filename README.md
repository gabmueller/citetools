<p align="center">
  <img src="docs/images/banner.png" alt="citetools — find, check and insert citations in a LaTeX thesis" width="100%">
</p>

<p align="center"><b>Drop in your document and a few papers.<br>Get the right references for every sentence.</b></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.png">
    <img src="docs/images/how-it-works-light.png" alt="Drop → Embed → Retrieve → Cite" width="100%">
  </picture>
</p>

1. **Drop** your LaTeX document and a few PDFs of papers you like into a folder.
2. **Embed** — citetools finds related work, reads the papers and turns their passages into vectors (a local
   search index).
3. **Retrieve** — for each of your sentences it searches that index (RAG) and a small local model rates the best
   passages.
4. **Cite** — pick suggestions while you write, in the browser or in VS Code. Every quote is checked against the PDF.

## Get started

You need [uv](https://docs.astral.sh/uv/). Then:

```sh
git clone https://github.com/gabmueller/citetools.git
cd citetools
uv run citetools start ~/my-thesis
```

`~/my-thesis` is any folder like this (your document can also be `chapters/*.tex`):

```
my-thesis/
├── main.tex   your text
└── papers/    a few PDFs
```

That's it: the editor opens with suggestions for your sentences. Add `--quick` for a fast first round. For better
suggestions install [ollama](https://ollama.com); citetools tells you which models to pull.

## See it

<p align="center"><img src="docs/images/vscode-overview.png" alt="VS Code: chapter, cited paper opened at the quote, suggestions on the right" width="100%"></p>
<p align="center"><em>In VS Code — the paper opens at the quoted passage, suggestions sit next to your text.</em></p>

<p align="center"><img src="docs/images/browser-selection.png" alt="Browser editor: live suggestions for selected words" width="100%"></p>
<p align="center"><em>In the browser — select any words and get papers for exactly that.</em></p>

<p align="center"><em>Screenshots show the made-up test thesis from the tests.</em></p>

## What you get

- **Suggestions for every sentence**, with the passage and the page it comes from
- **Quotes you can trust** — each one is checked against the PDF text
- **A complete bibliography** — missing BibTeX entries are added when you save
- **Local by default** — small models on your machine; an optional Claude review as a second opinion

## Learn more

- [Guide](docs/GUIDE.md) — what happens in each step, models, config, tests
- [Command line](docs/QUICKSTART-CLI.md) — all options of `citetools start`
- [VS Code extension](vscode/README.md) · [Browser editor](citeditor/README.md) · [Pipeline](refengine/README.md)

<p align="center">MIT licensed · <a href="LICENSE">LICENSE</a></p>
