# Shared style + helpers for the benchmark figures. This whole file is copied into
# every generated figure script (figures/<name>.py), so it must stay standalone:
# numpy, pandas and matplotlib only, nothing from the repo.
#
# Style: solid opaque fills -- no hatching, no outlines on filled marks; transparency only where bands
# overlap (IQR / CI bands) -- so the
# figures import cleanly into Illustrator / PowerPoint. Within-bar or within-group categories are
# shades of the group's colour (mixed toward white), never textures.
from pathlib import Path  # noqa: F401  (used by the generated scripts' __main__)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402, F401  (used by the generated scripts' __main__)
from matplotlib.lines import Line2D  # noqa: E402, F401  (used by draw functions)
from matplotlib.patches import Patch  # noqa: E402

CLASSES = ["small", "irregular", "large"]
ORDER = ["Expert", "PyCAT", "CellProfiler", "Squassh"]   # the expert control always leftmost
METHODS = ORDER[1:]
# Black / blue / red / bluish green: every pair stays apart under protan, deutan and tritan simulation
# (Machado 2009, OKLab dE x100 >= 12.5; the closest pair is red vs green under deuteranopia)
COLOR = {"Expert": "#1a1a1a", "PyCAT": "#0057c8", "CellProfiler": "#d7191c", "Squassh": "#00a883"}
TICK = {"Expert": "Expert", "PyCAT": "PyCAT", "CellProfiler": "Cell-\nProfiler", "Squassh": "Squassh"}
# The two references are different tests and are never drawn on one axis: the pair references hold
# fewer, smaller objects (both experts marked it) than the 3-expert majority (>= 2 of 3 marked it), and
# only the pair references can score a human (the third expert) -- every expert helped build the majority.
REF_SETS = [("pairs", "Scored against each expert pair (pixels both experts marked); "
                      "Expert = the third expert, the human baseline"),
            ("all3", "Scored against the 3-expert majority (pixels at least 2 of 3 experts marked); "
                     "methods only, as no expert is independent of this reference"),
            ("gt", "Synthetic images, scored against the known ground truth")]
ROW_LETTER = {"pairs": "A", "all3": "B", "gt": ""}
# x slots per reference: the majority row keeps the expert slot (empty) so a method sits under itself in
# row A; the synthetic figures have no expert at all.
SLOTS = {"pairs": ORDER, "all3": ORDER, "gt": METHODS}
INK, INK2, GRID = "#0b0b0b", "#52514e", "#e4e3df"
HEADLINE_TAU = 0.5

plt.rcParams.update({
    "font.size": 9, "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
    "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "axes.grid.axis": "y", "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.axisbelow": True, "svg.fonttype": "none", "figure.dpi": 100,
})


def save_svg(fig, path):
    """``path`` (.svg) plus a .pdf beside it, both vector with editable text."""
    path = Path(path)
    fig.savefig(path, bbox_inches="tight")
    with plt.rc_context({"pdf.fonttype": 42}):
        fig.savefig(path.with_suffix(".pdf"), bbox_inches="tight")
    plt.close(fig)


def jitter(n, seed):
    return np.random.default_rng(seed).uniform(-0.12, 0.12, n)


def shade(hex_color, f):
    """``hex_color`` mixed toward white by fraction ``f``: an opaque tint (nothing shows through)."""
    rgb = np.array([int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]) / 255
    return tuple(rgb + (1 - rgb) * f)


def dots(ax, x, y, seed, s=8):
    """Per-cell dots: dark with a thin white rim, so they read on the black bars too."""
    ax.scatter(x + jitter(len(y), seed), y, s=s, color=INK, alpha=0.75, zorder=3,
               edgecolors="white", linewidths=0.4)


def panels(n=3, w=3.1, h=3.2):
    fig, axes = plt.subplots(1, n, figsize=(w * n, h), sharey=True)
    return fig, np.atleast_1d(axes)


