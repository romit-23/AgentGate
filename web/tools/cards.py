"""Render the social card (static/img/og.png) and the video poster (static/img/poster.webp)
in the site's design: the same fonts, colours and PR #7 route as the homepage.

    make web-cards        # uv run --group e2e python -m web.tools.cards

Needs Playwright and the system's Google Chrome (the e2e group). Writes over both files.
Chrome's canvas encodes the WebP, so no image library is needed.
"""

from __future__ import annotations

import base64
import importlib
import tempfile
from pathlib import Path

from web import content

STATIC = Path(__file__).resolve().parents[1] / "static"
FONTS = STATIC / "fonts"

_BASE_CSS = """
@font-face { font-family: "Instrument Sans"; font-weight: 400 700;
  src: url("FONTS/instrument-sans-var-latin.woff2") format("woff2"); }
@font-face { font-family: "JetBrains Mono"; font-weight: 400;
  src: url("FONTS/jetbrains-mono-400-latin.woff2") format("woff2"); }
* { box-sizing: border-box; margin: 0; }
html, body { width: WIDTHpx; height: HEIGHTpx; overflow: hidden; }
body { font-family: "Instrument Sans", sans-serif; -webkit-font-smoothing: antialiased; }
.brand { display: flex; align-items: center; gap: 12px; font-size: 26px; font-weight: 620;
  letter-spacing: -0.02em; }
.brand svg { width: 28px; height: 28px; }
.mono { font-family: "JetBrains Mono", monospace; }
"""


def _css(w: int, h: int, extra: str) -> str:
    base = _BASE_CSS.replace("FONTS", FONTS.as_uri())
    return base.replace("WIDTH", str(w)).replace("HEIGHT", str(h)) + extra


def _shield(ink: str, check: str) -> str:
    return (
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2 4 5v6c0 5 3.4 9.4 8 11 '
        f'4.6-1.6 8-6 8-11V5l-8-3Z" fill="none" stroke="{ink}" stroke-width="1.8" '
        'stroke-linejoin="round"/><path d="m8.5 12 2.4 2.4 4.6-4.8" fill="none" '
        f'stroke="{check}" stroke-width="1.8" stroke-linecap="round" '
        'stroke-linejoin="round"/></svg>'
    )


def _route(ink: str, sub: str, block: str, passed: str, paper: str) -> str:
    """The homepage's route, trimmed to its two outcomes."""
    tsa = content.PR7_ROWS[0]
    return f"""
<svg class="route" viewBox="0 0 1200 484" aria-hidden="true">
  <rect x="876" y="24" width="8" height="420" rx="2" fill="{ink}"/>
  <path d="M40 410 C 200 410 250 330 330 315 C 430 296 520 270 600 255 C 700 236 790 226 868 222"
    fill="none" stroke="{ink}" stroke-width="4" stroke-linecap="round"/>
  <circle cx="40" cy="410" r="10" fill="{paper}" stroke="{ink}" stroke-width="4"/>
  <circle cx="600" cy="255" r="10" fill="{paper}" stroke="{ink}" stroke-width="4"/>
  <text x="790" y="322" text-anchor="end" fill="{sub}"
    font-size="34">Tool selection {tsa.delta_text}</text>
  <circle cx="866" cy="222" r="12" fill="{block}"/>
  <text x="850" y="186" text-anchor="end" fill="{block}" font-size="42"
    font-weight="620">Blocked</text>
  <path d="M560 440 C 700 440 800 330 880 300 C 960 270 1060 150 1150 110"
    fill="none" stroke="{passed}" stroke-width="4" stroke-linecap="round"/>
  <circle cx="560" cy="440" r="10" fill="{paper}" stroke="{passed}" stroke-width="4"/>
  <circle cx="1150" cy="110" r="12" fill="{passed}"/>
  <text x="1170" y="62" text-anchor="end" fill="{passed}" font-size="42"
    font-weight="620">Passed</text>
</svg>"""


