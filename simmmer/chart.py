"""Forecast bar chart for the evening message (PNG).

The image carries numbers, colours and hatching only, no words: matplotlib cannot shape
Devanagari or Gujarati script, and the message text already carries the language.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

COLOURS = {"normal": "#2e7d32", "caution": "#f9a825", "high": "#c62828"}
HATCH = {"normal": "", "caution": "//", "high": "xx"}   # readable without colour vision


def plan_chart(hourly: list[tuple[pd.Timestamp, str, float]], th: dict, out_path: str | Path,
               hottest_ts: pd.Timestamp | None = None) -> Path:
    """hourly: [(local hour start, level, WBGT P80)] for the shift hours."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(6.4, 3.6), dpi=150)
    if hourly:
        xs = list(range(len(hourly)))
        vals = [v for _, _, v in hourly]
        for x, (ts, lvl, v) in zip(xs, hourly):
            ax.bar(x, v, width=0.8, color=COLOURS[lvl], hatch=HATCH[lvl], edgecolor="white",
                   linewidth=0.6)
            ax.text(x, v + 0.2, f"{v:.0f}", ha="center", va="bottom", fontsize=8)
            if hottest_ts is not None and ts == hottest_ts:
                ax.text(x, v + 1.3, "▼", ha="center", va="bottom", fontsize=11, color="#111")
        ax.set_xticks(xs, [f"{ts.hour}:{ts.minute:02d}" if ts.minute else f"{ts.hour}"
                           for ts, _, _ in hourly], fontsize=8)
        lo = min(min(vals) - 4, th["caution"] - 6)
        ax.set_ylim(lo, max(max(vals) + 3, th["high"] + 2))
    for key, style in (("caution", ":"), ("high", "--")):
        ax.axhline(th[key], color=COLOURS[key], linestyle=style, linewidth=1.2)
        ax.text(1.0, th[key], f" {th[key]:.0f}", transform=ax.get_yaxis_transform(),
                va="center", fontsize=8, color=COLOURS[key])
    ax.set_ylabel("WBGT °C")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)
    return out_path
