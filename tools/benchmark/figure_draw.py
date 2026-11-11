# ruff: noqa: F405  (figure_style names arrive via the star import, as in the generated scripts)
"""One draw function per figure: draw_<id>(df, path) -> path.svg, from that
figure's tidy source table ONLY. figures.py copies figure_style.py plus one of
these functions into a standalone script per figure, so a function here may use
figure_style names and nothing else.

Source-table columns every grouped figure relies on:
  who      Expert | PyCAT | CellProfiler | Squassh   (Expert = the third expert,
           scored against the consensus of the other two)
  ref_set  pairs (both experts of one pair marked it) | all3 (>= 2 of 3 experts marked it)
           -- different tests: never on one axis (row A / row B, see figure_style.ref_rows)
"""
from figure_style import *  # noqa: F403  (inlined into each generated script)


def draw_f1(df, path):
    # segment identity is the shade of the group's colour: full at the bottom, lighter going up
    parts = [("n_missed", "missed", 0.0), ("n_spurious", "spurious", 0.38),
             ("n_split_member", "split fragment", 0.62), ("n_merge_member", "merged away", 0.82)]
    fig, rows = ref_rows(df)
    for rs, axes in rows.items():
        for ax, cls in zip(axes, CLASSES, strict=True):
            g = df[df["class"] == cls]
            whos = present(g, rs)
            for w in whos:
                x = slot_x(w, rs)
                gw = g[(g.who == w) & (g.ref_set == rs)]
                n_gt = gw.n_gt.sum()
                tops = np.cumsum([gw[col].sum() / n_gt if n_gt else np.nan for col, _, _ in parts])
                # each segment is a bar from 0 to its top, tallest/lightest first: segments overlap
                # rather than abut, so no hairline seams appear between them in any renderer
                for top, (_, _, f) in reversed(list(zip(tops, parts, strict=True))):
                    ax.bar(x, top, 0.62, color=shade(COLOR[w], f), edgecolor="none", linewidth=0)
                per = gw.groupby(["cell_id", "reference"]).apply(
                    lambda t: (t.n_missed + t.n_spurious + t.n_split_member + t.n_merge_member).sum()
                    / t.n_gt.sum() if t.n_gt.sum() else np.nan, include_groups=False)
                dots(ax, x, per, x)
            slot_axis(ax, whos, rs)
            ax.set_title(f"{cls} condensates", color=INK, fontsize=9)
        axes[0].set_ylabel(f"errors per GT object\n(IoU ≥ {HEADLINE_TAU})", fontsize=8)
    swatch_legend(fig, [(n, shade(COLOR["Expert"], f)) for _, n, f in parts],
                  "bar segments, bottom to top (dots = per cell, per reference)",
                  y=-0.07 if len(rows) > 1 else -0.14)
    save_svg(fig, path)


def draw_f2(df, path):
    violins(df, path, "iou", f"IoU of matched pairs (IoU ≥ {HEADLINE_TAU})", ylim=(0.45, 1.0))


def draw_f3(df, path):
    pooled = df[df.cell_id.astype(str) == "pooled"]
    cells = df[df.cell_id.astype(str) != "pooled"]
    fig, rows = ref_rows(df)
    for rs, axes in rows.items():
        for ax, cls in zip(axes, CLASSES, strict=True):
            for w in ORDER:
                p = pooled[(pooled["class"] == cls) & (pooled.who == w) & (pooled.ref_set == rs)]
                if p.empty:
                    continue
                agg = p.groupby("tau")[["n_gt", "n_pred", "tp"]].sum()
                f1 = 2 * agg.tp / (agg.n_gt + agg.n_pred)
                c = cells[(cells["class"] == cls) & (cells.who == w) & (cells.ref_set == rs)].groupby("tau").f1
                if len(c):   # overlapping bands need transparency to stay readable
                    ax.fill_between(c.quantile(0.25).index, c.quantile(0.25), c.quantile(0.75),
                                    color=COLOR[w], alpha=0.13, linewidth=0)
                ax.plot(f1.index, f1.values, color=COLOR[w], linewidth=1.8, marker="o", markersize=3.5)
            ax.set_title(f"{cls} condensates", color=INK, fontsize=9)
            ax.set_xlabel("IoU threshold τ", fontsize=8)
            ax.set_ylim(0, 1)
            ax.grid(axis="x", color=GRID, linewidth=0.6)
        axes[0].set_ylabel("F1 (pooled over cells)", fontsize=8)
    handles = [Line2D([], [], color=COLOR[w], linewidth=2, label=w) for w in ORDER if w in set(df.who)]
    fig.legend(handles=handles, frameon=False, fontsize=8, loc="lower center", ncol=len(handles),
               bbox_to_anchor=(0.5, -0.07 if len(rows) > 1 else -0.14), title="band = per-cell IQR",
               title_fontsize=7)
    save_svg(fig, path)