def og_html() -> str:
    p = content.PROOF
    css = _css(
        1200,
        630,
        """
body { background: #f6f4ef; color: #17181b; padding: 56px 64px; display: grid;
  grid-template-columns: 1.3fr 1fr; grid-template-rows: auto 1fr auto; column-gap: 24px; }
.brand { grid-column: 1 / -1; }
h1 { grid-column: 1; align-self: center; font-size: 78px; line-height: 0.98; font-weight: 540;
  letter-spacing: -0.035em; }
.route { grid-column: 2; align-self: center; width: 100%; height: auto; }
.facts { grid-column: 1 / -1; display: flex; gap: 40px; padding-top: 22px;
  border-top: 1px solid rgba(23, 24, 27, 0.2); font-size: 23px; color: #4b4d53; }
.facts strong { color: #17181b; font-weight: 600; }
""",
    )
    route = _route("#17181b", "#4b4d53", "#b4321f", "#1c6a43", "#f6f4ef")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{css}</style></head><body>
<div class="brand">{_shield("#17181b", "#1c6a43")}AgentGate</div>
<h1>Stop shipping worse AI agents.</h1>
{route}
<p class="facts"><span><strong>{p["aa_blocked"]} of {p["aa_trials"]}</strong> false alarms</span>
<span><strong>{p["planted_caught"]} of {p["planted_total"]}</strong> broken versions caught</span>
<span><strong>About $2</strong> per check</span></p>
</body></html>"""


def poster_html() -> str:
    css = _css(
        1280,
        720,
        """
body { background: #17181b; color: #f1efe9; padding: 64px 72px; display: grid;
  grid-template-rows: auto 1fr auto; }
h1 { align-self: center; font-size: 88px; line-height: 0.98; font-weight: 540;
  letter-spacing: -0.035em; max-width: 8.5ch; }
.foot { display: flex; justify-content: space-between; align-items: end; gap: 40px;
  font-size: 24px; color: #b4b2ab; }
.route { position: absolute; right: 64px; top: 170px; width: 600px; height: auto; }
""",
    )
    route = _route("#f1efe9", "#b4b2ab", "#f07a65", "#6cc795", "#17181b")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{css}</style></head><body>
<div class="brand">{_shield("#f1efe9", "#6cc795")}AgentGate</div>
<h1>Ship agent changes with proof, not hope.</h1>
{route}
<p class="foot"><span>A real pull request, blocked, then fixed. With voiceover.</span>
<span class="mono">2:09</span></p>
</body></html>"""


_TO_WEBP = """async (png) => {
  const img = new Image();
  img.src = "data:image/png;base64," + png;
  await img.decode();
  const c = document.createElement("canvas");
  c.width = img.width; c.height = img.height;
  c.getContext("2d").drawImage(img, 0, 0);
  return c.toDataURL("image/webp", 0.88).split(",")[1];
}"""


def main() -> None:
    # The e2e group, not a site dependency: loaded at run time so CI type-checks without it.
    sync_playwright = importlib.import_module("playwright.sync_api").sync_playwright

    og, poster = STATIC / "img/og.png", STATIC / "img/poster.webp"
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = pw.chromium.launch(channel="chrome")
        shots: dict[str, bytes] = {}
        jobs = (("og", og_html(), 1200, 630), ("poster", poster_html(), 1280, 720))
        for name, html, w, h in jobs:
            page = browser.new_page(viewport={"width": w, "height": h})
            src = Path(tmp) / f"{name}.html"
            src.write_text(html)
            page.goto(src.as_uri())
            page.evaluate("document.fonts.ready")
            shots[name] = page.screenshot()
            if name == "poster":
                webp = page.evaluate(_TO_WEBP, base64.b64encode(shots[name]).decode())
                shots[name] = base64.b64decode(webp)
            page.close()
        browser.close()
    og.write_bytes(shots["og"])
    poster.write_bytes(shots["poster"])
    print(f"wrote {og} and {poster}")


if __name__ == "__main__":
    main()