def ref_sets_in(df):
    """The references this figure's rows cover, in display order: bio (pairs, all3) or synthetic (gt)."""
    have = set(df.ref_set)
    return [(rs, text) for rs, text in REF_SETS if rs in have]


def ref_rows(df, w=3.1, h=2.9, sharey=True):
    """One row of class panels per reference in ``df``: bio = row A (expert pairs) above row B
    (3-expert majority); synthetic = a single row against the known ground truth.

    Returns fig, {ref_set: [ax per class]}. Each row has its own y axis (the references are different
    tests); a who keeps its x slot in both bio rows, so a method sits directly above itself."""
    sets = ref_sets_in(df)
    fig = plt.figure(figsize=(w * len(CLASSES), len(sets) * h + 0.6), layout="constrained")
    subs = np.atleast_1d(fig.subfigures(len(sets), 1, hspace=0.04))
    rows = {}
    for sub, (rs, text) in zip(subs, sets, strict=True):
        axes = sub.subplots(1, len(CLASSES), sharey=sharey)
        letter = f"{ROW_LETTER[rs]}   " if len(sets) > 1 else ""
        sub.suptitle(f"{letter}{text}", x=0.01, ha="left", fontsize=8.5, color=INK)
        rows[rs] = list(np.atleast_1d(axes))
    return fig, rows


def slot_x(who, rs):
    return SLOTS[rs].index(who)


def present(g, rs):
    return [w for w in ORDER if ((g.ref_set == rs) & (g.who == w)).any()]


def slot_axis(ax, whos, rs):
    """One tick per who at its fixed slot; the expert slot stays empty in the methods-only row."""
    ax.set_xticks([slot_x(w, rs) for w in whos])
    ax.set_xticklabels([TICK[w] for w in whos], fontsize=7)
    ax.set_xlim(-0.6, len(SLOTS[rs]) - 0.4)


def swatch_legend(fig, entries, title, y=-0.2):
    """Legend from explicit swatches: (label, facecolor)."""
    handles = [Patch(facecolor=c, edgecolor="none", linewidth=0, label=n) for n, c in entries]
    fig.legend(handles=handles, title=title, frameon=False, fontsize=8, title_fontsize=8,
               loc="lower center", ncol=len(handles), bbox_to_anchor=(0.5, y))


def violins(df, path, col, ylabel, zero=False, ylim=None):
    fig, rows = ref_rows(df)
    for rs, axes in rows.items():
        for ax, cls in zip(axes, CLASSES, strict=True):
            g = df[df["class"] == cls]
            whos = present(g, rs)
            for w in whos:
                x = slot_x(w, rs)
                v = g.loc[(g.who == w) & (g.ref_set == rs), col].dropna().to_numpy()
                if len(v) > 1:
                    p = ax.violinplot([v], positions=[x], widths=0.7, showmedians=True, showextrema=False)
                    p["bodies"][0].set_facecolor(COLOR[w])
                    p["bodies"][0].set_edgecolor("none")
                    p["bodies"][0].set_alpha(1.0)
                    p["cmedians"].set_color("white" if w == "Expert" else INK)   # visible on black
                ax.annotate(f"{len(v)}", (x, 0), xycoords=("data", "axes fraction"), xytext=(0, 2),
                            textcoords="offset points", ha="center", va="bottom", fontsize=6, color=INK2)
            if zero:
                ax.axhline(0, color=INK, linewidth=1.0, zorder=1)
            if ylim:
                ax.set_ylim(*ylim)
            slot_axis(ax, whos, rs)
            ax.set_title(f"{cls} condensates", color=INK, fontsize=9)
        axes[0].set_ylabel(ylabel, fontsize=8)
    fig.text(0.01, 0.0, "numbers at the bottom: matched pairs", fontsize=7, color=INK2, va="top")
    save_svg(fig, path)


def bin_label(lo, hi):
    lo, hi = float(lo), float(hi)
    return f"<{hi:g}" if lo == -np.inf else f"≥{lo:g}" if hi == np.inf else f"{lo:g}–{hi:g}"
