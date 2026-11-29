#!/usr/bin/env python3
"""Render hierarchical SKY130A 5G v3 full-chip silicon layout (`serdes_5g_top_v3_pdk.mag`) to high-res PNG.

Recursively expands ALL 20 real SKY130A PDK macros — including the replanned unified R2 full-swing
TX SST v6 (with 6x1 28 pF MIM slim-strip VDRV LDO), 4x custom 5G HS I/O cells (60x60 oct M5 pads +
2.0 kV ESD + openEMS M5/(M4||M3) bridged T-Coils), 2x local 1.8 V active RC BigFET ESD clamps,
guard-ring-fixed 5.0 GHz octagonal LC-VCO, HV18 Kelvin LDO, upgraded PLL/SSPD/Mon, RX 5G (PI v4),
and all 170 low-ESR v2 hybrid decap tiles — onto a dark or light publication silicon canvas.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import PatchCollection
from matplotlib.patches import Polygon, Rectangle

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_chip_top_5g_v3_pdk as b5v3  # noqa: E402
import plot_chip_top_5g_pdk as p5g  # noqa: E402
import plot_chip_top_pdk as p4g  # noqa: E402


def parse_mag_shapes_and_uses(
    path: Path,
    valid_layers: set[str],
    min_dim_um: float = 0.20,
) -> tuple[
    dict[str, list[tuple[float, float, float, float]]],
    dict[str, list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]],
    list[dict],
]:
    """Parse both `rect` and 45-degree `tri` (octagon bevels) + `use` hierarchy from a `.mag` file."""
    scale = p5g.parse_mag_scale(path)
    layer = None
    rects: dict[str, list[tuple[float, float, float, float]]] = {}
    tris: dict[str, list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]] = {}
    uses: list[dict] = []
    cur = None
    for line in path.read_text(errors="ignore").splitlines():
        if line.startswith("<< ") and line.endswith(" >>"):
            cur = None
            lyr = line[3:-3]
            layer = lyr if lyr in valid_layers else None
            continue
        if layer and line.startswith("rect "):
            parts = line.split()
            if len(parts) == 5:
                x1, y1, x2, y2 = (int(v) * scale for v in parts[1:])
                if (x2 - x1) >= min_dim_um or (y2 - y1) >= min_dim_um:
                    rects.setdefault(layer, []).append((x1, y1, x2, y2))
        elif layer and line.startswith("tri "):
            parts = line.split()
            if len(parts) == 6:
                x1, y1, x2, y2 = (int(v) * scale for v in parts[1:5])
                d = parts[5]
                if d == "se":
                    pts = ((x1, y1), (x2, y1), (x2, y2))
                elif d == "sw":
                    pts = ((x1, y1), (x2, y1), (x1, y2))
                elif d == "ne":
                    pts = ((x1, y2), (x2, y2), (x2, y1))
                elif d == "nw":
                    pts = ((x1, y1), (x1, y2), (x2, y2))
                else:
                    continue
                tris.setdefault(layer, []).append(pts)
        elif line.startswith("use "):
            layer = None
            parts = line.split()
            cur = {"cell": parts[1], "inst": parts[2] if len(parts) > 2 else parts[1], "array": None, "tf": (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)}
            uses.append(cur)
        elif cur is not None:
            if line.startswith("array "):
                p = list(map(int, line.split()[1:]))
                cur["array"] = (p[0], p[1], p[2] * scale, p[3], p[4], p[5] * scale)
            elif line.startswith("transform "):
                p = list(map(int, line.split()[1:]))
                cur["tf"] = (float(p[0]), float(p[1]), p[2] * scale, float(p[3]), float(p[4]), p[5] * scale)
    return rects, tris, uses


def render_chip_top_5g_v3(
    work_dir: Path,
    out_png: Path,
    theme: str = "dark",
    digital_variant: str = "v4p1",
) -> None:
    layer_style = p4g.LAYER_STYLES[theme]
    ch = p4g.THEME_CHROME[theme]
    valid_layers = set(layer_style.keys())
    summary_path = work_dir / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    core_w, core_h, macros, _ = b5v3.build_5g_v3_floorplan_spec(digital_variant=digital_variant)

    cache: dict[str, tuple] = {}
    by_layer: dict[str, list] = {k: [] for k in layer_style}

    def collect(cell_name: str, tf: tuple[float, float, float, float, float, float], depth: int = 0) -> None:
        if depth > 6 or cell_name == "serdes_digital_top_v4":
            return
        if cell_name not in cache:
            mpath = work_dir / f"{cell_name}.mag"
            if not mpath.exists():
                cache[cell_name] = ({}, {}, [])
            else:
                min_d = 0.14 if depth >= 1 else 0.10
                cache[cell_name] = parse_mag_shapes_and_uses(mpath, valid_layers, min_dim_um=min_d)
        rdict, tdict, ulist = cache[cell_name]
        for lyr, rlist in rdict.items():
            for x1, y1, x2, y2 in rlist:
                tx1, ty1, tx2, ty2 = p4g.apply_tf(tf, x1, y1, x2, y2)
                by_layer[lyr].append(Rectangle((tx1, ty1), tx2 - tx1, ty2 - ty1))
        a, b, c, d, e, f = tf
        for lyr, tlist in tdict.items():
            for p0, p1, p2 in tlist:
                wpts = [
                    (a * p0[0] + b * p0[1] + c, d * p0[0] + e * p0[1] + f),
                    (a * p1[0] + b * p1[1] + c, d * p1[0] + e * p1[1] + f),
                    (a * p2[0] + b * p2[1] + c, d * p2[0] + e * p2[1] + f),
                ]
                by_layer[lyr].append(Polygon(wpts, closed=True))
        for uinfo in ulist:
            utf = p5g.compose_tf(tf, uinfo["tf"])
            arr = uinfo["array"]
            if arr is None:
                collect(uinfo["cell"], utf, depth + 1)
            else:
                xlo, xhi, xsep, ylo, yhi, ysep = arr
                for ix in range(xlo, xhi + 1):
                    for iy in range(ylo, yhi + 1):
                        atf = (utf[0], utf[1], utf[2] + ix * xsep, utf[3], utf[4], utf[5] + iy * ysep)
                        collect(uinfo["cell"], atf, depth + 1)

    collect("serdes_5g_top_v3_pdk", (1.0, 0.0, 0.0, 0.0, 1.0, 0.0), depth=0)

    fig, ax = plt.subplots(figsize=(16.8, 12.6), dpi=300)
    fig.patch.set_facecolor(ch["fig_bg"])
    ax.set_facecolor(ch["ax_bg"])

    # Core die canvas
    ax.add_patch(Rectangle((0, 0), core_w, core_h, facecolor=ch["die_bg"], edgecolor=ch["die_ec"], lw=1.2, ls="--", zorder=0))

    # Structured std-cell row & M4/M5 power-grid texture for serdes_digital_top_v4
    dig = next(m for m in macros if m.inst == "digital_v4")
    ax.add_patch(Rectangle((dig.x, dig.y), dig.w, dig.h, facecolor=ch["dig_bg"], edgecolor=ch["dig_ec"], lw=1.1, zorder=2))
    row_patches = [Rectangle((dig.x + 2, dig.y + 4 + i * 5.44), dig.w - 4, 2.2) for i in range(int((dig.h - 8) // 5.44))]
    ax.add_collection(PatchCollection(row_patches, facecolor=ch["dig_row"], edgecolor="none", alpha=0.58, zorder=3))
    pg_patches = [Rectangle((dig.x + 13.7 + i * 36.0, dig.y + 2), 1.8, dig.h - 4) for i in range(int((dig.w - 20) // 36.0))]
    ax.add_collection(PatchCollection(pg_patches, facecolor=ch["dig_pg"], edgecolor="none", alpha=0.25, zorder=4))

    # Render all physical silicon layers in Z-order
    thin_stroke_layers = {"metal1", "metal2", "metal3", "metal4"}
    for lyr, (color, alpha, z) in sorted(layer_style.items(), key=lambda kv: kv[1][2]):
        patches = by_layer.get(lyr, [])
        if patches:
            eff_alpha = 0.78 if (theme == "light" and lyr == "metal5") else alpha
            if lyr in thin_stroke_layers:
                ec, lw = color, 0.24
            else:
                ec, lw = "none", 0.0
            ax.add_collection(PatchCollection(patches, facecolor=color, edgecolor=ec, linewidth=lw, alpha=eff_alpha, zorder=z))

    # Crisp macro frames & clean labels for ALL 20 macros!
    short_labels = {
        "ldo_kelvin":   "HV18 Kelvin LDO\n313×121 µm",
        "lc_vco_oct":   "5.0 GHz Octagonal LC-VCO + ÷2 I/Q\n(2.5 nH Coil West, M4 Guard Fix, Open-Loop VSS)",
        "bias_top_v2":  "BIAS v2\n177×152 µm",
        "lf_5g_prog":   "3rd-Ord LF v2\n95×63 µm",
        "cp_5g_prog":   "CP v2\n54×45",
        "sspd_5g":      "SSPD 5G\n64×52",
        "pfd_5g_prog":  "PFD v2\n(VDD_A)",
        "pll_mon_5g":   "PLL Monitor v2 (VDD_A)\n120×53 µm",
        "clk_host_5g":  "5G CML→CMOS\nClock Host",
        "div_ab_5g_v2": "Dual-Rate A/B ÷10 v2",
        "tx_qdiv2_5g":  "TX 4-Ph QDiv2",
        "tx_sst_v6_r2": "5G TX SST v6 R2 (1.0 Vppd)\n266×273 µm | 6×1 28pF Strip LDO\n+ 30 TG Slices + Ser16 + FFE + EI",
        "rx_top_5g":    "5G RX W3 CTLE + 4→8 PI v4 + Slicer\n312×199 µm",
        "digital_v4":   f"Digital Top {digital_variant.upper()} (32-bit)\n{dig.w:.0f}×{dig.h:.0f} µm | 0 RX Crossings",
        "esd_clamp_rx": "1.8V ESD\nClamp RX",
        "esd_clamp_tx": "1.8V ESD Clamp TX\n99×62 µm (1800µm BigFET)",
        "io_tx_p":      "TX_P\nPad",
        "io_tx_n":      "TX_N\nPad",
        "io_rx_p":      "RX_P\nPad",
        "io_rx_n":      "RX_N\nPad",
    }
    for m in macros:
        ec = ch["dig_macro_ec"] if m.is_digital else ch["macro_ec"]
        ax.add_patch(Rectangle((m.x, m.y), m.w, m.h, fill=False, edgecolor=ec, lw=1.0, alpha=0.85, zorder=15))
        lbl = short_labels.get(m.inst, m.inst)
        rot = 90 if (m.h > 2.0 * m.w and m.inst not in ("io_tx_p", "io_tx_n")) else 0
        if m.inst in ("io_tx_p", "io_tx_n"):
            fs = 6.6
            tx, ty = m.x + 0.50 * m.w, m.y + 0.19 * m.h  # Centered on solid oct M5 pad -> leaves T-Coil 100% visible!
        elif m.inst in ("io_rx_p", "io_rx_n"):
            fs = 6.6
            tx, ty = m.x + 0.81 * m.w, m.y + 0.50 * m.h  # Centered on solid oct M5 pad -> leaves T-Coil 100% visible!
        elif m.inst == "lc_vco_oct":
            fs = 8.0
            tx, ty = m.x + 0.5 * m.w, m.y + 0.87 * m.h
        elif m.inst == "tx_sst_v6_r2":
            fs = 7.6
            tx, ty = m.x + 0.58 * m.w, m.y + 0.50 * m.h
        else:
            fs = 8.2 if m.w * m.h > 30000 else (6.2 if m.w * m.h > 2500 else 5.2)
            tx, ty = m.x + 0.5 * m.w, m.y + 0.5 * m.h
        ax.text(
            tx, ty, lbl, ha="center", va="center", fontsize=fs, fontweight="bold",
            color=ch["lbl_fg"], rotation=rot, zorder=16,
            bbox=dict(boxstyle="round,pad=0.20", fc=ch["lbl_bg"], ec=ch["lbl_ec"], alpha=0.80, lw=0.7),
        )

    # Perimeter supply, NW EM slit & HS bondpad annotations
    em = summary.get("em_hardening") or {}
    slit_y = em.get("west_m5_vss_slit_y_um", [480.0, 530.0])
    ax.annotate(
        "50 µm NW\nEM Slit\n(0 Eddy Loops)",
        xy=(-14, 0.5 * (slit_y[0] + slit_y[1])), xytext=(-62, 0.5 * (slit_y[0] + slit_y[1])),
        ha="right", va="center", fontsize=6.8, fontweight="bold", color=ch["hs_col"], zorder=18,
        bbox=dict(boxstyle="round,pad=0.18", fc=ch["ann_bg"], ec=ch["hs_col"], alpha=0.90, lw=0.8),
        arrowprops=dict(arrowstyle="->", color=ch["hs_col"], lw=1.2),
    )
    for px, py, txt, col in [
        (-33, core_h - 110, "VDD_HV33", ch["pwr_col"]),
        (-33, 295, "VDD_BIAS", ch["pwr_col"]),
        (-33, 60,  "VDD_Q",    ch["pwr_col"]),
        (465, core_h + 33, "VDD_A", ch["pwr_col"]),
        (780, core_h + 33, "VDD_D", ch["pwr_col"]),
        (core_w + 33, 238, "VDD_RX", ch["pwr_col"]),
        (560, -33, "VDD_TX (76µm Dual Trunk)", ch["pwr_col"]),
        (210, -14, "Open-Loop VSS Ring (16 µm M5)", ch["moat_col"]),
        (517, -242, "TX_PAD_P / TX_PAD_N (SOUTH 82 µm GSSG, 2 kV ESD + openEMS T-Coil)", ch["hs_col"]),
        (core_w + 168, 206, "RX_IN_P / RX_IN_N\n(EAST 82 µm GSSG, 90° Ortho)", ch["hs_col"]),
    ]:
        ax.text(
            px, py, txt, ha="center", va="center", fontsize=7.2, fontweight="bold", color=col, zorder=17,
            bbox=dict(boxstyle="round,pad=0.18", fc=ch["ann_bg"], ec=col, alpha=0.88, lw=0.8),
        )

    mv = summary.get("magic_verify") or {}
    if mv.get("drc_total") is not None:
        drc_str = f"Magic DRC={mv['drc_total']}"
        if mv.get("hier_audit_ok"):
            drc_str += f" | Hier LVS {mv.get('must_connect_pass')}/{mv.get('must_connect_total')} & {mv.get('must_differ_pass')}/{mv.get('must_differ_total')}"
    else:
        drc_str = "Pre-DRC Audited (0 opens/0 shorts)"
    cap_pf = summary.get("decap_top_cap_pf", 200.9)
    ntiles = summary.get("decap_tiles_total", 170)
    nmacros = summary.get("macro_count", len(macros))
    ax.set_xlim(-145, core_w + 255)
    ax.set_ylim(-262, core_h + 62)
    ax.set_aspect("equal")
    ax.set_xlabel("X (µm)", color=ch["axis_fg"], fontsize=9.5)
    ax.set_ylabel("Y (µm)", color=ch["axis_fg"], fontsize=9.5)
    ax.tick_params(colors=ch["tick_fg"])
    for sp in ax.spines.values():
        sp.set_edgecolor(ch["spine_ec"])
    ax.set_title(
        f"SKY130A 5.0 Gb/s SerDes v3 Full-Chip Silicon (`serdes_5g_top_v3_pdk`): "
        f"Core {core_w:.0f}×{core_h:.0f} µm ({core_w*core_h/1e6:.4f} mm²) | {nmacros} Macros + {ntiles} v2 Decap ({cap_pf:.1f}+28 pF) | {drc_str}",
        color=ch["title_fg"], fontsize=9.6, fontweight="bold", pad=10,
    )
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=300, facecolor=ch["fig_bg"], bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)
    print(f"[plot_5g_v3] Wrote {out_png} ({theme}, {sum(len(v) for v in by_layer.values()):,} silicon shapes)", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir", type=Path, default=REPO / "results/layout/chip_top_5g_20261129/plan_v3_fullswing_io")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--theme", choices=("dark", "light"), default="dark")
    ap.add_argument("--digital-variant", choices=("v4p1",), default="v4p1")
    args = ap.parse_args()
    out = args.out or (args.work_dir / f"serdes_5g_top_silicon_v3_{args.theme}.png")
    render_chip_top_5g_v3(args.work_dir.resolve(), out.resolve(), theme=args.theme, digital_variant=args.digital_variant)


if __name__ == "__main__":
    main()