def draw_f4(df, path):
    violins(df, path, "log2_area_ratio", "log₂(area pred / area GT), matched pairs\n(IoU ≥ 0.5 bounds this to ±1)",
            zero=True, ylim=(-1.25, 1.25))


def draw_f5(df, path):
    markers = {"small": "o", "irregular": "^", "large": "s"}
    short = {"pairs": "A  vs expert pairs", "all3": "B  vs 3-expert majority", "gt": "vs known ground truth"}
    sets = ref_sets_in(df)
    ncol = max(len(present(df, rs)) for rs, _ in sets)
    fig, axes = plt.subplots(len(sets), ncol, figsize=(max(3 * ncol, 4.5), 3.1 * len(sets)), sharey="row", sharex=True,
                             squeeze=False)
    for row, (rs, _) in zip(axes, sets, strict=True):
        rs_text = short[rs]
        whos = [w for w in ORDER if ((df.ref_set == rs) & (df.who == w)).any()]
        for ax in row[len(whos):]:
            ax.set_visible(False)
        for ax, w in zip(row, whos, strict=False):
            g = df[(df.who == w) & (df.ref_set == rs)]
            for cls in CLASSES:
                gc = g[g["class"] == cls]
                ax.scatter(gc["mean"], gc["diff"], s=16, marker=markers[cls], color=COLOR[w], alpha=0.8,
                           edgecolor="white", linewidth=0.5)
            bias, sd = g["diff"].mean(), g["diff"].std(ddof=1)
            for y, ls in ((bias, "-"), (bias + 1.96 * sd, "--"), (bias - 1.96 * sd, "--")):
                ax.axhline(y, color=INK2, linestyle=ls, linewidth=1)
            ax.axhline(0, color=GRID, linewidth=1, zorder=0)
            ax.set_title(f"{rs_text}: {w}", color=INK, fontsize=9)
            ax.text(0.98, 0.02, f"bias {bias:+.1f}\n±1.96 SD {1.96 * sd:.1f}", transform=ax.transAxes,
                    ha="right", va="bottom", fontsize=7, color=INK2)
            ax.grid(axis="x", color=GRID, linewidth=0.6)
            ax.tick_params(labelbottom=True)
        row[0].set_ylabel("count difference (pred − GT)")
    for ax in axes[-1]:
        ax.set_xlabel("mean count (pred, GT)")
    handles = [Line2D([], [], marker=markers[c], linestyle="", color=INK2, label=c) for c in CLASSES]
    fig.tight_layout()
    # below the axes in absolute terms (~0.4 in), however many rows / columns the figure has
    fig.legend(handles=handles, frameon=False, fontsize=8, ncol=3, title="marker = class",
               title_fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.4 / fig.get_figheight()))
    save_svg(fig, path)


def draw_f6(df, path):
    unit = "um2" if df.area_gt_um2.notna().any() else "px"
    qs = np.linspace(0.02, 0.98, 49)
    fig, axes = plt.subplots(1, 3, figsize=(9.3, 3.2), sharex=True, sharey=True)
    for ax, cls in zip(axes, CLASSES, strict=True):
        g = df[df["class"] == cls]
        lo, hi = np.inf, 0
        for w in METHODS:
            gw = g[g.who == w]
            gt, pr = gw[f"area_gt_{unit}"].dropna(), gw[f"area_pred_{unit}"].dropna()
            if len(gt) < 2 or len(pr) < 2:
                continue
            x, y = np.quantile(gt, qs), np.quantile(pr, qs)
            ks = gw.ks_stat.dropna()
            lab = f"{w}  (KS {ks.iloc[0]:.2f})" if len(ks) else w
            ax.plot(x, y, color=COLOR[w], linewidth=2, marker="o", markersize=3, label=lab)
            lo, hi = min(lo, x.min(), y.min()), max(hi, x.max(), y.max())
        if hi > 0:
            ax.plot([lo, hi], [lo, hi], color=INK2, linewidth=1, linestyle="--")
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.xaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
        ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
        ax.set_title(f"{cls} condensates", color=INK)
        ref = "true object" if (df.reference.astype(str) == "synthetic_gt").all() else "3-expert majority object"
        ax.set_xlabel(f"{ref} area quantile ({'µm²' if unit == 'um2' else 'px'})")
        ax.legend(frameon=False, fontsize=7, loc="upper left")
        ax.grid(axis="x", color=GRID, linewidth=0.6)
        ax.tick_params(labelleft=True)
    axes[0].set_ylabel("predicted object area quantile")
    save_svg(fig, path)


