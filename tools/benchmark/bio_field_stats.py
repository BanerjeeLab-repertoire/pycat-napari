"""Measure the real in-cell fields (27, raw 512 grid) so a synthetic set can be generated to match them."""
import json, os, sys
from pathlib import Path
import numpy as np, pandas as pd, tifffile
from scipy import ndimage as ndi
from skimage.measure import regionprops, label

BIO = Path(r"C:\Users\gmwadsworth\Box\[0] PyCAT manuscript\[3] Experimental data\New benchmarking (24th Oct 2026)\Biological data")
CLS = {"small": "Small condensates", "irregular": "Irregular condensates", "large": "Large condensates"}
OUT = Path(__file__).resolve().parent / "bio_measurements"
OUT.mkdir(exist_ok=True)


def mad(v):
    v = np.asarray(v, float)
    return 1.4826 * float(np.median(np.abs(v - np.median(v)))) if v.size else np.nan


obj_rows, cell_rows, noise_rows, edge_rows, field_rows = [], [], [], [], []
for cls, folder in CLS.items():
    for n in range(1, 10):
        gfp = tifffile.imread(BIO / folder / "Raw images" / f"In Cell {n}-GFP.tif").astype(float)
        dapi = tifffile.imread(BIO / folder / "Raw images" / f"In Cell {n}-DAPI.tif").astype(float)
        cons = tifffile.imread(BIO / folder / "Concensus masks" / f"Puncta Mask {n}_consensus_labeled.tif").astype(np.int64)
        cells = tifffile.imread(BIO / folder / "Analysis" / "pycat" / "Cell mask" / f"In Cell {n}-DAPI_labeled_cells.tiff")[::2, ::2].astype(np.int64)
        inside = cells > 0
        objd = ndi.binary_dilation(cons > 0, iterations=3)
        outside = ~ndi.binary_dilation(inside, iterations=5)
        field_rows.append(dict(cls=cls, field=n, n_cells=int(cells.max() and len(np.unique(cells)) - 1),
                               bg_gfp_median=np.median(gfp[outside]), bg_gfp_mean=gfp[outside].mean(),
                               bg_gfp_sd=gfp[outside].std(), bg_gfp_zero_frac=(gfp[outside] == 0).mean(),
                               bg_dapi_median=np.median(dapi[outside]), bg_dapi_mean=dapi[outside].mean(),
                               gfp_max=gfp.max(), dapi_max=dapi.max()))
        # noise vs local mean (photon-like?) : high-pass residual variance in local-mean bins, nucleoplasm only
        lm = ndi.uniform_filter(gfp, 5)
        hp = gfp - lm
        for msk, where in ((inside & ~objd, "nucleoplasm"), (outside, "outside")):
            m = lm[msk]; h = hp[msk]
            if m.size < 100:
                continue
            for lo, hi in np.quantile(m, [[0, .2], [.2, .4], [.4, .6], [.6, .8], [.8, 1]]):
                s = (m >= lo) & (m <= hi)
                noise_rows.append(dict(cls=cls, field=n, where=where, mean=float(m[s].mean()),
                                       var=float(h[s].var() * 25 / 24)))
        annotated = set(np.unique(cells[cons > 0])) - {0}
        for c in np.unique(cells)[1:]:
            cm = cells == c
            nuc = gfp[cm & ~objd]
            sm8 = ndi.gaussian_filter(np.where(cm, gfp, np.median(nuc)), 8)[cm & ~objd]
            dm = dapi[cm]
            cell_rows.append(dict(cls=cls, field=n, cell=int(c), area_px=int(cm.sum()), annotated=c in annotated,
                                  n_obj=int((np.unique(cons[cm]) > 0).sum()),
                                  obj_area_frac=float((cons[cm] > 0).mean()),
                                  nuc_median=float(np.median(nuc)), nuc_mean=float(nuc.mean()),
                                  texture_sd8=float(np.std(sm8)), pixel_noise=mad(hp[cm & ~objd]),
                                  dapi_median=float(np.median(dm)), dapi_texture_sd8=float(np.std(ndi.gaussian_filter(dapi, 8)[cm])),
                                  dapi_noise=mad((dapi - ndi.uniform_filter(dapi, 5))[cm])))
        for p in regionprops(cons, intensity_image=gfp):
            sl = tuple(slice(max(s.start - 8, 0), s.stop + 8) for s in p.slice)
            m = cons[sl] == p.label
            ring = ndi.binary_dilation(m, iterations=6) & ~ndi.binary_dilation(m, iterations=2) & (cons[sl] == 0)
            if ring.sum() < 5:
                continue
            g = gfp[sl]
            bgv = float(np.median(g[ring]))
            c = int(np.bincount(cells[sl][m]).argmax()) if (cells[sl][m] > 0).any() else 0
            obj_rows.append(dict(cls=cls, field=n, label=p.label, cell=c, area_px=p.area,
                                 eq_radius=p.equivalent_diameter_area / 2, major=p.axis_major_length,
                                 minor=p.axis_minor_length, solidity=p.solidity, eccentricity=p.eccentricity,
                                 local_bg=bgv, mean_above_bg=float(g[m].mean() - bgv),
                                 peak_above_bg=float(np.percentile(g[m], 95) - bgv),
                                 ring_noise=mad(g[ring] - ndi.uniform_filter(g, 3)[ring])))
            # edge width of large-ish objects: 10-90% rise along radial profile (distance from boundary)
            if p.area >= 150 and p.solidity > 0.85:
                d_in = ndi.distance_transform_edt(m)
                d_out = ndi.distance_transform_edt(~m)
                dist = np.where(m, d_in, -d_out)
                prof = [(k, float(np.median(g[(dist > k - 0.5) & (dist <= k + 0.5)]))) for k in range(-6, 7)
                        if ((dist > k - 0.5) & (dist <= k + 0.5)).sum() > 5]
                edge_rows.append(dict(cls=cls, field=n, label=p.label, profile=json.dumps(prof)))
