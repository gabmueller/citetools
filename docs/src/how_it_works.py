"""Generates docs/src/how-it-works-{light,dark}.svg (the README's 4-step picture).
Render to PNG with any headless browser at 2x, e.g. Playwright (see docs/src/README.md)."""
from pathlib import Path

LABELS = ["Drop", "Embed", "Retrieve", "Cite"]
SUBS = ["your text + PDFs", "passages → vectors", "search per sentence", "quotes checked"]
TILES = [("#38bdf8", "#2563eb"), ("#818cf8", "#4f46e5"), ("#c084fc", "#7c3aed"), ("#fbbf24", "#ea580c")]
W, H = 1000, 250
XS = [125, 375, 625, 875]
FONT = "Inter,'Segoe UI',system-ui,-apple-system,Helvetica,Arial,sans-serif"


def icon(i: int, x: int) -> str:
    s = f'<g transform="translate({x} 80)" fill="none" stroke="#ffffff" stroke-width="4" stroke-linecap="round" stroke-linejoin="round">'
    if i == 0:      # document + PDF
        s += ('<path d="M-17-24h20l12 12v32h-32z"/><path d="M3-24v12h12"/><path d="M-9-2h16M-9 8h16"/>'
              '<path d="M15-4h4v28h-24v-6" opacity=".75"/>')
    elif i == 1:    # passages -> vectors
        s += '<path d="M-24-14h18M-24 0h14M-24 14h18"/><path d="M-2 0h6M1-4l4 4-4 4" opacity=".8"/>'
        for yy in (-14, 0, 14):
            for xx in (14, 24):
                s += f'<circle cx="{xx}" cy="{yy}" r="3.6" fill="#ffffff" stroke="none"/>'
    elif i == 2:    # retrieve
        s += ('<circle cx="-4" cy="-4" r="15"/><path d="M7 7l14 14"/>'
              '<path d="M-11-6h14M-11 1h10" stroke-width="3.2" opacity=".85"/>')
    else:           # cite: closing quote
        s += ('<g fill="#ffffff" stroke="none"><circle cx="-11" cy="-8" r="8"/><circle cx="11" cy="-8" r="8"/></g>'
              '<g stroke-width="5.5"><path d="M-3-8c0 11-4 18-13 22"/><path d="M19-8c0 11-4 18-13 22"/></g>')
    return s + "</g>"


def svg(theme: str) -> str:
    fg = "#0f172a" if theme == "light" else "#f1f5f9"
    sub = "#64748b" if theme == "light" else "#94a3b8"
    line = "#cbd5e1" if theme == "light" else "#334155"
    shadow = ".18" if theme == "light" else ".5"
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">', "<defs>"]
    for i, (a, b) in enumerate(TILES):
        out.append(f'<linearGradient id="t{i}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{a}"/>'
                   f'<stop offset="1" stop-color="{b}"/></linearGradient>')
    out.append('<filter id="s" x="-30%" y="-30%" width="160%" height="170%"><feDropShadow dx="0" dy="8" '
               f'stdDeviation="9" flood-color="#1e293b" flood-opacity="{shadow}"/></filter></defs>')
    for a, b in zip(XS, XS[1:]):
        x1, x2 = a + 62, b - 62
        out.append(f'<path d="M{x1} 80H{x2 - 6}" stroke="{line}" stroke-width="3" stroke-linecap="round" stroke-dasharray="2 9"/>')
        out.append(f'<path d="M{x2 - 12} 72l9 8-9 8" fill="none" stroke="{line}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>')
    for i, x in enumerate(XS):
        out.append(f'<g filter="url(#s)"><rect x="{x - 44}" y="36" width="88" height="88" rx="24" fill="url(#t{i})"/></g>')
        out.append(icon(i, x))
        out.append(f'<text x="{x}" y="180" text-anchor="middle" fill="{fg}" font-family="{FONT}" font-size="34" '
                   f'font-weight="750" letter-spacing="-.5">{LABELS[i]}</text>')
        out.append(f'<text x="{x}" y="214" text-anchor="middle" fill="{sub}" font-family="{FONT}" font-size="21" '
                   f'font-weight="500">{SUBS[i]}</text>')
    out.append("</svg>")
    return "\n".join(out)


if __name__ == "__main__":
    here = Path(__file__).parent
    for theme in ("light", "dark"):
        (here / f"how-it-works-{theme}.svg").write_text(svg(theme))
        print(here / f"how-it-works-{theme}.svg")
