#!/usr/bin/env python3
"""Real-Geometry 2D FVM Static IR-Drop & DC EM Signoff for QFN-48 5.0 Gb/s SerDes Test-Chip (`serdes_5g_testchip_pdk`).

Reuses the exact overlap-free 2D Boolean-union cell-centered FVM solver & SKY130A hot 100 C R / 110 C EM
constants from `analyze_chip_5g_ir_em.py` (never touching frozen v2/v3 scripts), placing real voltage
sources directly at all QFN-48 power & VSS bondpad port coordinates on the `1634 x 1259 um` packaged die:
  - 7 external power domains sourced at their real QFN-48 bondpads (10 power pads total; VDD_Q regulated
    on-chip at `ldo_kelvin.quiet`) + 17 distributed QFN-48 VSS bondpads (including TX & RX GSSG).
  - Full measured CPEX currents across all 16 active core + auxiliary macros:
      * Core PHY macros (HV18 LDO, BIAS v2, 5G Oct LC-VCO, CP v2, SSPD 5G, LF v2, CLK Host, Div A/B v2,
        TX QDiv2, PFD v2, PLL Mon v2, TX SST v6 R2 1000 mVppd full-swing 32.39/38.00 mA, RX Top 5G 40.08/51.66 mA)
      * `digital_v4_testchip` (`v4p2_testchip`, 9.9k cells across 10 VPWR / 11 VGND East M5 stripes: 10.0/18.0 mA)
      * `refclk_rx_250m_pdk` (1.14/1.86 mA on `VDD_A`) & `atest_mux_5g_pdk` (0.12/0.16 mA on `VDD_A`).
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
import build_chip_top_5g_testchip_pdk as tc  # noqa: E402


def build_5g_testchip_macro_loads(macros: list[tc.MacroMeta]) -> tuple[list[ir2.PortLoad], list[ir2.PortLoad]]:
    """Build exact measured QFN-48 5G test-chip macro VDD & VSS currents with strict KCL conservation."""
    by = {m.inst: m for m in macros}
    dig = by["digital_v4"]
    x_dig_e = round(dig.x + dig.w - 3.5, 3)
    vpwr_pts = [(x_dig_e, round(dig.y + yl, 3)) for yl in (30.48, 66.48, 102.48, 138.48, 174.48, 210.48, 246.48, 282.48, 318.48, 354.48)]
    vgnd_pts = [(x_dig_e, round(dig.y + yl, 3)) for yl in (12.48, 48.48, 84.48, 120.48, 156.48, 192.48, 228.48, 264.48, 300.48, 336.48, 372.48)]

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

    # 4. 5G Clock Bay + Isolated VDD_A PLL/Monitor + Aux 5G Analog Front-End (VDD_A)
    i_clk_tt, i_clk_pk = 6.42, 8.80
    i_div_tt, i_div_pk = 3.17, 3.55
    i_txq_tt, i_txq_pk = 2.48, 3.20
    i_pfd_tt, i_pfd_pk = 0.35, 0.55
    i_mon_tt, i_mon_pk = 0.30, 0.45
    i_ref_tt, i_ref_pk = 1.14, 1.86      # refclk_rx_250m_pdk CPEX verified
    i_at_tt, i_at_pk = 0.12, 0.16        # atest_mux_5g_pdk CPEX verified

    # 5. 5G TX SST v6 R2 Full-Swing 1000 mVppd (VDD_TX)
    i_tx_tt, i_tx_pk = 32.39, 38.00
    tx_vdd_pts = [(459.0, 2.5), (647.0, 2.5)]
    tx_vss_pts = [(409.5, 40.0), (409.5, 136.0), (409.5, 232.0)]

    # 6. 5G RX Top (VDD_RX)
    i_rx_tt, i_rx_pk = 40.08, 51.66

    # 7. 5G Digital Top v4p2_testchip (9.9k cells across 10 VPWR / 11 VGND East M5 stripes)
    i_dig_tt, i_dig_pk = 10.00, 18.00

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
        ir2.PortLoad("refclk_rx_250m", "vdd", "VDD_A", "metal4", pt("refclk_rx_250m", "vdd"), i_ref_tt, i_ref_pk,
                     "refclk_rx_250m_pdk CPEX: 1.14mA TT / 1.86mA FF+85C"),
        ir2.PortLoad("atest_mux_5g", "vdd", "VDD_A", "metal4", pt("atest_mux_5g", "vdd"), i_at_tt, i_at_pk,
                     "atest_mux_5g_pdk CPEX: 0.12mA TT / 0.16mA FF+85C"),
        ir2.PortLoad("tx_sst_v6_r2", "vdd", "VDD_TX", "metal5", tx_vdd_pts, i_tx_tt, i_tx_pk,
                     "TX v6 R2 1000 mVppd full-swing 16:1 CPEX across dual 76um trunks"),
        ir2.PortLoad("rx_top_5g", "vdd", "VDD_RX", "metal5", pt("rx_top_5g", "vdd"), i_rx_tt, i_rx_pk,
                     "Integrated rx_top_5g_pdk (PI v4) CPEX: 40.08mA TT / 51.66mA FF+85C peak"),
        ir2.PortLoad("digital_v4", "VPWR", "VDD_D", "metal5", vpwr_pts, i_dig_tt, i_dig_pk,
                     "digital_v4_testchip (v4p2, 9.9k cells) across 10 East M5 VPWR stripes"),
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
        ir2.PortLoad("refclk_rx_250m", "vss", "VSS", "metal4", pt("refclk_rx_250m", "vss"), i_ref_tt, i_ref_pk, "Return of refclk_rx_250m"),
        ir2.PortLoad("atest_mux_5g", "vss", "VSS", "metal4", pt("atest_mux_5g", "vss"), i_at_tt, i_at_pk, "Return of atest_mux_5g"),
        ir2.PortLoad("tx_sst_v6_r2", "vss", "VSS", "metal5", tx_vss_pts, i_tx_tt, i_tx_pk,
                     "Return of tx_sst_v6_r2 along full-height ZERO-VIA West M5 VSS rail"),
        ir2.PortLoad("rx_top_5g", "vss", "VSS", "metal5", pt("rx_top_5g", "vss"), i_rx_tt, i_rx_pk, "Return of rx_top_5g"),
        ir2.PortLoad("digital_v4", "VGND", "VSS", "metal5", vgnd_pts, i_dig_tt, i_dig_pk, "Return of digital_v4_testchip across 11 East M5 stripes"),
    ]

    ext_vdd_tt = sum(l.i_tt_ma for l in vdd_loads if l.domain != "VDD_Q")
    ext_vdd_pk = sum(l.i_peak_ma for l in vdd_loads if l.domain != "VDD_Q")
    vss_tt = sum(l.i_tt_ma for l in vss_loads)
    vss_pk = sum(l.i_peak_ma for l in vss_loads)
    assert abs(ext_vdd_tt - vss_tt) < 1e-6, f"KCL TT mismatch: {ext_vdd_tt} vs {vss_tt}"
    assert abs(ext_vdd_pk - vss_pk) < 1e-6, f"KCL Peak mismatch: {ext_vdd_pk} vs {vss_pk}"
    return vdd_loads, vss_loads


def build_qfn48_source_boxes(
    macros: list[tc.MacroMeta],
    pinout: list[dict],
) -> tuple[dict[str, list[tuple[str, tuple[float, float, float, float]]]], list[tuple[float, float]], list[tuple[float, float]]]:
    """Place voltage sources directly at ALL real QFN-48 power & VSS bondpad port boundaries."""
    by = {m.inst: m for m in macros}
    vdd_pad_pts: list[tuple[float, float]] = []
    vss_pad_pts: list[tuple[float, float]] = []

    def pad_src(inst: str, port: str, side: str, half_span: float = 10.0) -> tuple[str, tuple[float, float, float, float]]:
        wx, wy, lyr = by[inst].port_world(port)
        # Ensure source box hits top-level M4/M5 bus right at the pad inner port boundary
        if side in ("W", "E"):
            return (lyr, (wx - 3.0, wy - half_span, wx + 3.0, wy + half_span))
        return (lyr, (wx - half_span, wy - 3.0, wx + half_span, wy + 3.0))

    # HV33 pads output vin_3v3 on metal5; 1v8 power & vss pads output on metal4
    hv_srcs = [pad_src("pad_vdd_hv33_1", "vin_3v3", "W", 12.0), pad_src("pad_vdd_hv33_2", "vin_3v3", "N", 12.0)]
    bias_srcs = [pad_src("pad_vdd_bias_w", "vdd", "W", 8.0), pad_src("pad_vdd_bias_s", "vdd", "S", 8.0)]
    vdda_srcs = [pad_src("pad_vdd_a", "vdd", "N", 12.0)]
    vddd_srcs = [pad_src("pad_vdd_d_1", "vdd", "N", 12.0), pad_src("pad_vdd_d_2", "vdd", "E", 12.0)]
    vddtx_srcs = [pad_src("pad_vdd_tx_1", "vdd", "S", 12.0), pad_src("pad_vdd_tx_2", "vdd", "S", 12.0)]
    vddrx_srcs = [pad_src("pad_vdd_rx_1", "vdd", "E", 12.0), pad_src("pad_vdd_rx_2", "vdd", "S", 12.0)]

    for inst in ("pad_vdd_hv33_1", "pad_vdd_hv33_2", "pad_vdd_bias_w", "pad_vdd_bias_s",
                 "pad_vdd_a", "pad_vdd_d_1", "pad_vdd_d_2", "pad_vdd_tx_1", "pad_vdd_tx_2",
                 "pad_vdd_rx_1", "pad_vdd_rx_2"):
        pnm = "vin_3v3" if "hv33" in inst else "vdd"
        wx, wy, _ = by[inst].port_world(pnm)
        vdd_pad_pts.append((wx, wy))

    vss_srcs: list[tuple[str, tuple[float, float, float, float]]] = []
    for rec in pinout:
        if rec["kind"] == "vss":
            inst = rec["inst"]
            wx, wy, _ = by[inst].port_world("vss")
            vss_srcs.append(pad_src(inst, "vss", rec["side"], 12.0))
            vss_pad_pts.append((wx, wy))

    pqx, pqy, _ = by["ldo_kelvin"].port_world("quiet")
    source_boxes: dict[str, list[tuple[str, tuple[float, float, float, float]]]] = {
        "VDD_HV33": hv_srcs,
        "VDD_BIAS": bias_srcs,
        "VDD_Q":    [("metal5", (pqx - 2.2, pqy - 2.2, pqx + 2.2, pqy + 2.2))],
        "VDD_A":    vdda_srcs,
        "VDD_D":    vddd_srcs,
        "VDD_TX":   vddtx_srcs,
        "VDD_RX":   vddrx_srcs,
        "VSS":      vss_srcs,
    }
    return source_boxes, vdd_pad_pts, vss_pad_pts


def plot_ir_em_testchip_report(
    core_w: float,
    core_h: float,
    macros: list[tc.MacroMeta],
    decaps: list[tc.DecapBank],
    vdd_pad_pts: list[tuple[float, float]],
    vss_pad_pts: list[tuple[float, float]],
    dom_res: dict[str, dict],
    summary_rows: list[dict],
    out_png: Path,
) -> None:
    """Render clean 3-panel QFN-48 5G test-chip real-geometry 2D IR-drop & DC EM signoff dashboard."""
    fig = plt.figure(figsize=(19.0, 11.2), dpi=240, facecolor="white")
    gs = fig.add_gridspec(2, 2, width_ratios=[1.38, 1.0], height_ratios=[1.0, 1.0], wspace=0.17, hspace=0.28)
    ax_map = fig.add_subplot(gs[:, 0])
    ax_ir = fig.add_subplot(gs[0, 1])
    ax_em = fig.add_subplot(gs[1, 1])

    ax_map.set_facecolor("#f8fafc")
    ax_map.add_patch(Rectangle((tc.DIE_X0, tc.DIE_Y0), tc.DIE_X1 - tc.DIE_X0, tc.DIE_Y1 - tc.DIE_Y0,
                               fill=True, facecolor="#f1f5f9", edgecolor="#0f172a", lw=1.8, zorder=0))
    ax_map.add_patch(Rectangle((0, 0), core_w, core_h, fill=True, facecolor="#ffffff", edgecolor="#334155", lw=1.2, ls="--", zorder=1))

    macro_short = {
        "ldo_kelvin": "HV18 LDO",
        "lc_vco_oct": "5G Oct LC-VCO\n+ QDiv2",
        "bias_top_v2": "BIAS v2",
        "lf_5g_prog": "LF v2",
        "cp_5g_prog": "CP",
        "sspd_5g": "SSPD",
        "pfd_5g_prog": "PFD",
        "pll_mon_5g": "PLL Mon",
        "clk_host_5g": "CLK Host",
        "div_ab_5g_v2": "Div A/B",
        "tx_qdiv2_5g": "QDiv2",
        "tx_sst_v6_r2": "TX SST v6 R2\n(1.0 Vppd, 38 mA Pk)",
        "rx_top_5g": "RX Top 5G\n(51.7 mA Pk)",
        "digital_v4": "Digital v4p2 TestChip\n(9.9k cells, 18 mA Pk)",
        "refclk_rx_250m": "REF RX",
        "atest_mux_5g": "ATEST",
    }
    for m in macros:
        is_pad = m.inst.startswith("pad_") or m.inst.startswith("io_")
        fc = "#e2e8f0" if is_pad else m.color
        al = 0.55 if is_pad else 0.36
        ax_map.add_patch(Rectangle((m.x, m.y), m.w, m.h, facecolor=fc, edgecolor="#64748b", lw=0.65 if is_pad else 0.85, alpha=al, zorder=2))
        if m.inst in macro_short:
            cx, cy = m.x + 0.5 * m.w, m.y + 0.5 * m.h
            lbl = macro_short[m.inst]
            rot = 90 if m.h > 2.2 * m.w else 0
            fs = 7.2 if m.w * m.h > 30000 else (5.6 if m.w * m.h > 4000 else 4.8)
            ax_map.text(cx, cy, lbl, ha="center", va="center", fontsize=fs, fontweight="bold", color="#1e293b", rotation=rot, zorder=4)

    for d in decaps:
        ax_map.add_patch(Rectangle((d.x, d.y), d.w, d.h, facecolor="#dcfce7", edgecolor="#16a34a", lw=0.6, ls="--", alpha=0.50, zorder=2))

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
                pc = PatchCollection(lpatches, cmap=cmap, norm=norm, edgecolor="face",
                                     linewidth=0.45 if lyr in ("metal2", "metal3") else 0.25, alpha=0.95, zorder=layer_zorder[lyr])
                pc.set_array(np.array(lvals))
                ax_map.add_collection(pc)

    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    sm.set_array([])
    cbar = fig.colorbar(sm, ax=ax_map, orientation="horizontal", fraction=0.036, pad=0.068, aspect=42)
    cand = [0, 2, 5, 10, 15, 20, 25, 30, 40]
    ticks = [t for t in cand if t < vmax_plot - 1.5] + [round(vmax_plot, 1)]
    cbar.set_ticks(ticks)
    cbar.set_ticklabels([f"{t:g}" for t in ticks])
    cbar.set_label(f"Peak Static IR Drop / VSS Bounce (mV, Hot 100°C R; √-scaled 0–{vmax_plot:.1f} mV)", fontsize=8.3, fontweight="bold")

    by_m = {m.inst: m for m in macros}
    ax_map.scatter([p[0] for p in vdd_pad_pts], [p[1] for p in vdd_pad_pts], s=48, marker="^",
                   facecolor="#0284c7", edgecolor="#ffffff", lw=0.8, zorder=15, label="QFN-48 VDD Pads (11)")
    ax_map.scatter([p[0] for p in vss_pad_pts], [p[1] for p in vss_pad_pts], s=44, marker="s",
                   facecolor="#0f172a", edgecolor="#ffffff", lw=0.8, zorder=15, label=f"QFN-48 VSS Pads ({len(vss_pad_pts)})")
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
        (by_m["ldo_kelvin"].port_world("vin")[:2], (160, core_h - 18), f"HV33 LDO: VDD {ldo_dv:.1f} mV", "#c2410c"),
        (by_m["lc_vco_oct"].port_world("vdd")[:2], (155, 290), f"VCO/Q Peak:\nVDD {vco_dv:.1f} | VSS {vco_gv:.1f} mV", "#b91c1c"),
        ((523.0, 355.0), (495, 595), f"VDD_A (QDiv2):\nVDD {tq_dv:.1f} | VSS {tq_gv:.1f} mV", "#6d28d9"),
        ((1054.0, 480.0), (850, 560), f"Digital v4p2 (18 mA):\nVDD {dig_dv:.1f} | VSS {dig_gv:.1f} mV", "#1d4ed8"),
        ((540.0, 4.0), (540, 118), f"TX v6 R2 (38 mA Pk):\nVDD {tx_dv:.1f} | VSS {tx_gv:.1f} mV", "#b45309"),
        ((715.0, 118.0), (865, 224), f"RX 5G (51.7 mA Pk):\nVDD {rx_dv:.1f} | VSS {rx_gv:.1f} mV", "#0f766e"),
    ]:
        ax_map.annotate(txt, xy=xy, xytext=xyt, ha="center", va="center", fontsize=6.2, fontweight="bold", color="#0f172a",
                        bbox=dict(boxstyle="round,pad=0.22", fc="#ffffff", ec=col, lw=0.95, alpha=0.96),
                        arrowprops=dict(arrowstyle="->", color=col, lw=1.0), zorder=18)

    ax_map.set_xlim(tc.DIE_X0 - 25, tc.DIE_X1 + 25)
    ax_map.set_ylim(tc.DIE_Y0 - 25, tc.DIE_Y1 + 25)
    ax_map.set_aspect("equal")
    ax_map.set_xlabel("Die X (µm)", fontsize=9.0, fontweight="bold")
    ax_map.set_ylabel("Die Y (µm)", fontsize=9.0, fontweight="bold")
    ax_map.set_title(
        f"(a) Real-Geometry 2D Peak IR & Return-Bounce Map on {tc.DIE_X1-tc.DIE_X0:.0f}×{tc.DIE_Y1-tc.DIE_Y0:.0f} µm QFN-48 Die ({len(vss_pad_pts)} VSS + {len(vdd_pad_pts)} VDD Pads)",
        fontsize=9.5, fontweight="bold", pad=8,
    )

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
    ax_ir.bar(x - bw / 2, tt_vss, bw, bottom=tt_vdd, label=f"TT VSS Bounce ({len(vss_pad_pts)}-pad)", color="#94a3b8", edgecolor="#334155", lw=0.7)
    ax_ir.bar(x + bw / 2, pk_vdd, bw, label="Peak VDD Drop", color="#f97316", edgecolor="#9a3412", lw=0.7)
    ax_ir.bar(x + bw / 2, pk_vss, bw, bottom=pk_vdd, label=f"Peak VSS Bounce ({len(vss_pad_pts)}-pad)", color="#ef4444", edgecolor="#7f1d1d", lw=0.7, hatch="///")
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
        f"QFN-48 Test-Chip Load: {tot_i_tt:.1f} mA ({tot_p_tt:.1f} mW) TT | {tot_i_pk:.1f} mA ({tot_p_pk:.1f} mW) Peak   •   "
        f"Worst VDD: {worst_vdd_dom} ({dom_res[worst_vdd_dom]['peak']['max_macro_ir_mv']:.1f} mV)   •   "
        f"Worst Combined: {worst_tot_row['domain']} ({worst_tot_row['total_drop_peak_mv']:.1f} mV)\n"
        f"VSS Max Bounce ({len(vss_pad_pts)}-pad QFN-48): {vss_prim_max:.1f} mV (Budget 15 mV)   •   "
        f"Worst EM: {worst_em_dom} ({worst_em_val:.1f}%)   •   PASS: {ir_pass_cnt}/8 IR & {em_pass_cnt}/8 EM (<100% 110°C SKY130A)"
    )
    fig.text(0.50, 0.012, stats_txt, ha="center", va="bottom", fontsize=8.2, fontweight="bold", color="#0f172a",
             bbox=dict(boxstyle="round,pad=0.40", fc="#f1f5f9", ec="#64748b", lw=1.0))
    fig.suptitle(
        f"SKY130A QFN-48 5.0 Gb/s SerDes Test-Chip (`serdes_5g_testchip_pdk`, 1634×1259 µm) — Real-Geometry 2D FVM Static IR-Drop & DC EM Signoff",
        fontsize=12.0, fontweight="bold", y=0.975, color="#0f172a",
    )
    fig.subplots_adjust(left=0.055, right=0.985, top=0.915, bottom=0.115)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=240, facecolor="white")
    plt.close(fig)
    print(f"[ir_em_testchip] Saved {out_png} ({out_png.stat().st_size / 1024:.1f} KB)")


def main() -> None:
    t0 = time.time()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mag", type=Path, default=REPO / "results/layout/chip_top_5g_testchip_20261129/serdes_5g_testchip_pdk.mag")
    ap.add_argument("--out-dir", type=Path, default=REPO / "results/layout/chip_top_5g_testchip_20261129/ir_em")
    ap.add_argument("--fig", type=Path, default=None)
    ap.add_argument("--max-cell-um", type=float, default=12.0)
    args = ap.parse_args()
    args.fig = args.fig or (args.out_dir / "serdes_5g_testchip_ir_em.png")

    scale_um, rects, _, _ = ir2.parse_mag_geometry(args.mag)
    core_w, core_h, macros, decaps, pinout = tc.build_5g_testchip_floorplan_spec()

    # Exact core-ring anchor seeds for the 8 isolated power/ground domains
    seed_pts = {
        "VSS":      ("metal5", -14.0, 300.0),
        "VDD_HV33": ("metal5", -33.0, core_h - 110.0),
        "VDD_BIAS": ("metal5", -33.0, 300.0),
        "VDD_Q":    ("metal5", -33.0, 60.0),
        "VDD_A":    ("metal5", 460.0, core_h + 33.0),
        "VDD_D":    ("metal5", 760.0, core_h + 33.0),
        "VDD_RX":   ("metal5", core_w + 33.0, 132.0),
        "VDD_TX":   ("metal5", 520.0, -33.0),
    }
    seed_labels = {d: (lyr, x, y, (x - 1.5, y - 1.5, x + 1.5, y + 1.5)) for d, (lyr, x, y) in seed_pts.items()}
    dom_geom = ir2.extract_power_domains(rects, seed_labels)

    vdd_loads, vss_loads = build_5g_testchip_macro_loads(macros)
    source_boxes, vdd_pad_pts, vss_pad_pts = build_qfn48_source_boxes(macros, pinout)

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
                "domain": dom,
                "macro": mname,
                "port": md_pk["port"],
                "i_tt_ma": md_tt["i_ma"],
                "i_peak_ma": md_pk["i_ma"],
                "vdd_drop_tt_mv": md_tt["ir_drop_mv"],
                "vss_bounce_tt_mv": round(g_tt, 3),
                "total_drop_tt_mv": round(md_tt["ir_drop_mv"] + g_tt, 3),
                "vdd_drop_peak_mv": md_pk["ir_drop_mv"],
                "vss_bounce_peak_mv": round(g_pk, 3),
                "total_drop_peak_mv": round(md_pk["ir_drop_mv"] + g_pk, 3),
                "vdd_drop_peak_nom_r_mv": dom_res_nom_r[dom]["peak"]["macro_drops"][mp_key]["ir_drop_mv"],
            }
            macro_combined_table.append(row_m)
            if best_m_pk is None or row_m["total_drop_peak_mv"] > best_m_pk["total_drop_peak_mv"]:
                best_m_pk = row_m
        assert best_m_pk is not None
        meta = ir2.DOMAIN_META[dom]
        wm_em, wv_em = d_pk["worst_metal_em"]["em_pct"], d_pk["worst_via_em"]["em_max_cut_pct"]
        summary_rows.append({
            "domain": dom,
            "v_nom": meta["v_nom"],
            "i_tt_ma": d_tt["total_current_ma"],
            "i_peak_ma": d_pk["total_current_ma"],
            "worst_macro": best_m_pk["macro"],
            "vdd_drop_tt_mv": best_m_pk["vdd_drop_tt_mv"],
            "vss_bounce_tt_mv": best_m_pk["vss_bounce_tt_mv"],
            "total_drop_tt_mv": best_m_pk["total_drop_tt_mv"],
            "vdd_drop_peak_mv": best_m_pk["vdd_drop_peak_mv"],
            "vss_bounce_peak_mv": best_m_pk["vss_bounce_peak_mv"],
            "total_drop_peak_mv": best_m_pk["total_drop_peak_mv"],
            "vdd_budget_mv": meta["vdd_budget_mv"],
            "total_budget_mv": meta["total_budget_mv"],
            "vdd_ir_pass": bool(d_pk["max_macro_ir_mv"] <= meta["vdd_budget_mv"]),
            "total_ir_pass": bool(best_m_pk["total_drop_peak_mv"] <= meta["total_budget_mv"]),
            "worst_metal_em_pct": wm_em,
            "worst_via_em_pct": wv_em,
            "em_pass": bool(wm_em <= 100.0 and wv_em <= 100.0),
            "r_eff_mohm": round(1000.0 * best_m_pk["vdd_drop_peak_mv"] / max(d_pk["total_current_ma"], 1e-6), 1),
        })

    vss_pk = dom_res["VSS"]["peak"]
    vss_tt = dom_res["VSS"]["tt"]
    vss_ir_pass = bool(vss_pk["max_macro_ir_mv"] <= ir2.DOMAIN_META["VSS"]["total_budget_mv"])
    vss_em_pass = bool(vss_pk["worst_metal_em"]["em_pct"] <= 100.0 and vss_pk["worst_via_em"]["em_max_cut_pct"] <= 100.0)
    all_ir_pass = all(r["vdd_ir_pass"] and r["total_ir_pass"] for r in summary_rows) and vss_ir_pass
    all_em_pass = all(r["em_pass"] for r in summary_rows) and vss_em_pass

    tot_i_tt = vss_tt["total_current_ma"]
    tot_i_pk = vss_pk["total_current_ma"]
    tot_p_tt = round(sum(dom_res[d]["tt"]["total_current_ma"] * ir2.DOMAIN_META[d]["v_nom"] for d in ir2.VDD_DOMAINS if d != "VDD_Q"), 2)
    tot_p_pk = round(sum(dom_res[d]["peak"]["total_current_ma"] * ir2.DOMAIN_META[d]["v_peak"] for d in ir2.VDD_DOMAINS if d != "VDD_Q"), 2)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    plot_ir_em_testchip_report(core_w, core_h, macros, decaps, vdd_pad_pts, vss_pad_pts, dom_res, summary_rows, args.fig)

    out_json = {
        "cell": "serdes_5g_testchip_pdk",
        "package": "QFN-48",
        "mag_path": str(args.mag),
        "die_w_um": round(tc.DIE_X1 - tc.DIE_X0, 1),
        "die_h_um": round(tc.DIE_Y1 - tc.DIE_Y0, 1),
        "vdd_source_pad_count": len(vdd_pad_pts),
        "vss_source_pad_count": len(vss_pad_pts),
        "total_current_tt_ma": round(tot_i_tt, 3),
        "total_current_peak_ma": round(tot_i_pk, 3),
        "total_power_tt_mw": tot_p_tt,
        "total_power_peak_mw": tot_p_pk,
        "all_ir_pass": all_ir_pass,
        "all_em_pass": all_em_pass,
        "vss_summary": {
            "max_bounce_tt_mv": vss_tt["max_macro_ir_mv"],
            "max_bounce_peak_mv": vss_pk["max_macro_ir_mv"],
            "budget_mv": ir2.DOMAIN_META["VSS"]["total_budget_mv"],
            "ir_pass": vss_ir_pass,
            "worst_metal_em": vss_pk["worst_metal_em"],
            "worst_via_em": vss_pk["worst_via_em"],
            "em_pass": vss_em_pass,
        },
        "domain_summary": summary_rows,
        "macro_table": macro_combined_table,
        "elapsed_s": round(time.time() - t0, 2),
    }
    json_path = args.out_dir / "ir_em_summary.json"
    json_path.write_text(json.dumps(out_json, indent=2) + "\n")

    print(f"\n[ir_em_testchip] QFN-48 5G Test-Chip Static IR/EM ({len(vdd_pad_pts)} VDD + {len(vss_pad_pts)} VSS pads) | Elapsed {out_json['elapsed_s']}s")
    print(f"  Chip Load: {tot_i_tt:.2f} mA ({tot_p_tt:.1f} mW) TT | {tot_i_pk:.2f} mA ({tot_p_pk:.1f} mW) Peak")
    print(f"  Overall: IR_PASS={all_ir_pass} | EM_PASS={all_em_pass}")
    print(f"  {'Domain':10s} {'I_pk(mA)':>8s} {'VDD_pk':>8s} {'VSS_pk':>8s} {'Tot_pk':>8s} {'Bud':>6s} {'M_EM%':>7s} {'V_EM%':>7s} {'Status':>8s}")
    for r in summary_rows:
        st = "PASS" if (r["vdd_ir_pass"] and r["total_ir_pass"] and r["em_pass"]) else "FAIL"
        print(f"  {r['domain']:10s} {r['i_peak_ma']:8.2f} {r['vdd_drop_peak_mv']:8.2f} {r['vss_bounce_peak_mv']:8.2f} "
              f"{r['total_drop_peak_mv']:8.2f} {r['total_budget_mv']:6.1f} {r['worst_metal_em_pct']:7.1f} {r['worst_via_em_pct']:7.1f} {st:>8s}")
    print(f"  {'VSS':10s} {tot_i_pk:8.2f} {'-':>8s} {vss_pk['max_macro_ir_mv']:8.2f} {vss_pk['max_macro_ir_mv']:8.2f} "
          f"{ir2.DOMAIN_META['VSS']['total_budget_mv']:6.1f} {vss_pk['worst_metal_em']['em_pct']:7.1f} {vss_pk['worst_via_em']['em_max_cut_pct']:7.1f} "
          f"{'PASS' if (vss_ir_pass and vss_em_pass) else 'FAIL':>8s}")


if __name__ == "__main__":
    main()