O = pd.DataFrame(obj_rows); C = pd.DataFrame(cell_rows); N = pd.DataFrame(noise_rows); F = pd.DataFrame(field_rows)
E = pd.DataFrame(edge_rows)
for name, d in (("objects", O), ("cells", C), ("noise", N), ("fields", F), ("edges", E)):
    d.to_csv(OUT / f"bio_{name}.csv", index=False)
pd.set_option("display.width", 250)
print("FIELDS\n", F.groupby("cls")[["n_cells", "bg_gfp_mean", "bg_gfp_sd", "bg_gfp_zero_frac", "bg_dapi_mean", "gfp_max", "dapi_max"]].median().round(2).to_string())
print("\nCELLS (annotated / all)\n", C.groupby(["cls", "annotated"])[["area_px", "n_obj", "obj_area_frac", "nuc_median", "texture_sd8", "pixel_noise", "dapi_median", "dapi_texture_sd8", "dapi_noise"]].median().round(2).to_string())
print(C.groupby("cls").annotated.agg(["mean", "size"]).round(2).to_string())
print("\nOBJECTS\n", O.groupby("cls")[["area_px", "eq_radius", "major", "minor", "solidity", "eccentricity", "mean_above_bg", "peak_above_bg", "local_bg", "ring_noise"]].describe(percentiles=[.1, .5, .9]).T.round(2).to_string())
nb = N[N["where"] == "nucleoplasm"]
for cls in CLS:
    d = nb[nb.cls == cls]
    g, off = np.polyfit(d["mean"], d["var"], 1)
    print(f"noise {cls}: var = {g:.3f} * mean + {off:.2f}  (corr {np.corrcoef(d['mean'], d['var'])[0,1]:.2f}, mean range {d['mean'].min():.0f}-{d['mean'].max():.0f})")
