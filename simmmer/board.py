"""Print master for the reusable A3 board (one per language).

The board is laminated. Each morning the shift-setter moves the marker to today's level and
writes the hours with a dry-wipe pen. Level is shown by colour AND shape (circle, triangle,
square), so it reads without colour vision and without reading. Open the HTML in a browser
and print to PDF at A3 landscape; the browser shapes Indic scripts correctly.
"""
from __future__ import annotations

from html import escape
from pathlib import Path

from .plan import load_messages

SHAPES = {
    "normal": '<svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="44" fill="#2e7d32"/></svg>',
    "caution": '<svg viewBox="0 0 100 100"><polygon points="50,6 96,92 4,92" fill="#f9a825"/>'
               '<text x="50" y="80" font-size="52" text-anchor="middle" font-weight="700">!</text></svg>',
    "high": '<svg viewBox="0 0 100 100"><rect x="6" y="6" width="88" height="88" rx="6" fill="#c62828"/>'
            '<text x="50" y="72" font-size="60" text-anchor="middle" fill="#fff" font-weight="700">!!</text></svg>',
}


def board_html(lang: str) -> str:
    b = load_messages(lang)["board"]
    e = lambda k: escape(b[k])
    panels = "".join(
        f'<div class="panel"><div class="shape">{SHAPES[k]}</div><div class="label">{e(k)}</div>'
        f'<div class="marker">◯</div></div>' for k in ("normal", "caution", "high"))
    return f"""<!DOCTYPE html>
<html lang="{escape(lang)}"><head><meta charset="utf-8"><title>{e('title')}</title>
<style>
  @page {{ size: A3 landscape; margin: 12mm; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; font-family: "Noto Sans", "Nirmala UI", "Noto Sans Devanagari", "Noto Sans Gujarati", system-ui, sans-serif; color:#111; }}
  .sheet {{ width: 396mm; height: 273mm; padding: 10mm; display:flex; flex-direction:column; gap:8mm; }}
  h1 {{ font-size: 30mm; margin: 0; line-height: 1; }}
  .levels {{ display:flex; gap: 8mm; flex: 1.2; }}
  .panel {{ flex:1; border: 1.2mm solid #111; border-radius: 6mm; display:flex; flex-direction:column; align-items:center; justify-content:space-between; padding: 6mm; }}
  .shape svg {{ width: 70mm; height: 70mm; }}
  .label {{ font-size: 15mm; font-weight: 700; text-align:center; }}
  .marker {{ font-size: 14mm; color:#888; }}
  .rows {{ display:grid; grid-template-columns: 1fr 1fr; gap: 6mm; flex: 1; }}
  .row {{ border: 0.8mm solid #111; border-radius: 4mm; padding: 5mm; font-size: 11mm; display:flex; align-items:center; gap: 5mm; }}
  .write {{ flex:1; border-bottom: 0.8mm dashed #555; height: 12mm; }}
</style></head>
<body><div class="sheet">
  <h1>{e('title')}</h1>
  <div class="levels">{panels}</div>
  <div class="rows">
    <div class="row">⏱ {e('hours')}: <span class="write"></span> – <span class="write"></span></div>
    <div class="row">🏋 {e('heavy_before')}: <span class="write"></span></div>
    <div class="row">⏸ {e('rest_high')}</div>
    <div class="row">💧 {e('water')}</div>
  </div>
</div></body></html>"""


def write_board(lang: str, out_dir: str | Path) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"board_{lang}.html"
    path.write_text(board_html(lang), encoding="utf-8")
    return path
