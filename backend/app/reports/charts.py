"""Charts for exported reports (Matplotlib, offline), in the app's palette.

The same numbers as on screen; every chart is drawn from the block's computed
rows. Long rankings show the top items in the chart (the table carries more),
and pies group the tail into "Others" computed from the rows.
"""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

NAVY = "#264488"
NAVY_LIGHT = "#8ea3cf"
INK = "#111827"
MUTED = "#4b5563"
GRID = "#e5e7eb"
SERIES = ["#264488", "#3a7bd5", "#1baf7a", "#eda100", "#e34948", "#6b7280", "#8e6cc9"]
CHART_ROWS = 12

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": GRID,
                     "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED})


def _axis_fmt(unit: str):
    def f(v, _pos):
        a = abs(v)
        if unit == "percent":
            return f"{v:.0f}%"
        pre = "₹" if unit == "rupees" else ""
        if a >= 1e7:
            return f"{pre}{v / 1e7:.1f}Cr".replace(".0Cr", "Cr")
        if a >= 1e5:
            return f"{pre}{v / 1e5:.1f}L".replace(".0L", "L")
        if a >= 1e4:
            return f"{pre}{v / 1e3:.0f}k"
        if a >= 1e3:
            return f"{pre}{v / 1e3:.1f}k".replace(".0k", "k")
        return f"{pre}{v:.0f}"
    return FuncFormatter(f)


def _series(block: dict) -> tuple[list[str], list[float]]:
    cols = block.get("columns") or []
    rows = block.get("rows") or []
    lab = cols[0] if cols else "label"
    return [str(r.get(lab)) for r in rows], [float(r.get("value") or 0) for r in rows]


def _wrap(s: str, n: int = 28) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def render(block: dict, chart: str) -> bytes | None:
    """PNG bytes for the block's chart, or None (tiles and tables have no image)."""
    if chart in ("tile", "table") or block.get("metric", {}).get("shape") in ("value", "list"):
        return None
    labels, values = _series(block)
    if not labels:
        return None
    unit = block["metric"]["unit"]
    fig, ax = plt.subplots(figsize=(6.6, 3.2), dpi=200)
    ax.spines[["top", "right"]].set_visible(False)
    if chart == "pie":
        pairs = list(zip(labels, values))
        top = pairs[:5]
        rest = sum(v for _, v in pairs[5:])
        if rest > 0:
            top.append(("Others", rest))
        ax.pie([v for _, v in top], labels=[_wrap(l_, 22) for l_, _ in top], colors=SERIES[: len(top)],
               autopct=lambda p: f"{p:.1f}%" if p >= 3 else "", startangle=90, counterclock=False,
               wedgeprops={"linewidth": 1.5, "edgecolor": "white"}, textprops={"fontsize": 8, "color": INK})
        ax.axis("equal")
    elif chart in ("line", "area"):
        ax.plot(labels, values, color=NAVY, linewidth=2, marker="o", markersize=3)
        if chart == "area":
            ax.fill_between(range(len(values)), values, color=NAVY, alpha=0.12)
        ax.yaxis.set_major_formatter(_axis_fmt(unit))
        ax.grid(axis="y", color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        step = max(1, len(labels) // 8)
        ax.set_xticks(range(0, len(labels), step))
        ax.set_xticklabels([labels[i].replace("Week of ", "") for i in range(0, len(labels), step)],
                           rotation=30, ha="right", fontsize=7.5)
    else:  # bar: horizontal for rankings/mixes, vertical for trends
        if block["metric"]["shape"] == "trend":
            ax.bar(range(len(values)), values, color=NAVY, width=0.65)
            step = max(1, len(labels) // 8)
            ax.set_xticks(range(0, len(labels), step))
            ax.set_xticklabels([labels[i].replace("Week of ", "") for i in range(0, len(labels), step)],
                               rotation=30, ha="right", fontsize=7.5)
            ax.yaxis.set_major_formatter(_axis_fmt(unit))
            ax.grid(axis="y", color=GRID, linewidth=0.8)
        else:
            lbl, val = labels[:CHART_ROWS][::-1], values[:CHART_ROWS][::-1]
            ax.barh([_wrap(x) for x in lbl], val, color=NAVY, height=0.62)
            ax.xaxis.set_major_formatter(_axis_fmt(unit))
            ax.grid(axis="x", color=GRID, linewidth=0.8)
            ax.tick_params(axis="y", labelsize=8)
            fig.set_size_inches(6.6, max(2.4, 0.26 * len(lbl) + 0.8))
        ax.set_axisbelow(True)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white")
    plt.close(fig)
    return buf.getvalue()