def draw_f7(df, path):
    specs = [("cnr", "object CNR (bin)"), ("size", "object area, µm² (bin)")]
    fig, axes = plt.subplots(2, 3, figsize=(10, 6.4), sharey=True)
    for row, (panel, xlabel) in zip(axes, specs, strict=True):
        d = df[(df.panel == panel) & (df.n_gt > 0)]
        bins = d[["bin_lo", "bin_hi"]].drop_duplicates().astype(float).sort_values("bin_lo")
        pos = {b: i for i, b in enumerate(map(tuple, bins.values))}
        for ax, cls in zip(row, CLASSES, strict=True):
            g = d[d["class"] == cls]
            for m in [w for w in METHODS if w in set(g.source)]:
                gm = g[g.source == m].sort_values("bin_lo")
                x = [pos[(float(a), float(b))] for a, b in zip(gm.bin_lo, gm.bin_hi, strict=True)]
                ax.fill_between(x, gm.ci95_lo, gm.ci95_hi, color=COLOR[m], alpha=0.18, linewidth=0)
                ax.plot(x, gm.detection_prob, "-o", color=COLOR[m], ms=3.5, lw=1.4, label=m)
                for xi, n in zip(x, gm.n_gt, strict=True):
                    ax.annotate(f"{int(n)}", (xi, 0.02), ha="center", fontsize=6, color=INK2)
            ax.set_xticks(range(len(pos)))
            ax.set_xticklabels([bin_label(a, b) for a, b in pos], rotation=45, ha="right", fontsize=7)
            ax.set_ylim(0, 1.02)
            ax.set_xlabel(xlabel)
            if panel == "cnr":
                ax.set_title(f"{cls} condensates", color=INK)
        row[0].set_ylabel(f"detection probability\n(IoU ≥ {HEADLINE_TAU}; band = Wilson 95% CI)")
    h, lab = axes[0, 0].get_legend_handles_labels()
    fig.legend(h, lab, frameon=False, fontsize=8, loc="lower center", ncol=max(len(h), 1),
               bbox_to_anchor=(0.5, -0.04))
    fig.text(0.01, -0.04, "numbers above the axis: GT objects per bin", fontsize=7, color=INK2)
    fig.tight_layout()
    save_svg(fig, path)


def draw_f8(df, path):
    fig, axes = panels()
    for ax, cls in zip(axes, CLASSES, strict=True):
        g = df[df["class"] == cls]
        present = [w for w in METHODS if w in set(g.source)]
        for i, w in enumerate(present):
            v = g[g.source == w].detections_per_condensate_free_cell.astype(float)
            ax.bar(i, v.mean(), 0.6, color=COLOR[w])
            dots(ax, i, v, i)
            ax.annotate(f"n={len(v)} cells", (i, 0), xycoords=("data", "axes fraction"), xytext=(0, -34),
                        textcoords="offset points", ha="center", fontsize=6, color=INK2)
        ax.set_xticks(range(len(present)))
        ax.set_xticklabels([TICK[w] for w in present], fontsize=8)
        ax.set_title(f"{cls} condensates", color=INK)
    axes[0].set_ylabel("detections per condensate-free cell\n(bar = mean; dots = cells)")
    save_svg(fig, path)


def draw_f9(df, path):
    rules = ["majority", "union", "staple"]
    shades = {"majority": 0.0, "union": 0.42, "staple": 0.72}   # rule identity = shade of the method colour
    fig, axes = panels()
    for ax, cls in zip(axes, CLASSES, strict=True):
        g = df[df["class"] == cls]
        present = [w for w in METHODS if w in set(g.who)]
        for i, w in enumerate(present):
            for j, r in enumerate(rules):
                gr = g[(g.who == w) & (g.consensus_rule == r)]
                f1 = 2 * gr.tp.sum() / (gr.n_gt.sum() + gr.n_pred.sum()) if len(gr) else np.nan
                x = i + (j - 1) * 0.26
                ax.bar(x, f1, 0.24, color=shade(COLOR[w], shades[r]), edgecolor="none", linewidth=0)
                ax.scatter(x + jitter(len(gr), j) * 0.4, gr.f1, s=6, color=INK, alpha=0.75, zorder=3,
                           edgecolors="white", linewidths=0.3)
        ax.set_xticks(range(len(present)))
        ax.set_xticklabels([TICK[w] for w in present], fontsize=8)
        ax.set_title(f"{cls} condensates", color=INK)
        ax.set_ylim(0, 1)
    axes[0].set_ylabel(f"F1 vs 3-expert consensus (IoU ≥ {HEADLINE_TAU})")
    swatch_legend(fig, [(r, shade(COLOR["Expert"], shades[r])) for r in rules], "consensus rule (dots = per cell)", y=-0.14)
    save_svg(fig, path)
