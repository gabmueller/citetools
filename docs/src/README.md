# Image sources

- `banner.svg` → `../images/banner.png`
- `how_it_works.py` writes `how-it-works-{light,dark}.svg` → `../images/how-it-works-{light,dark}.png`

Render an SVG to PNG at 2x with Playwright, e.g.:

```sh
uv run --no-project --with playwright python -c "
from playwright.sync_api import sync_playwright; import sys
src, dst, w, h = 'docs/src/how-it-works-light.svg', 'docs/images/how-it-works-light.png', 1000, 250
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={'width': w, 'height': h}, device_scale_factor=2)
    pg.set_content('<body style=margin:0>' + open(src).read()); pg.screenshot(path=dst, omit_background=True); b.close()"
```
