#!/usr/bin/env python3
"""Real-Geometry 2D FVM Static IR-Drop & DC EM Signoff for 5.0 Gb/s SerDes v3 (`serdes_5g_top_v3_pdk`).

Reuses the exact overlap-free 2D Boolean-union cell-centered FVM solver & SKY130A hot 100 C
sheet/via resistance constants from `analyze_chip_5g_ir_em.py` (without modifying the frozen v2
analyzer), updated for the 20-macro `v3_fullswing_io` layout (`1032 x 684 um` core):
  - Replaces TX SST v5 (15.91/17.50 mA) with real unified TX SST v6 R2 CPEX full-swing 1000 mVppd
    (`32.39 mA TT / 38.00 mA FF+85 C peak` across its dual 76 um West+East M5 `VDD_TX` trunks and
    ZERO-VIA West M5 `VSS` spine merge!).
  - Evaluates exact KCL across all 8 domains with distributed GSSG perimeter VSS bondring pads.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import PatchCollection
from matplotlib.colors import PowerNorm
from matplotlib.patches import Rectangle
import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import analyze_chip_5g_ir_em as ir2  # noqa: E402
import build_chip_top_5g_v3_pdk as b5v3  # noqa: E402


def build_5g_v3_macro_loads(macros: list[b5v3.MacroMeta]) -> tuple[list[ir2.PortLoad], list[ir2.PortLoad]]:
    """Build exact measured 5G v3 macro VDD & VSS port currents with strict KCL conservation."""
    by = {m.inst: m for m in macros}
    dig = by["digital_v4"]
    x_dig_e = round(dig.x + dig.w - 3.5, 3)
    vpwr_pts = [(x_dig_e, round(dig.y + yl, 3)) for yl in (33.2, 69.2, 105.2, 141.2, 177.2, 213.2, 249.2, 285.2, 321.2) if yl < dig.h - 2.0]
    vgnd_pts = [(x_dig_e, round(dig.y + yl, 3)) for yl in (15.2, 51.2, 87.2, 123.2, 159.2, 195.2, 231.2, 267.2, 303.2, 339.2) if yl < dig.h - 2.0]

    def pt(inst: str, port: str) -> list[tuple[float, float]]:
        wx, wy, _ = by[inst].port_world(port)
        return [(wx, wy)]

    # 1. Quiet regulated domain VDD_Q (sourced on-chip at ldo_kelvin.quiet)
    i_vco_tt, i_vco_pk = 5.88, 8.06
    i_cp_tt, i_cp_pk = 0.40, 0.55
    i_sspd_tt, i_sspd_pk = 1.94, 2.90
    i_lf_tt, i_lf_pk = 0.01, 0.02
    i_vddq_tt = round(i_vco_tt + i_cp_tt + i_sspd_tt + i_lf_tt, 4)
    i_vddq_pk = round(i_vco_pk + i_cp_pk + i_sspd_pk + i_lf_pk, 4)

    # 2. HV18 Kelvin LDO (VDD_HV33 -> VDD_Q + Iq; host -> VDD_BIAS)
    i_ldo_iq_tt, i_ldo_iq_pk = 0.16, 0.25
    i_ldo_host_tt, i_ldo_host_pk = 0.05, 0.10
    i_hv33_tt = round(i_vddq_tt + i_ldo_iq_tt, 4)
    i_hv33_pk = round(i_vddq_pk + i_ldo_iq_pk, 4)

    # 3. BIAS Top v2 (VDD_BIAS)
    i_bias_tt, i_bias_pk = 0.78, 0.96

    # 4. 5G Clock Bay + Isolated VDD_A PLL/Monitor (VDD_A)
    i_clk_tt, i_clk_pk = 6.42, 8.80
    i_div_tt, i_div_pk = 3.17, 3.55
    i_txq_tt, i_txq_pk = 2.48, 3.20
    i_pfd_tt, i_pfd_pk = 0.35, 0.55
    i_mon_tt, i_mon_pk = 0.30, 0.45

    # 5. NEW 5G TX SST v6 R2 Full-Swing 1000 mVppd (VDD_TX):
    #    58.30 mW / 1.80 V = 32.39 mA TT (sw=11 1000 mVppd, sw=00 400 mVppd = 25.26 mA);
    #    38.00 mA FF 1.95 V +85 C sustained peak across dual 76 um West & East M5 trunks!
    i_tx_tt, i_tx_pk = 32.39, 38.00
    tx_vdd_pts = [(459.0, 2.5), (647.0, 2.5)]
    tx_vss_pts = [(409.5, 40.0), (409.5, 136.0), (409.5, 232.0)]

    # 6. 5G RX Top (VDD_RX: W3 CTLE + 4->8 PI v4 + 8x 5G Slicers + Deser16)
    i_rx_tt, i_rx_pk = 40.08, 51.66

    # 7. 5G Digital Top v4p1 (VDD_D)
    i_dig_tt, i_dig_pk = 7.00, 14.50

    vdd_loads: list[ir2.PortLoad] = [
        ir2.PortLoad("ldo_kelvin", "vin", "VDD_HV33", "metal5", pt("ldo_kelvin", "vin"), i_hv33_tt, i_hv33_pk,
                     "VDD_Q sum (incl. active SSPD) + LDO Iq"),
        ir2.PortLoad("ldo_kelvin", "host", "VDD_BIAS", "metal2", pt("ldo_kelvin", "host"), i_ldo_host_tt, i_ldo_host_pk,
                     "HV18 LDO 1.8V host enable/trim interface"),
        ir2.PortLoad("bias_top_v2", "vdd", "VDD_BIAS", "metal3", pt("bias_top_v2", "vdd"), i_bias_tt, i_bias_pk,
                     "bias/v2 postlayout: 0.781mA TT, 0.955mA 135-corner max"),
        ir2.PortLoad("lc_vco_oct", "vdd", "VDD_Q", "metal4", pt("lc_vco_oct", "vdd"), i_vco_tt, i_vco_pk,
                     "vco_5g_oct CPEX: 5.883mA TT, 8.055mA FF 1.95V max"),
        ir2.PortLoad("cp_5g_prog", "vdd", "VDD_Q", "metal3", pt("cp_5g_prog", "vdd"), i_cp_tt, i_cp_pk,
                     "cp_5g_prog_pdk CPEX"),
        ir2.PortLoad("sspd_5g", "vdd", "VDD_Q", "metal3", pt("sspd_5g", "vdd"), i_sspd_tt, i_sspd_pk,
                     "sspd_5g CPEX: 1.94mA active TT, 2.90mA FF peak"),
        ir2.PortLoad("lf_5g_prog", "vdd", "VDD_Q", "metal3", pt("lf_5g_prog", "vdd"), i_lf_tt, i_lf_pk,
                     "lf_5g_prog_pdk passive filter leakage"),
        ir2.PortLoad("clk_host_5g", "vdd_clk", "VDD_A", "metal5", pt("clk_host_5g", "vdd_clk"), i_clk_tt, i_clk_pk,
                     "2x r5 @ 2.5G: 6.42mA TT / 8.80mA FF85"),
        ir2.PortLoad("div_ab_5g_v2", "vdd", "VDD_A", "metal4", pt("div_ab_5g_v2", "vdd"), i_div_tt, i_div_pk,
                     "div_ab_5g_v2 CPEX 5G /10: 3.17mA TT, 3.55mA FF+85C"),
        ir2.PortLoad("tx_qdiv2_5g", "vdd", "VDD_A", "metal3", pt("tx_qdiv2_5g", "vdd"), i_txq_tt, i_txq_pk,
                     "tx_qdiv2_5g: 2.48mA TT / 3.20mA FF"),
        ir2.PortLoad("pfd_5g_prog", "vdd", "VDD_A", "metal3", pt("pfd_5g_prog", "vdd"), i_pfd_tt, i_pfd_pk,
                     "pfd_5g_prog_pdk CPEX on VDD_A"),
        ir2.PortLoad("pll_mon_5g", "vdd", "VDD_A", "metal3", pt("pll_mon_5g", "vdd"), i_mon_tt, i_mon_pk,
                     "pll_mon_5g_pdk v2 on VDD_A"),
        ir2.PortLoad("tx_sst_v6_r2", "vdd", "VDD_TX", "metal5", tx_vdd_pts, i_tx_tt, i_tx_pk,
                     "TX v6 R2 1000 mVppd full-swing 16:1 CPEX (32.39mA TT; 38.00mA FF+85C peak) across dual 76um trunks"),
        ir2.PortLoad("rx_top_5g", "vdd", "VDD_RX", "metal5", pt("rx_top_5g", "vdd"), i_rx_tt, i_rx_pk,
                     "Integrated rx_top_5g_pdk (PI v4) CPEX: 40.08mA TT / 51.66mA FF+85C peak"),
        ir2.PortLoad("digital_v4", "VPWR", "VDD_D", "metal5", vpwr_pts, i_dig_tt, i_dig_pk,
                     "digital_v4 v4p1 across 9 East M5 VPWR stripes"),
    ]

    div_vss_pt = [(by["div_ab_5g_v2"].port_world("vss")[0], 545.8)]
    vss_loads: list[ir2.PortLoad] = [
        ir2.PortLoad("ldo_kelvin", "vss", "VSS", "metal4", pt("ldo_kelvin", "vss"), round(i_ldo_iq_tt + i_ldo_host_tt, 4), round(i_ldo_iq_pk + i_ldo_host_pk, 4),
                     "LDO quiescent + host return"),
        ir2.PortLoad("bias_top_v2", "vss", "VSS", "metal1", pt("bias_top_v2", "vss"), i_bias_tt, i_bias_pk, "Return of bias_top_v2"),
        ir2.PortLoad("lc_vco_oct", "vss", "VSS", "metal4", pt("lc_vco_oct", "vss"), i_vco_tt, i_vco_pk, "Return of lc_vco_oct"),
        ir2.PortLoad("cp_5g_prog", "vss", "VSS", "metal3", pt("cp_5g_prog", "vss"), i_cp_tt, i_cp_pk, "Return of cp_5g_prog"),
        ir2.PortLoad("sspd_5g", "vss", "VSS", "metal3", pt("sspd_5g", "vss"), i_sspd_tt, i_sspd_pk, "Return of sspd_5g"),
        ir2.PortLoad("lf_5g_prog", "vss", "VSS", "metal3", pt("lf_5g_prog", "vss"), i_lf_tt, i_lf_pk, "Return of lf_5g_prog"),
        ir2.PortLoad("clk_host_5g", "vss", "VSS", "metal5", pt("clk_host_5g", "vss"), i_clk_tt, i_clk_pk, "Return of clk_host_5g"),
        ir2.PortLoad("div_ab_5g_v2", "vss", "VSS", "metal4", div_vss_pt, i_div_tt, i_div_pk, "Return of div_ab_5g_v2"),
        ir2.PortLoad("tx_qdiv2_5g", "vss", "VSS", "metal3", pt("tx_qdiv2_5g", "vss"), i_txq_tt, i_txq_pk, "Return of tx_qdiv2_5g"),
        ir2.PortLoad("pfd_5g_prog", "vss", "VSS", "metal3", pt("pfd_5g_prog", "vss"), i_pfd_tt, i_pfd_pk, "Return of pfd_5g_prog"),
        ir2.PortLoad("pll_mon_5g", "vss", "VSS", "metal3", pt("pll_mon_5g", "vss"), i_mon_tt, i_mon_pk, "Return of pll_mon_5g"),
        ir2.PortLoad("tx_sst_v6_r2", "vss", "VSS", "metal5", tx_vss_pts, i_tx_tt, i_tx_pk,
                     "Return of tx_sst_v6_r2 along full-height ZERO-VIA West M5 VSS rail"),
        ir2.PortLoad("rx_top_5g", "vss", "VSS", "metal5", pt("rx_top_5g", "vss"), i_rx_tt, i_rx_pk, "Return of rx_top_5g"),
        ir2.PortLoad("digital_v4", "VGND", "VSS", "metal5", vgnd_pts, i_dig_tt, i_dig_pk, "Return of digital_v4 across 10 East M5 stripes"),
    ]

    ext_vdd_tt = sum(l.i_tt_ma for l in vdd_loads if l.domain != "VDD_Q")
    ext_vdd_pk = sum(l.i_peak_ma for l in vdd_loads if l.domain != "VDD_Q")
    vss_tt = sum(l.i_tt_ma for l in vss_loads)
    vss_pk = sum(l.i_peak_ma for l in vss_loads)
    assert abs(ext_vdd_tt - vss_tt) < 1e-6, f"KCL TT mismatch: {ext_vdd_tt} vs {vss_tt}"
    assert abs(ext_vdd_pk - vss_pk) < 1e-6, f"KCL Peak mismatch: {ext_vdd_pk} vs {vss_pk}"
    return vdd_loads, vss_loads


def plot_ir_em_5g_v3_report(
    core_w: float,
    core_h: float,
    macros: list[b5v3.MacroMeta],
    decaps: list[b5v3.DecapBank],
    labels: dict,
    labels_all: dict,
    dom_res: dict[str, dict],
    summary_rows: list[dict],
    out_png: Path,
) -> None:
    """Render clean 3-panel 5G v3 real-geometry 2D IR-drop & DC EM signoff dashboard."""
    fig = plt.figure(figsize=(18.6, 10.6), dpi=240, facecolor="white")
    gs = fig.add_gridspec(2, 2, width_ratios=[1.36, 1.0], height_ratios=[1.0, 1.0], wspace=0.17, hspace=0.28)
    ax_map = fig.add_subplot(gs[:, 0])
    ax_ir = fig.add_subplot(gs[0, 1])
    ax_em = fig.add_subplot(gs[1, 1])

    ax_map.set_facecolor("#f8fafc")
    ax_map.add_patch(Rectangle((0, 0), core_w, core_h, fill=True, facecolor="#ffffff", edgecolor="#1e293b", lw=1.6, zorder=1))

    macro_short = {
        "ldo_kelvin": "HV18 LDO\nKelvin",
        "lc_vco_oct": "5G Oct LC-VCO\n+ QDiv2 (R90)",
        "bias_top_v2": "BIAS v2",
        "lf_5g_prog": "LF v2",
        "cp_5g_prog": "CP v5",
        "sspd_5g": "SSPD 5G",
        "pfd_5g_prog": "PFD",
        "pll_mon_5g": "PLL Mon v2",
        "clk_host_5g": "CLK Host",
        "div_ab_5g_v2": "Div A/B",
        "tx_qdiv2_5g": "TX QDiv2",
        "tx_sst_v6_r2": "TX SST v6 R2\n(1.0 Vppd, 38 mA Pk)",
        "rx_top_5g": "RX Top 5G\n(PI v4, 51.7 mA Pk)",
        "digital_v4": "Digital Top v4p1\n(32b, 6.5k cells)",
        "esd_clamp_rx": "ESD RX",
        "esd_clamp_tx": "ESD TX",
        "io_tx_p": "IO TX_P",
        "io_tx_n": "IO TX_N",
        "io_rx_p": "IO RX_P",
        "io_rx_n": "IO RX_N",
    }
    for m in macros:
        ax_map.add_patch(Rectangle((m.x, m.y), m.w, m.h, facecolor=m.color, edgecolor="#64748b", lw=0.85, alpha=0.40, zorder=2))
        cx, cy = m.x + 0.5 * m.w, m.y + 0.5 * m.h
        lbl = macro_short.get(m.inst, m.inst)
        rot = 90 if m.h > 2.2 * m.w else 0
        fs = 7.6 if m.w * m.h > 30000 else (6.0 if m.w * m.h > 4000 else 5.2)
        if m.inst == "tx_sst_v6_r2":
            ax_map.text(cx + 12.0, m.y + 185.0, lbl, ha="center", va="center", fontsize=7.6, fontweight="bold", color="#1e293b", zorder=4)
        elif m.inst == "rx_top_5g":
            ax_map.text(cx, m.y + 114.0, lbl, ha="center", va="center", fontsize=7.6, fontweight="bold", color="#1e293b", zorder=11)
        elif m.inst == "digital_v4":
            ax_map.text(cx, m.y + 92.0, lbl, ha="center", va="center", fontsize=8.0, fontweight="bold", color="#1e293b", zorder=4)
        else:
            ax_map.text(cx, cy, lbl, ha="center", va="center", fontsize=fs, fontweight="bold", color="#334155", rotation=rot, zorder=4)

    for d in decaps:
        ax_map.add_patch(Rectangle((d.x, d.y), d.w, d.h, facecolor="#dcfce7", edgecolor="#16a34a", lw=0.7, ls="--", alpha=0.55, zorder=2))

    layer_zorder = {"metal1": 5, "metal2": 6, "metal3": 7, "metal4": 8, "metal5": 9}
    vmax_plot = max(max(dom_res[d]["peak"]["max_macro_ir_mv"] for d in ir2.VDD_DOMAINS), dom_res["VSS"]["peak"]["max_macro_ir_mv"])
    cbar_max = float(math.ceil(vmax_plot / 5.0) * 5.0)
    norm = PowerNorm(gamma=0.55, vmin=0.0, vmax=cbar_max)
    cmap = plt.get_cmap("turbo")

    for dom in ("VSS", *ir2.VDD_DOMAINS):
        cmeta = dom_res[dom]["cell_meta"]
        v_mv = dom_res[dom]["peak"]["cell_v_mv"]
        for lyr in ir2.METAL_LAYERS:
            lpatches, lvals = [], []
            for idx, (cl, ix, iy, x0, y0, x1, y1) in enumerate(cmeta):
                if cl == lyr and min(x1 - x0, y1 - y0) >= 0.05:
                    lpatches.append(Rectangle((x0, y0), x1 - x0, y1 - y0))
                    lvals.append(v_mv[idx])
            if lpatches:
                pc = PatchCollection(lpatches, cmap=cmap, norm=norm, edgecolor="face", linewidth=0.55 if lyr in ("metal2", "metal3") else 0.30, alpha=0.95, zorder=layer_zorder[lyr])
                pc.set_array(np.array(lvals))
                ax_map.add_collection(pc)

    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    sm.set_array([])
    cbar = fig.colorbar(sm, ax=ax_map, orientation="horizontal", fraction=0.036, pad=0.068, aspect=42)
    cand = [0, 2, 5, 10, 15, 20, 25]
    ticks = [t for t in cand if t < vmax_plot - 1.5] + [round(vmax_plot, 1)]
    cbar.set_ticks(ticks)
    cbar.set_ticklabels([f"{t:g}" for t in ticks])
    cbar.set_label(f"Peak Static IR Drop / VSS Bounce (mV, Hot 100°C R; √-scaled 0–{vmax_plot:.1f} mV)", fontsize=8.3, fontweight="bold")
    cbar.ax.tick_params(labelsize=8.0)

    by_m = {m.inst: m for m in macros}
    for pnm in ("VDD_HV33", "VDD_BIAS", "VDD_A", "VDD_D", "VDD_RX", "VDD_TX"):
        _, px, py, _ = labels[pnm]
        ax_map.scatter([px], [py], s=52, marker="^", facecolor="#0284c7", edgecolor="#ffffff", lw=0.9, zorder=15)
    vss_drawn = labels_all.get("VSS", [labels["VSS"]])
    for _, vx, vy, _ in vss_drawn:
        ax_map.scatter([vx], [vy], s=52, marker="s", facecolor="#0f172a", edgecolor="#ffffff", lw=0.9, zorder=15)
    pq_x, pq_y, _ = by_m["ldo_kelvin"].port_world("quiet")
    ax_map.scatter([pq_x], [pq_y], s=80, marker="*", facecolor="#dc2626", edgecolor="#ffffff", lw=0.8, zorder=16)

    def _vv(dom: str, mp: str, vp: str) -> tuple[float, float]:
        return dom_res[dom]["peak"]["macro_drops"][mp]["ir_drop_mv"], dom_res["VSS"]["peak"]["macro_drops"][vp]["ir_drop_mv"]

    tx_dv, tx_gv = _vv("VDD_TX", "tx_sst_v6_r2.vdd", "tx_sst_v6_r2.vss")
    rx_dv, rx_gv = _vv("VDD_RX", "rx_top_5g.vdd", "rx_top_5g.vss")
    tq_dv, tq_gv = _vv("VDD_A", "tx_qdiv2_5g.vdd", "tx_qdiv2_5g.vss")
    vco_dv, vco_gv = _vv("VDD_Q", "lc_vco_oct.vdd", "lc_vco_oct.vss")
    dig_dv, dig_gv = _vv("VDD_D", "digital_v4.VPWR", "digital_v4.VGND")
    ldo_dv, _ = _vv("VDD_HV33", "ldo_kelvin.vin", "ldo_kelvin.vss")

    for xy, xyt, txt, col in [
        (by_m["ldo_kelvin"].port_world("vin")[:2], (160, core_h - 24), f"HV33 LDO: VDD {ldo_dv:.1f} mV", "#c2410c"),
        (by_m["lc_vco_oct"].port_world("vdd")[:2], (146, 260), f"VCO/Q Peak:\nVDD {vco_dv:.1f} | VSS {vco_gv:.1f} mV", "#b91c1c"),
        ((523.0, 355.0), (740, 610), f"VDD_A (TX QDiv2):\nVDD {tq_dv:.1f} | VSS {tq_gv:.1f} mV", "#6d28d9"),
        ((1025.0, 467.2), (830, 500), f"Digital v4p1 (9/10 stripes):\nVDD {dig_dv:.1f} | VSS {dig_gv:.1f} mV", "#1d4ed8"),
        ((540.0, 4.0), (540, 82), f"TX v6 R2 (38 mA Pk, 76µm Dual):\nVDD {tx_dv:.1f} | VSS {tx_gv:.1f} mV", "#b45309"),
        ((715.0, 118.0), (860, 224), f"RX 5G (51.7 mA Pk):\nVDD {rx_dv:.1f} | VSS {rx_gv:.1f} mV", "#0f766e"),
    ]:
        ax_map.annotate(txt, xy=xy, xytext=xyt, ha="center", va="center", fontsize=6.4, fontweight="bold", color="#0f172a",
                        bbox=dict(boxstyle="round,pad=0.22", fc="#ffffff", ec=col, lw=0.95, alpha=0.96),
                        arrowprops=dict(arrowstyle="->", color=col, lw=1.0), zorder=18)

    ax_map.set_xlim(-110, core_w + 255)
    ax_map.set_ylim(-245, core_h + 75)
    ax_map.set_aspect("equal")
    ax_map.set_xlabel("Die X (µm)", fontsize=9.0, fontweight="bold")
    ax_map.set_ylabel("Die Y (µm)", fontsize=9.0, fontweight="bold")
    ax_map.set_title(f"(a) Real-Geometry 2D Peak IR & Return-Bounce Map on {core_w:.0f}×{core_h:.0f} µm 5G v3 Die ({len(vss_drawn)}-Pad GSSG VSS)", fontsize=9.8, fontweight="bold", pad=8)

    # Panel (b): Per-Domain Static IR
    dom_labels = [r["domain"] for r in summary_rows]
    x = np.arange(len(dom_labels))
    bw = 0.34
    tt_vdd = np.array([r["vdd_drop_tt_mv"] for r in summary_rows])
    tt_vss = np.array([r["vss_bounce_tt_mv"] for r in summary_rows])
    pk_vdd = np.array([r["vdd_drop_peak_mv"] for r in summary_rows])
    pk_vss = np.array([r["vss_bounce_peak_mv"] for r in summary_rows])
    budgets = np.array([r["total_budget_mv"] for r in summary_rows])

    ax_ir.bar(x - bw / 2, tt_vdd, bw, label="TT VDD Drop", color="#38bdf8", edgecolor="#0369a1", lw=0.7)
    ax_ir.bar(x - bw / 2, tt_vss, bw, bottom=tt_vdd, label=f"TT VSS Bounce ({len(vss_drawn)}-pad)", color="#94a3b8", edgecolor="#334155", lw=0.7)
    ax_ir.bar(x + bw / 2, pk_vdd, bw, label="Peak VDD Drop", color="#f97316", edgecolor="#9a3412", lw=0.7)
    ax_ir.bar(x + bw / 2, pk_vss, bw, bottom=pk_vdd, label=f"Peak VSS Bounce ({len(vss_drawn)}-pad)", color="#ef4444", edgecolor="#7f1d1d", lw=0.7, hatch="///")
    for i, bud in enumerate(budgets):
        ax_ir.plot([i - 0.42, i + 0.42], [bud, bud], color="#111827", ls="--", lw=1.4, label="Rail-to-Rail Budget" if i == 0 else None)
    tt_tot, pk_tot = tt_vdd + tt_vss, pk_vdd + pk_vss
    ymax_ir = max(float(np.max(pk_tot)), float(np.max(budgets))) * 1.34
    for i, (vt, vp) in enumerate(zip(tt_tot, pk_tot)):
        ax_ir.text(i - bw / 2, vt + ymax_ir * 0.014, f"{vt:.1f}", ha="center", va="bottom", fontsize=6.6, color="#0c4a6e", fontweight="bold")
        ax_ir.text(i + bw / 2, vp + ymax_ir * 0.014, f"{vp:.1f}", ha="center", va="bottom", fontsize=6.8, color="#7f1d1d", fontweight="bold")
    ax_ir.set_xticks(x)
    ax_ir.set_xticklabels([d.replace("VDD_", "") for d in dom_labels], fontsize=8.3, fontweight="bold")
    ax_ir.set_ylim(0, ymax_ir)
    ax_ir.set_ylabel("Worst-Macro Static IR (mV)", fontsize=8.8, fontweight="bold")
    ax_ir.set_title("(b) Per-Domain Static IR Drop (VDD + VSS, TT vs Peak @ 100°C R)", fontsize=9.8, fontweight="bold")
    ax_ir.grid(axis="y", linestyle=":", alpha=0.55)
    ax_ir.legend(fontsize=6.8, loc="upper left", ncol=2, framealpha=0.94)

    # Panel (c): Per-Domain Worst Metal & Via EM (%)
    em_doms = list(ir2.ALL_DOMAINS)
    xe = np.arange(len(em_doms))
    bw_em = 0.35
    metal_em = [dom_res[d]["peak"]["worst_metal_em"]["em_pct"] for d in em_doms]
    via_em = [dom_res[d]["peak"]["worst_via_em"]["em_max_cut_pct"] for d in em_doms]
    ax_em.bar(xe - bw_em / 2 - 0.02, metal_em, bw_em, label="Peak Worst Metal EM (%)", color="#2563eb", edgecolor="#1e3a8a", lw=0.7)
    ax_em.bar(xe + bw_em / 2 + 0.02, via_em, bw_em, label="Peak Worst Via-Cut EM (%)", color="#dc2626", edgecolor="#7f1d1d", lw=0.7, alpha=0.88)
    ax_em.axhline(100.0, color="#dc2626", ls="--", lw=1.4, label="100% SKY130A 110°C DC EM Limit")
    ax_em.axhline(80.0, color="#d97706", ls=":", lw=1.3, label="80% Design Guideline")
    max_em_all = max(max(metal_em), max(via_em))
    ax_em.set_ylim(0.0, max(125.0, max_em_all * 1.32))
    for i, (vm, vv) in enumerate(zip(metal_em, via_em)):
        halo = dict(boxstyle="square,pad=0.05", fc="#ffffff", ec="none", alpha=0.86)
        ax_em.text(i - bw_em / 2 - 0.03, vm + 2.0, f"{vm:.0f}%", ha="center", va="bottom", fontsize=6.6, color="#1e3a8a", fontweight="bold", bbox=halo, zorder=8)
        ax_em.text(i + bw_em / 2 + 0.03, vv + 2.0, f"{vv:.0f}%", ha="center", va="bottom", fontsize=6.6, color="#991b1b", fontweight="bold", bbox=halo, zorder=8)
    ax_em.set_xticks(xe)
    ax_em.set_xticklabels([d.replace("VDD_", "") for d in em_doms], fontsize=8.3, fontweight="bold")
    ax_em.set_ylabel("Peak DC EM Utilization (%)", fontsize=8.8, fontweight="bold")
    ax_em.set_title("(c) Worst Metal & Via-Cut DC EM Utilization (SKY130A 110°C Limits)", fontsize=9.8, fontweight="bold")
    ax_em.grid(axis="y", linestyle=":", alpha=0.45)
    ax_em.legend(fontsize=6.9, loc="upper left", ncol=2, framealpha=0.94)

    tot_i_tt = dom_res["VSS"]["tt"]["total_current_ma"]
    tot_i_pk = dom_res["VSS"]["peak"]["total_current_ma"]
    tot_p_tt = sum(dom_res[d]["tt"]["total_current_ma"] * ir2.DOMAIN_META[d]["v_nom"] for d in ir2.VDD_DOMAINS if d != "VDD_Q")
    tot_p_pk = sum(dom_res[d]["peak"]["total_current_ma"] * ir2.DOMAIN_META[d]["v_peak"] for d in ir2.VDD_DOMAINS if d != "VDD_Q")
    worst_tot_row = max(summary_rows, key=lambda r: r["total_drop_peak_mv"])
    worst_vdd_dom = max(ir2.VDD_DOMAINS, key=lambda d: dom_res[d]["peak"]["max_macro_ir_mv"])
    worst_em_dom = max(ir2.ALL_DOMAINS, key=lambda d: max(dom_res[d]["peak"]["worst_metal_em"]["em_pct"], dom_res[d]["peak"]["worst_via_em"]["em_max_cut_pct"]))
    worst_em_val = max(dom_res[worst_em_dom]["peak"]["worst_metal_em"]["em_pct"], dom_res[worst_em_dom]["peak"]["worst_via_em"]["em_max_cut_pct"])
    vss_prim_max = dom_res["VSS"]["peak"]["max_macro_ir_mv"]
    em_pass_cnt = sum(1 for d in ir2.ALL_DOMAINS if max(dom_res[d]["peak"]["worst_metal_em"]["em_pct"], dom_res[d]["peak"]["worst_via_em"]["em_max_cut_pct"]) <= 100.0)
    ir_pass_cnt = sum(1 for r in summary_rows if r["vdd_ir_pass"] and r["total_ir_pass"]) + (1 if vss_prim_max <= ir2.DOMAIN_META["VSS"]["total_budget_mv"] else 0)
    stats_txt = (
        f"5G v3 Chip Load (1.0 Vppd TX): {tot_i_tt:.1f} mA ({tot_p_tt:.1f} mW) TT | {tot_i_pk:.1f} mA ({tot_p_pk:.1f} mW) Peak   •   "
        f"Worst VDD: {worst_vdd_dom} ({dom_res[worst_vdd_dom]['peak']['max_macro_ir_mv']:.1f} mV)   •   "
        f"Worst Combined: {worst_tot_row['domain']} ({worst_tot_row['total_drop_peak_mv']:.1f} mV)\n"
        f"VSS Max Bounce ({len(vss_drawn)}-pad GSSG): {vss_prim_max:.1f} mV (Budget 15 mV)   •   "
        f"Worst EM: {worst_em_dom} ({worst_em_val:.1f}%)   •   PASS: {ir_pass_cnt}/8 IR & {em_pass_cnt}/8 EM (<100% 110°C SKY130A)"
    )
    fig.text(0.50, 0.012, stats_txt, ha="center", va="bottom", fontsize=8.2, fontweight="bold", color="#0f172a",
             bbox=dict(boxstyle="round,pad=0.40", fc="#f1f5f9", ec="#64748b", lw=1.0))
    fig.suptitle(
        f"SKY130A 5.0 Gb/s SerDes v3 (`serdes_5g_top_v3_pdk`, {core_w:.0f}×{core_h:.0f} µm Core + 4× HS I/O) — Real-Geometry 2D FVM Static IR-Drop & DC EM Signoff",
        fontsize=12.0, fontweight="bold", y=0.975, color="#0f172a",
    )
    fig.subplots_adjust(left=0.055, right=0.985, top=0.915, bottom=0.115)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=240, facecolor="white")
    plt.close(fig)
    print(f"[ir_em_5g_v3] Saved {out_png} ({out_png.stat().st_size / 1024:.1f} KB)")


def main() -> None:
    t0 = time.time()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mag", type=Path, default=REPO / "results/layout/chip_top_5g_20261129/plan_v3_fullswing_io/serdes_5g_top_v3_pdk.mag")
    ap.add_argument("--out-dir", type=Path, default=REPO / "results/layout/chip_top_5g_20261129/ir_em_5g_v3")
    ap.add_argument("--fig", type=Path, default=None)
    ap.add_argument("--max-cell-um", type=float, default=10.0)
    args = ap.parse_args()
    args.fig = args.fig or (args.out_dir / "serdes_5g_ir_em_v3_fullswing_io.png")

    scale_um, rects, labels, labels_all = ir2.parse_mag_geometry(args.mag)
    dom_geom = ir2.extract_power_domains(rects, labels)
    core_w, core_h, macros, decaps = b5v3.build_5g_v3_floorplan_spec("v4p1")
    by_m = {m.inst: m for m in macros}
    vdd_loads, vss_loads = build_5g_v3_macro_loads(macros)

    pqx, pqy, _ = by_m["ldo_kelvin"].port_world("quiet")
    vss_drawn_sources: list[tuple[str, tuple[float, float, float, float]]] = []
    for lyr, vx, vy, _ in labels_all.get("VSS", [labels["VSS"]]):
        if vx < 0.0 or vx > core_w:
            vss_drawn_sources.append((lyr, (vx - 7.0, vy - 1.0, vx + 7.0, vy + 1.0)))
        else:
            vss_drawn_sources.append((lyr, (vx - 1.0, vy - 7.0, vx + 1.0, vy + 7.0)))

    def clamp_box(dom: str, hw: float, hh: float) -> list[tuple[str, tuple[float, float, float, float]]]:
        lyr, lx, ly, _ = labels[dom]
        return [(lyr, (lx - hw, ly - hh, lx + hw, ly + hh))]

    source_boxes: dict[str, list[tuple[str, tuple[float, float, float, float]]]] = {
        "VDD_HV33": clamp_box("VDD_HV33", 6.0, 1.0),
        "VDD_BIAS": clamp_box("VDD_BIAS", 4.0, 1.0),
        "VDD_Q":    [("metal5", (pqx - 2.2, pqy - 2.2, pqx + 2.2, pqy + 2.2))],
        "VDD_A":    clamp_box("VDD_A",    1.0, 6.0),
        "VDD_D":    clamp_box("VDD_D",    1.0, 7.0),
        "VDD_TX":   clamp_box("VDD_TX",   1.0, 7.0),
        "VDD_RX":   clamp_box("VDD_RX",   7.0, 1.0),
        "VSS":      vss_drawn_sources,
    }

    dom_res: dict[str, dict] = {}
    dom_res_nom_r: dict[str, dict] = {}
    for dom in ir2.ALL_DOMAINS:
        loads = vss_loads if dom == "VSS" else [l for l in vdd_loads if l.domain == dom]
        dom_res[dom] = ir2.solve_domain_fvm_2d(dom, dom_geom[dom], source_boxes[dom], loads, worst_corner_r=True, max_cell_um=args.max_cell_um)
        dom_res_nom_r[dom] = ir2.solve_domain_fvm_2d(dom, dom_geom[dom], source_boxes[dom], loads, worst_corner_r=False, max_cell_um=args.max_cell_um)

    vss_by_macro_tt = {v["macro"]: v["ir_drop_mv"] for v in dom_res["VSS"]["tt"]["macro_drops"].values()}
    vss_by_macro_pk = {v["macro"]: v["ir_drop_mv"] for v in dom_res["VSS"]["peak"]["macro_drops"].values()}

    summary_rows: list[dict] = []
    macro_combined_table: list[dict] = []
    for dom in ir2.VDD_DOMAINS:
        d_tt, d_pk = dom_res[dom]["tt"], dom_res[dom]["peak"]
        best_m_pk = None
        for mp_key, md_pk in d_pk["macro_drops"].items():
            mname = md_pk["macro"]
            md_tt = d_tt["macro_drops"][mp_key]
            g_tt, g_pk = vss_by_macro_tt[mname], vss_by_macro_pk[mname]
            row_m = {
                "domain": dom, "macro": mname, "vdd_port": md_pk["port"],
                "i_tt_ma": md_tt["i_ma"], "i_peak_ma": md_pk["i_ma"],
                "vdd_drop_tt_mv": round(md_tt["ir_drop_mv"], 2),
                "vss_bounce_tt_mv": round(g_tt, 2),
                "total_drop_tt_mv": round(md_tt["ir_drop_mv"] + g_tt, 2),
                "vdd_drop_peak_mv": round(md_pk["ir_drop_mv"], 2),
                "vss_bounce_peak_mv": round(g_pk, 2),
                "total_drop_peak_mv": round(md_pk["ir_drop_mv"] + g_pk, 2),
            }
            macro_combined_table.append(row_m)
            if best_m_pk is None or row_m["total_drop_peak_mv"] > best_m_pk["total_drop_peak_mv"]:
                best_m_pk = row_m

        dm = ir2.DOMAIN_META[dom]
        wm, wv = d_pk["worst_metal_em"], d_pk["worst_via_em"]
        summary_rows.append({
            "domain": dom, "v_nom_v": dm["v_nom"],
            "source_type": "on_chip_ldo (ldo_kelvin.quiet)" if dom == "VDD_Q" else f"top_pin ({dom})",
            "i_tt_ma": d_tt["total_current_ma"], "i_peak_ma": d_pk["total_current_ma"],
            "worst_vdd_macro": d_pk["worst_macro"],
            "max_vdd_drop_tt_mv": d_tt["max_macro_ir_mv"],
            "max_vdd_drop_peak_mv": d_pk["max_macro_ir_mv"],
            "worst_macro_combined": best_m_pk["macro"],
            "vdd_drop_tt_mv": best_m_pk["vdd_drop_tt_mv"],
            "vss_bounce_tt_mv": best_m_pk["vss_bounce_tt_mv"],
            "total_drop_tt_mv": best_m_pk["total_drop_tt_mv"],
            "vdd_drop_peak_mv": best_m_pk["vdd_drop_peak_mv"],
            "vss_bounce_peak_mv": best_m_pk["vss_bounce_peak_mv"],
            "total_drop_peak_mv": best_m_pk["total_drop_peak_mv"],
            "vdd_drop_tt_nom_r_mv": round(dom_res_nom_r[dom]["tt"]["max_macro_ir_mv"], 2),
            "vdd_budget_mv": dm["vdd_budget_mv"], "total_budget_mv": dm["total_budget_mv"],
            "vdd_ir_pass": bool(d_pk["max_macro_ir_mv"] <= dm["vdd_budget_mv"]),
            "total_ir_pass": bool(best_m_pk["total_drop_peak_mv"] <= dm["total_budget_mv"]),
            "worst_metal_em_pct": wm["em_pct"], "worst_metal_layer": wm["layer"],
            "worst_via_em_pct": wv["em_max_cut_pct"], "worst_via_layer": wv["vlyr"],
            "em_pass": bool(max(wm["em_pct"], wv["em_max_cut_pct"]) <= 100.0),
        })

    hotspots: list[dict] = []
    for dom in ir2.ALL_DOMAINS:
        dp = dom_res[dom]["peak"]
        for lyr, info in dp["metal_em_by_layer"].items():
            if info["em_pct"] >= 80.0:
                hotspots.append({"domain": dom, "kind": "metal", "layer": lyr, "em_pct": info["em_pct"], "i_ma": info["i_seg_ma"], "width_um": info["w_um"], "j_ma_per_um": info["j_ma_per_um"], "xy_um": info["xy_um"]})
        for va in dp["via_arrays_exceed_80pct"]:
            hotspots.append({"domain": dom, "kind": "via_array", "layer": va["vlyr"], "n_cuts": va["n_cuts"], "em_pct": va["em_max_cut_pct"], "em_avg_pct": va["em_avg_pct"], "i_total_ma": va["i_total_ma"], "xy_um": va["xy_um"]})
    hotspots.sort(key=lambda h: h["em_pct"], reverse=True)

    tot_i_tt = dom_res["VSS"]["tt"]["total_current_ma"]
    tot_i_pk = dom_res["VSS"]["peak"]["total_current_ma"]
    tot_p_tt = round(sum(dom_res[d]["tt"]["total_current_ma"] * ir2.DOMAIN_META[d]["v_nom"] for d in ir2.VDD_DOMAINS if d != "VDD_Q"), 2)
    tot_p_pk = round(sum(dom_res[d]["peak"]["total_current_ma"] * ir2.DOMAIN_META[d]["v_peak"] for d in ir2.VDD_DOMAINS if d != "VDD_Q"), 2)

    all_ir_pass = bool(all(r["vdd_ir_pass"] and r["total_ir_pass"] for r in summary_rows) and (dom_res["VSS"]["peak"]["max_macro_ir_mv"] <= ir2.DOMAIN_META["VSS"]["total_budget_mv"]))
    all_em_pass = bool(all(r["em_pass"] for r in summary_rows) and (max(dom_res["VSS"]["peak"]["worst_metal_em"]["em_pct"], dom_res["VSS"]["peak"]["worst_via_em"]["em_max_cut_pct"]) <= 100.0))

    report = {
        "cell": "serdes_5g_top_v3_pdk",
        "mag_source": str(args.mag.resolve().relative_to(REPO)),
        "mag_scale_um": scale_um,
        "core_um": [core_w, core_h],
        "vss_pads_drawn": len(vss_drawn_sources),
        "resistance_corner_primary": "worst_case_hot_100C",
        "all_ir_pass_8of8": all_ir_pass,
        "all_em_pass_8of8": all_em_pass,
        "chip_totals": {
            "external_current_tt_ma": round(tot_i_tt, 2),
            "external_current_peak_ma": round(tot_i_pk, 2),
            "total_power_tt_mw": tot_p_tt,
            "total_power_peak_mw": tot_p_pk,
            "kcl_verified": True,
        },
        "domain_summary": summary_rows,
        "macro_combined_ir": macro_combined_table,
        "domains_hot_100c": ir2.strip_plot_arrays(dom_res),
        "domains_nom_25c_tt_ref": {
            dom: {"max_macro_ir_tt_mv": dom_res_nom_r[dom]["tt"]["max_macro_ir_mv"], "worst_macro": dom_res_nom_r[dom]["tt"]["worst_macro"]}
            for dom in ir2.ALL_DOMAINS
        },
        "hotspots_ge_80pct_em": hotspots,
        "figure": str(args.fig.resolve().relative_to(REPO)),
        "elapsed_s": round(time.time() - t0, 2),
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_json = args.out_dir / "summary.json"
    out_json.write_text(json.dumps(report, indent=2) + "\n")
    plot_ir_em_5g_v3_report(core_w, core_h, macros, decaps, labels, labels_all, dom_res, summary_rows, args.fig)

    print(f"\n=== 5G v3 (`serdes_5g_top_v3_pdk`) REAL-GEOMETRY 2D FVM IR/EM AUDIT ({report['elapsed_s']}s) ===")
    print(f"Chip External Current: TT = {tot_i_tt:.2f} mA ({tot_p_tt:.1f} mW @1Vppd) | Peak = {tot_i_pk:.2f} mA ({tot_p_pk:.1f} mW) | 8/8 IR={all_ir_pass} | 8/8 EM={all_em_pass}")
    print(f"{'Domain':9s} | {'I_TT':>6s} {'I_Pk':>6s} | {'VDD_TT':>6s} {'VSS_TT':>6s} {'Tot_TT':>6s} | {'VDD_Pk':>6s} {'VSS_Pk':>6s} {'Tot_Pk':>6s} (Bud) | {'MetEM':>6s} {'ViaEM':>7s} | Worst Macro")
    for r in summary_rows:
        print(
            f"{r['domain']:9s} | {r['i_tt_ma']:5.2f}m {r['i_peak_ma']:5.2f}m | "
            f"{r['vdd_drop_tt_mv']:6.2f} {r['vss_bounce_tt_mv']:6.2f} {r['total_drop_tt_mv']:6.2f} | "
            f"{r['vdd_drop_peak_mv']:6.2f} {r['vss_bounce_peak_mv']:6.2f} {r['total_drop_peak_mv']:6.2f} ({r['total_budget_mv']:4.0f}) | "
            f"{r['worst_metal_em_pct']:5.0f}% {r['worst_via_em_pct']:6.0f}% | {r['worst_macro_combined']}"
        )
    vp, vt = dom_res["VSS"]["peak"], dom_res["VSS"]["tt"]
    print(
        f"{f'VSS({len(vss_drawn_sources)}pad)':9s} | {vt['total_current_ma']:5.2f}m {vp['total_current_ma']:5.2f}m | "
        f"   —   {vt['max_macro_ir_mv']:6.2f}    —   |    —   {vp['max_macro_ir_mv']:6.2f}    —   (  15) | "
        f"{vp['worst_metal_em']['em_pct']:5.0f}% {vp['worst_via_em']['em_max_cut_pct']:6.0f}% | {vp['worst_macro']}"
    )
    print(f"Hotspots >= 80% Peak: {len(hotspots)}")
    for h in hotspots[:8]:
        print("  ", h)
    print(f"Saved JSON: {out_json}")


if __name__ == "__main__":
    main()
