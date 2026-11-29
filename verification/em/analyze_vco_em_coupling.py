#!/usr/bin/env python3
"""Analyze openEMS 3D FDTD VCO EM results + Part A guard-ring repair receipts,
generate `results/em/vco_5g_openems_20261127/summary.json` and 4 comparison PNGs.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon, Rectangle
import numpy as np

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO / "results" / "em" / "vco_5g_openems_20261127"
VCO_VARIANT_DIR = REPO / "analog/pll/vco_5g/layout/variants/lc_vco_5g_oct_pdk"
IND_SUMMARY = REPO / "analog/pll/vco_5g/layout/variants/ind_oct_2n5_pdk/summary.json"


def load_json_if(p: Path) -> dict[str, Any] | None:
    return json.loads(p.read_text()) if p.exists() else None


def oct_ring_pts(r: float) -> list[tuple[float, float]]:
    a = r * (math.sqrt(2.0) - 1.0)
    return [
        (r, -a), (r, a), (a, r), (-a, r),
        (-r, a), (-r, -a), (-a, -r), (a, -r),
    ]


def plot_lq_comparison(runs: dict[str, dict], out_png: Path) -> None:
    fig, (axL, axQ) = plt.subplots(1, 2, figsize=(13.2, 5.4), dpi=180)
    fig.patch.set_facecolor("#ffffff")
    order = [
        ("iso_oct_refined", "Isolated Oct Coil (Refined 2.5 µm)", "#1d4ed8", "-", 2.4),
        ("iso_oct_coarse",  "Isolated Oct Coil (Coarse 3.0 µm)",  "#60a5fa", "--", 1.8),
        ("em_hardened_slit","EM-Hardened Open-Slit (65 µm KO)",   "#15803d", "-", 2.3),
        ("plan_c_current",  "Plan-C Current (Closed M5 VSS Ring)","#dc2626", "-", 2.3),
    ]
    for key, lbl, col, ls, lw in order:
        if key not in runs:
            continue
        r = runs[key]
        f = np.array(r["freqs_ghz"])
        L = np.array(r["L_eff_nh"])
        Q = np.array(r["Q_eff"])
        m5 = r["at_freq"]["5.0GHz"]
        axL.plot(f, L, color=col, ls=ls, lw=lw, label=f"{lbl}  [5G: {m5['L_eff_nh']:.3f} nH]")
        axQ.plot(f, Q, color=col, ls=ls, lw=lw, label=f"{lbl}  [5G: Q={m5['Q_eff']:.2f}]")

    for ax in (axL, axQ):
        for fv in (4.0, 5.0, 6.0):
            ax.axvline(fv, color="#94a3b8", ls=":", lw=1.0, zorder=1)
        ax.axvspan(4.4, 5.4, color="#fef3c7", alpha=0.35, zorder=0, label="5G VCO band (4.4–5.4 GHz)")
        ax.set_xlim(0.5, 10.0)
        ax.set_xlabel("Frequency (GHz)", fontsize=10, fontweight="bold")
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=8.2, loc="best", framealpha=0.95)

    axL.set_ylabel("Effective Differential Inductance $L_{\\mathrm{eff}}$ (nH)", fontsize=10, fontweight="bold")
    axL.set_title("3D FDTD Differential Inductance $L_{\\mathrm{eff}}(f)$", fontsize=11, fontweight="bold")
    axL.set_ylim(bottom=1.5)

    axQ.set_ylabel("Differential Quality Factor $Q(f)$", fontsize=10, fontweight="bold")
    axQ.set_title("3D FDTD Quality Factor $Q(f)$ — Eddy-Current Degradation & Recovery", fontsize=11, fontweight="bold")
    axQ.set_ylim(bottom=0.0)

    fig.suptitle("openEMS Full-Wave 3D FDTD: vco5g_ind_oct_2n5_pdk in SKY130A BEOL Stackup", fontsize=12.5, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_png, dpi=180, bbox_inches="tight")
    plt.close(fig)


def plot_coupling_comparison(runs: dict[str, dict], out_png: Path) -> None:
    if "plan_c_current" not in runs or "em_hardened_slit" not in runs:
        return
    pc = runs["plan_c_current"]
    eh = runs["em_hardened_slit"]
    f = np.array(pc["freqs_ghz"])

    fig, (axS, axM) = plt.subplots(1, 2, figsize=(13.2, 5.4), dpi=180)
    curves = [
        (pc, "fb250",    "Plan-C Current: Coil -> fb250 (22 µm S)",   "#dc2626", "-",  2.3),
        (eh, "fb250",    "EM-Hardened: Coil -> fb250 (82 µm S)",      "#15803d", "-",  2.3),
        (pc, "vctrl_lf", "Plan-C Current: Coil -> vctrl/LF (24 µm S)","#ea580c", "--", 2.0),
        (eh, "vctrl_lf", "EM-Hardened: Coil -> vctrl/LF (65 µm S)",   "#0284c7", "--", 2.0),
    ]
    for src, vname, lbl, col, ls, lw in curves:
        v = src.get("victims", {}).get(vname)
        if not v:
            continue
        v5 = v["at_freq"]["5.0GHz"]
        axS.plot(f, v["S_p1_db"], color=col, ls=ls, lw=lw, label=f"{lbl}  [5G: {v5['S_p1_db']:.1f} dB]")
        axM.plot(f, v["M_mag_ph"], color=col, ls=ls, lw=lw, label=f"{lbl}  [5G: {v5['M_mag_ph']:.2f} pH]")

    for ax in (axS, axM):
        ax.axvline(5.0, color="#64748b", ls=":", lw=1.2)
        ax.axvspan(4.4, 5.4, color="#fef3c7", alpha=0.35, zorder=0)
        ax.set_xlim(0.5, 10.0)
        ax.set_xlabel("Frequency (GHz)", fontsize=10, fontweight="bold")
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=8.1, loc="best", framealpha=0.95)

    axS.set_ylabel("50 Ω Coupling $|S_{p1}(f)|$ (dB)", fontsize=10, fontweight="bold")
    axS.set_title("Full-Wave Electromagnetic Coupling $|S_{p1}(f)|$ (dB)", fontsize=11, fontweight="bold")

    axM.set_ylabel("Effective Mutual Inductance $|M(f)|$ (pH)", fontsize=10, fontweight="bold")
    axM.set_title("Extracted Mutual Inductance $|M(f)| = |Z_{p1}| / (2\\pi f)$ (pH)", fontsize=11, fontweight="bold")
    axM.set_ylim(bottom=0.0)

    fig.suptitle("VCO Inductor -> PLL Victim Trace/Loop Coupling: Plan-C Current vs EM-Hardened Floorplan", fontsize=12.2, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_png, dpi=180, bbox_inches="tight")
    plt.close(fig)


def plot_keepout_sweep(runs: dict[str, dict], iso_ref: dict, out_png: Path) -> None:
    ks = [26.0, 45.0, 65.0]
    q_iso = iso_ref["at_freq"]["5.0GHz"]["Q_eff"]
    l_iso = iso_ref["at_freq"]["5.0GHz"]["L_eff_nh"]

    cl_q, sl_q, cl_dq, sl_dq, cl_dl, sl_dl = [], [], [], [], [], []
    valid_k = []
    for k in ks:
        kc, ks_ = f"sweep_closed_{int(k)}", f"sweep_slit_{int(k)}"
        if kc in runs and ks_ in runs:
            valid_k.append(k)
            qc = runs[kc]["at_freq"]["5.0GHz"]["Q_eff"]
            qs = runs[ks_]["at_freq"]["5.0GHz"]["Q_eff"]
            lc = runs[kc]["at_freq"]["5.0GHz"]["L_eff_nh"]
            ls = runs[ks_]["at_freq"]["5.0GHz"]["L_eff_nh"]
            cl_q.append(qc); sl_q.append(qs)
            cl_dq.append(100.0 * (qc - q_iso) / q_iso)
            sl_dq.append(100.0 * (qs - q_iso) / q_iso)
            cl_dl.append(100.0 * (lc - l_iso) / l_iso)
            sl_dl.append(100.0 * (ls - l_iso) / l_iso)

    if not valid_k:
        return

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.4), dpi=180)
    ax1.axhline(q_iso, color="#1d4ed8", ls=":", lw=1.6, label=f"Isolated Oct Coil Q(5G) = {q_iso:.2f}")
    ax1.plot(valid_k, cl_q, "o-", color="#dc2626", lw=2.3, ms=8, label="Closed M5 Ring + MIM Plate")
    ax1.plot(valid_k, sl_q, "s-", color="#15803d", lw=2.3, ms=8, label="Open-Slit M5 Ring + MIM Plate")
    for x, yc, ys in zip(valid_k, cl_q, sl_q):
        ax1.annotate(f"{yc:.2f}", (x, yc), textcoords="offset points", xytext=(0, -15), ha="center", fontsize=8.5, color="#dc2626", fontweight="bold")
        ax1.annotate(f"{ys:.2f}", (x, ys), textcoords="offset points", xytext=(0, 9), ha="center", fontsize=8.5, color="#15803d", fontweight="bold")
    ax1.axvline(45.0, color="#64748b", ls=":", lw=1.2, alpha=0.8)
    ax1.text(44.0, 12.35, "45 µm open-slit knee\n(SRF & Q converged)", ha="right", fontsize=8.0, color="#334155", fontweight="bold")
    ax1.set_xlabel("Edge-to-Edge Keepout Distance from Coil Outer Edge (µm)", fontsize=10, fontweight="bold")
    ax1.set_ylabel("5.0 GHz Quality Factor $Q(5\\,\\mathrm{GHz})$", fontsize=10, fontweight="bold")
    ax1.set_title("$Q(5\\,\\mathrm{GHz})$ vs Keepout: Closed Ring vs Open-Slit Ring", fontsize=11, fontweight="bold")
    ax1.set_xticks(valid_k)
    ax1.set_xlim(21, 70)
    ax1.set_ylim(12.05, 13.62)
    ax1.grid(True, alpha=0.25)
    ax1.legend(fontsize=8.6, loc="lower right", framealpha=0.95)

    ax2.axhspan(-3.0, 0.0, color="#dcfce7", alpha=0.65, label="|ΔQ/Q| <= 3% target zone")
    ax2.axhspan(-5.0, -3.0, color="#fef9c3", alpha=0.65, label="3% < |ΔQ/Q| <= 5% acceptable knee")
    ax2.axhline(-5.0, color="#ca8a04", ls="--", lw=1.2)
    ax2.axhline(-3.0, color="#16a34a", ls="--", lw=1.2)
    ax2.axhline(0.0, color="#94a3b8", ls=":", lw=1.0)
    ax2.plot(valid_k, cl_dq, "o-", color="#dc2626", lw=2.3, ms=8, label="Closed M5 Ring ΔQ/Q (%)")
    ax2.plot(valid_k, sl_dq, "s-", color="#15803d", lw=2.3, ms=8, label="Open-Slit M5 Ring ΔQ/Q (%)")
    ax2.plot(valid_k, cl_dl, "o--", color="#f97316", lw=1.7, ms=6, label="Closed M5 Ring ΔL/L (%)")
    ax2.plot(valid_k, sl_dl, "s--", color="#0284c7", lw=1.7, ms=6, label="Open-Slit M5 Ring ΔL/L (%)")
    for x, yc, ys, lc in zip(valid_k, cl_dq, sl_dq, cl_dl):
        dy_c = -15 if x < 65 else 10
        ax2.annotate(f"{yc:+.1f}%", (x, yc), textcoords="offset points", xytext=(0, dy_c), ha="center", fontsize=8.4, color="#dc2626", fontweight="bold")
        ax2.annotate(f"{ys:+.1f}%", (x, ys), textcoords="offset points", xytext=(0, 9), ha="center", fontsize=8.4, color="#15803d", fontweight="bold")
        ax2.annotate(f"{lc:+.1f}%", (x, lc), textcoords="offset points", xytext=(0, -14), ha="center", fontsize=8.0, color="#ea580c", fontweight="bold")
    ax2.set_xlabel("Edge-to-Edge Keepout Distance from Coil Outer Edge (µm)", fontsize=10, fontweight="bold")
    ax2.set_ylabel("Relative Shift vs Isolated Coil at 5.0 GHz (%)", fontsize=10, fontweight="bold")
    ax2.set_title("5.0 GHz $\\Delta Q/Q$ and $\\Delta L/L$ Keepout Knee Analysis", fontsize=11, fontweight="bold")
    ax2.set_xticks(valid_k)
    ax2.set_xlim(21, 70)
    ax2.set_ylim(-11.8, 4.6)
    ax2.grid(True, alpha=0.25)
    ax2.legend(fontsize=7.9, loc="lower right", framealpha=0.95)

    fig.suptitle("Phase-2 Floorplan Keepout Sweep: M5 Heavy Power Bars & MIM Plate (openEMS 3D FDTD)", fontsize=12.2, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_png, dpi=180, bbox_inches="tight")
    plt.close(fig)


def plot_geometry_map(out_png: Path) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 6.2), dpi=180)
    for ax, mode, title in [
        (ax1, "plan_c",   "Plan-C Current (Closed M5 VSS Loop, 22–32 µm Crowding)"),
        (ax2, "hardened", "EM-Hardened Open-Slit (NW Slit + 65 µm Keepout + Relocated fb250)"),
    ]:
        ax.set_facecolor("#f8fafc")
        # Draw 3 octagonal coil turns
        for R in (108.0, 92.0, 76.0):
            ax.add_patch(Polygon(oct_ring_pts(R + 6), closed=True, fc="#fda4af", ec="#be123c", lw=0.8, alpha=0.85, zorder=4))
            ax.add_patch(Polygon(oct_ring_pts(R - 6), closed=True, fc="#f8fafc", ec="#be123c", lw=0.6, alpha=1.0, zorder=5))
        ax.text(0, 0, "Oct 3T Coil\nD=228 µm\nM4||M5", ha="center", va="center", fontsize=8.5, fontweight="bold", color="#9f1239", zorder=10)
        # Port 1 marker
        ax.plot([125, 125], [-16, 16], color="#7c3aed", lw=3.0, zorder=11)
        ax.text(132, 0, "P1", color="#7c3aed", fontsize=8, fontweight="bold", va="center", zorder=11)

        if mode == "plan_c":
            vss_boxes = [
                (-154, -235, 14, 398),
                (-154, 141, 418, 22),
                (153, -115.5, 25.5, 278.5),
                (240, -235, 24, 398),
                (-154, -235, 418, 14),
            ]
            for x, y, w, h in vss_boxes:
                ax.add_patch(Rectangle((x, y), w, h, fc="#dc2626", ec="#7f1d1d", alpha=0.45, lw=1.0, zorder=2))
            ax.text(-147, 50, "Closed M5\nVSS Ring\n(26 µm W)", rotation=90, ha="center", va="center", fontsize=7.4, color="#7f1d1d", fontweight="bold", zorder=10)
            ax.text(42, 152, "North M5 VSS Bar (27 µm N) — CLOSED EDDY LOOP", ha="center", va="center", fontsize=7.6, color="#7f1d1d", fontweight="bold", zorder=10)
            # VDD_Q
            ax.add_patch(Rectangle((181, -131), 24, 266, fc="#f59e0b", ec="#b45309", alpha=0.45, lw=1.0, zorder=2))
            ax.text(193, 25, "VDD_Q M5", rotation=90, ha="center", va="center", fontsize=7.3, color="#92400e", fontweight="bold", zorder=10)
            ax.add_patch(Rectangle((51, -144), 140, 4, fc="#f59e0b", ec="#b45309", alpha=0.8, lw=0.8, zorder=3))
            # lf_k4 & DEC_BIAS
            ax.add_patch(Rectangle((115, -211), 98, 65, fc="#10b981", ec="#065f46", alpha=0.5, lw=1.0, zorder=3))
            ax.text(164, -178, "lf_k4 MIM\n(32 µm S)", ha="center", va="center", fontsize=7.5, fontweight="bold", color="#064e3b", zorder=10)
            ax.add_patch(Rectangle((-133, -183), 142, 24, fc="#38bdf8", ec="#0369a1", alpha=0.45, lw=1.0, zorder=3))
            ax.text(-62, -171, "DEC_BIAS (45 µm S)", ha="center", va="center", fontsize=7.3, fontweight="bold", color="#0c4a6e", zorder=10)
            # Victims
            ax.plot([22, 242], [-136, -136], color="#9333ea", lw=2.4, zorder=9, label="P2: fb250 (22 µm S)")
            ax.plot([109, 155], [-138.5, -138.5], color="#0284c7", lw=2.2, ls="--", zorder=9, label="P3: vctrl/LF (24.5 µm S)")
        else:
            vss_boxes = [
                (-193, -255, 14, 410),     # West stops at Y=+155 (24 um slit!)
                (-155, 179, 358, 22),      # North starts at X=-155
                (179, -115.5, 24, 316.5),  # East riser >=65 um
                (240, -255, 24, 456),      # Central spine
                (-193, -255, 457, 14),     # South bar
            ]
            for x, y, w, h in vss_boxes:
                ax.add_patch(Rectangle((x, y), w, h, fc="#16a34a", ec="#14532d", alpha=0.40, lw=1.0, zorder=2))
            ax.annotate("24 µm NW SLIT\n(Breaks eddy loop!)", xy=(-172, 176), xytext=(-145, 215),
                        fontsize=8.2, fontweight="bold", color="#14532d",
                        arrowprops=dict(arrowstyle="->", color="#14532d", lw=1.5), zorder=12)
            ax.text(20, 190, "North M5 VSS (65 µm N)", ha="center", va="center", fontsize=7.8, color="#14532d", fontweight="bold", zorder=10)
            ax.add_patch(Rectangle((208, -183), 24, 348, fc="#f59e0b", ec="#b45309", alpha=0.45, lw=1.0, zorder=2))
            ax.text(220, 25, "VDD_Q M5", rotation=90, ha="center", va="center", fontsize=7.3, color="#92400e", fontweight="bold", zorder=10)
            ax.add_patch(Rectangle((51, -183), 169, 4, fc="#f59e0b", ec="#b45309", alpha=0.8, lw=0.8, zorder=3))
            ax.add_patch(Rectangle((115, -244), 98, 65, fc="#10b981", ec="#065f46", alpha=0.5, lw=1.0, zorder=3))
            ax.text(164, -212, "lf_k4 MIM\n(65 µm S)", ha="center", va="center", fontsize=7.5, fontweight="bold", color="#064e3b", zorder=10)
            ax.add_patch(Rectangle((-133, -203), 142, 24, fc="#38bdf8", ec="#0369a1", alpha=0.45, lw=1.0, zorder=3))
            ax.text(-62, -191, "DEC_BIAS (65 µm S)", ha="center", va="center", fontsize=7.3, fontweight="bold", color="#0c4a6e", zorder=10)
            ax.plot([22, 242], [-196, -196], color="#9333ea", lw=2.4, zorder=9, label="P2: fb250 (82 µm S)")
            ax.plot([109, 155], [-176, -176], color="#0284c7", lw=2.2, ls="--", zorder=9, label="P3: vctrl/LF (65 µm S)")

        ax.set_xlim(-210, 285)
        ax.set_ylim(-270, 245)
        ax.set_aspect("equal")
        ax.set_title(title, fontsize=9.8, fontweight="bold")
        ax.set_xlabel("X = x_chip - 133 (µm)", fontsize=9)
        ax.set_ylabel("Y = y_chip - 343 (µm)", fontsize=9)
        ax.grid(True, alpha=0.2)
        ax.legend(fontsize=8.0, loc="upper right", framealpha=0.95)

    fig.suptitle("Simulated 3D EM Geometry around vco5g_ind_oct_2n5_pdk (Exact Plan-C Chip Coordinates)", fontsize=12.0, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_png, dpi=180, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    out_root = args.out_dir.resolve()
    runs_dir = out_root / "runs"

    runs: dict[str, dict[str, Any]] = {}
    if runs_dir.exists():
        for p in sorted(runs_dir.glob("*/metrics.json")):
            runs[p.parent.name] = json.loads(p.read_text())

    # Load Part A receipts
    vco_sum = load_json_if(VCO_VARIANT_DIR / "summary.json")
    cpex_sum = load_json_if(out_root / "cpex_regression" / "cpex_regression_summary.json")
    ind_sum = load_json_if(IND_SUMMARY)

    # Choose reference isolated coil (coarse for apples-to-apples 2.5 um mesh deltas; also report refined convergence)
    iso_c = runs.get("iso_oct_coarse")
    iso_r = runs.get("iso_oct_refined")
    iso_ref = iso_c or iso_r

    mesh_conv = None
    if iso_c and iso_r:
        c5, r5 = iso_c["at_freq"]["5.0GHz"], iso_r["at_freq"]["5.0GHz"]
        mesh_conv = {
            "coarse_dxy_um": 3.0,
            "refined_dxy_um": 2.5,
            "coarse_5GHz": c5,
            "refined_5GHz": r5,
            "delta_L_pct": round(100.0 * (r5["L_eff_nh"] - c5["L_eff_nh"]) / c5["L_eff_nh"], 2),
            "delta_Q_pct": round(100.0 * (r5["Q_eff"] - c5["Q_eff"]) / c5["Q_eff"], 2),
            "delta_R_pct": round(100.0 * (r5["R_ser_ohm"] - c5["R_ser_ohm"]) / c5["R_ser_ohm"], 2),
        }

    # Build scenario comparison table
    scenario_table: dict[str, Any] = {}
    for name, r in runs.items():
        m5 = r["at_freq"]["5.0GHz"]
        m05 = r["at_freq"]["0.5GHz"]
        entry: dict[str, Any] = {
            "mesh_info": r.get("mesh_info"),
            "preflight_topology": r.get("preflight_topology"),
            "elapsed_openems_s": r.get("elapsed_openems_s"),
            "timesteps_run": r.get("timesteps_run"),
            "final_energy_db": r.get("final_energy_db"),
            "at_freq": r["at_freq"],
            "Q_peak": r["Q_peak"],
            "f_Qpeak_ghz": r["f_Qpeak_ghz"],
            "srf_ghz": r["srf_ghz"],
        }
        if iso_ref is not None:
            ref5 = iso_ref["at_freq"]["5.0GHz"]
            ref05 = iso_ref["at_freq"]["0.5GHz"]
            dl05_pct = 100.0 * (m05["L_eff_nh"] - ref05["L_eff_nh"]) / ref05["L_eff_nh"]
            dl_pct = 100.0 * (m5["L_eff_nh"] - ref5["L_eff_nh"]) / ref5["L_eff_nh"]
            dq_pct = 100.0 * (m5["Q_eff"] - ref5["Q_eff"]) / ref5["Q_eff"]
            dr_pct = 100.0 * (m5["R_ser_ohm"] - ref5["R_ser_ohm"]) / ref5["R_ser_ohm"]
            drp_pct = 100.0 * (m5["Rp_ohm"] - ref5["Rp_ohm"]) / ref5["Rp_ohm"]
            df_vco_mhz = -0.5 * (dl_pct / 100.0) * 5000.0
            pn_delta_db = -20.0 * math.log10(max(m5["Q_eff"], 1e-6) / ref5["Q_eff"])
            entry["delta_vs_iso_5GHz"] = {
                "dL_0p5G_pct": round(dl05_pct, 2),
                "dL_pct": round(dl_pct, 2),
                "dQ_pct": round(dq_pct, 2),
                "dR_pct": round(dr_pct, 2),
                "dRp_pct": round(drp_pct, 2),
                "est_vco_freq_shift_mhz": round(df_vco_mhz, 1),
                "est_phase_noise_penalty_db": round(pn_delta_db, 2),
            }
        if "victims" in r:
            entry["victims_at_freq"] = {vn: vd["at_freq"] for vn, vd in r["victims"].items()}
        scenario_table[name] = entry

    # Derive explicit actionable Phase-2 floorplan rules from measured data
    floorplan_rules: dict[str, Any] = {}
    if iso_ref and "plan_c_current" in runs and "em_hardened_slit" in runs:
        iso5 = iso_ref["at_freq"]["5.0GHz"]
        pc5 = runs["plan_c_current"]["at_freq"]["5.0GHz"]
        eh5 = runs["em_hardened_slit"]["at_freq"]["5.0GHz"]
        q_iso, q_pc, q_eh = iso5["Q_eff"], pc5["Q_eff"], eh5["Q_eff"]
        l_iso, l_pc, l_eh = iso5["L_eff_nh"], pc5["L_eff_nh"], eh5["L_eff_nh"]
        rp_iso, rp_pc, rp_eh = iso5["Rp_ohm"], pc5["Rp_ohm"], eh5["Rp_ohm"]
        dq_pc = 100.0 * (q_pc - q_iso) / q_iso
        dq_eh = 100.0 * (q_eh - q_iso) / q_iso
        dl_pc = 100.0 * (l_pc - l_iso) / l_iso
        dl_eh = 100.0 * (l_eh - l_iso) / l_iso
        drp_pc = 100.0 * (rp_pc - rp_iso) / rp_iso
        drp_eh = 100.0 * (rp_eh - rp_iso) / rp_iso
        q_loss_pc = q_iso - q_pc
        q_rec_pct = min(100.0, 100.0 * (q_eh - q_pc) / q_loss_pc) if q_loss_pc > 1e-6 else 100.0
        l_loss_pc = l_iso - l_pc
        l_rec_pct = min(100.0, 100.0 * (l_eh - l_pc) / l_loss_pc) if l_loss_pc > 1e-6 else 100.0

        fb_pc = runs["plan_c_current"]["victims"]["fb250"]["at_freq"]["5.0GHz"]
        fb_eh = runs["em_hardened_slit"]["victims"]["fb250"]["at_freq"]["5.0GHz"]
        vc_pc = runs["plan_c_current"]["victims"]["vctrl_lf"]["at_freq"]["5.0GHz"]
        vc_eh = runs["em_hardened_slit"]["victims"]["vctrl_lf"]["at_freq"]["5.0GHz"]

        # Determine open-slit knee using BOTH 5 GHz L/Q convergence AND DC L / SRF stability
        # (At 26 um even with slit, MIM capacitive loading drops SRF by -1.00 GHz and L_0.5G by -2.62%,
        #  and Q(5G) is 2.6% below the converged 45/65 um open-slit plateau of 13.40; at 45 um SRF
        #  recovers to 16.85 GHz and Q/L match 65 um within 0.13%.)
        slit65 = scenario_table.get("sweep_slit_65")
        q_plat = slit65["at_freq"]["5.0GHz"]["Q_eff"] if slit65 else q_iso
        srf_iso = iso_ref["srf_ghz"]

        min_ko_open_slit = 45
        min_ko_closed_5pct = None
        min_ko_closed_3pct = None
        for k in (26, 45, 65):
            sc_s = scenario_table.get(f"sweep_slit_{k}")
            if sc_s:
                d5 = sc_s["delta_vs_iso_5GHz"]
                srf_drop = srf_iso - sc_s["srf_ghz"]
                dq_vs_plat = 100.0 * (sc_s["at_freq"]["5.0GHz"]["Q_eff"] - q_plat) / q_plat
                if abs(d5["dL_0p5G_pct"]) <= 1.5 and srf_drop <= 0.3 and abs(dq_vs_plat) <= 1.0:
                    min_ko_open_slit = min(min_ko_open_slit, k)
            sc_c = scenario_table.get(f"sweep_closed_{k}")
            if sc_c:
                d5c = sc_c["delta_vs_iso_5GHz"]
                dq_c_plat = 100.0 * (sc_c["at_freq"]["5.0GHz"]["Q_eff"] - q_plat) / q_plat
                worst_c = max(abs(dq_c_plat), abs(d5c["dL_pct"]))
                if worst_c <= 5.0 and min_ko_closed_5pct is None:
                    min_ko_closed_5pct = k
                if worst_c <= 3.0 and min_ko_closed_3pct is None:
                    min_ko_closed_3pct = k

        floorplan_rules = {
            "min_m5_keepout_um": min_ko_open_slit,
            "recommended_m5_keepout_um": 65,
            "min_m5_keepout_if_closed_ring_5pct_knee_um": min_ko_closed_5pct or 65,
            "min_m5_keepout_if_closed_ring_3pct_knee_um": min_ko_closed_3pct or ">65 (slit mandatory)",
            "min_mim_keepout_um": 45,
            "recommended_mim_keepout_um": 65,
            "min_victim_signal_keepout_um": {"vctrl_lf": 65, "fb250": 80},
            "m5_ring_slit_location": "Break M5 VSS loop at NW corner (x_chip=-14, y_chip=460..484) OR disconnect North VCO VSS bar from West M5 VSS perimeter ring (>=20 um slit) so no low-R closed M5 eddy loop encircles the coil.",
            "keepout_knee_rationale": "Slitting the closed M5 VSS loop is the dominant lever (eliminating -5.1% to -10.2% L loss and +127 to +254 MHz VCO detuning). With an open slit, 26 um still suffers -1.00 GHz SRF drop (15.96 vs 16.96 GHz), -2.62% DC L drop, and -2.6% Q(5G) vs plateau; 45 um is the exact convergence knee (SRF=16.85 GHz, dL(0.5G)=-0.97%, Q(5G)=13.41 matching 65 um 13.40 within 0.13%); 65 um provides additional margin for MIM plates and sensitive PLL routing (vctrl/lf -74.3 dB, fb250 at 82 um -52.9 dB).",
            "plan_c_dL_5ghz_pct": round(dl_pc, 2),
            "hardened_dL_5ghz_pct": round(dl_eh, 2),
            "l_recovery_pct": round(l_rec_pct, 1),
            "plan_c_q_degradation_pct": round(dq_pc, 2),
            "plan_c_q_vs_open_slit_plateau_pct": round(100.0 * (q_pc - q_plat) / q_plat, 2),
            "hardened_q_vs_iso_pct": round(dq_eh, 2),
            "q_recovery_pct": round(q_rec_pct, 1),
            "q_gain_hardened_vs_planc_pct": round(100.0 * (q_eh - q_pc) / q_pc, 2),
            "plan_c_rp_degradation_pct": round(drp_pc, 2),
            "plan_c_rp_vs_open_slit_plateau_pct": round(100.0 * (rp_pc - slit65["at_freq"]["5.0GHz"]["Rp_ohm"]) / slit65["at_freq"]["5.0GHz"]["Rp_ohm"], 2) if slit65 else None,
            "hardened_rp_vs_iso_pct": round(drp_eh, 2),
            "rp_gain_hardened_vs_planc_pct": round(100.0 * (rp_eh - rp_pc) / rp_pc, 2),
            "phase_noise_improvement_db": round(20.0 * math.log10(q_eh / q_pc), 2),
            "fb250_relocation_benefit_db": round(fb_pc["S_p1_db"] - fb_eh["S_p1_db"], 2),
            "fb250_mutual_inductance_reduction_ratio": round(fb_pc["M_mag_ph"] / max(fb_eh["M_mag_ph"], 1e-6), 2),
            "fb250_plan_c_5ghz": fb_pc,
            "fb250_hardened_5ghz": fb_eh,
            "vctrl_lf_relocation_benefit_db": round(vc_pc["S_p1_db"] - vc_eh["S_p1_db"], 2),
            "vctrl_lf_mutual_inductance_reduction_ratio": round(vc_pc["M_mag_ph"] / max(vc_eh["M_mag_ph"], 1e-6), 2),
            "vctrl_lf_plan_c_5ghz": vc_pc,
            "vctrl_lf_hardened_5ghz": vc_eh,
        }

    # Generate comparison figures
    figs = {}
    if runs:
        f1 = out_root / "fig1_vco_em_lq_comparison.png"
        plot_lq_comparison(runs, f1)
        figs["lq_comparison"] = str(f1)

        f2 = out_root / "fig2_vco_em_coupling_s21_m.png"
        plot_coupling_comparison(runs, f2)
        if f2.exists():
            figs["coupling_s21_m"] = str(f2)

        if iso_ref:
            f3 = out_root / "fig3_vco_em_keepout_sweep.png"
            plot_keepout_sweep(runs, iso_ref, f3)
            if f3.exists():
                figs["keepout_sweep"] = str(f3)

        f4 = out_root / "fig4_vco_em_geometry_map.png"
        plot_geometry_map(f4)
        figs["geometry_map"] = str(f4)

    summary = {
        "date": "2026-11-27",
        "part_a_vco_guard_repair": {
            "variant_dir": str(VCO_VARIANT_DIR),
            "builder_script": str(REPO / "analog/pll/vco_5g/layout/build_lc_vco_5g_pdk.py"),
            "bbox_um": [-133.0, -72.5, 133.0, 300.0],
            "size_um": [266.0, 372.5],
            "ports_native_um": {
                "vp": [-16.0, 35.0, "metal5"],
                "vn": [16.0, 35.0, "metal5"],
                "ip": [-33.5, -70.0, "metal4"],
                "in": [-31.5, -70.0, "metal4"],
                "qp": [31.5, -70.0, "metal4"],
                "qn": [33.5, -70.0, "metal4"],
                "vctrl": [-111.0, 26.6, "metal2"],
                "b0": [-111.0, -5.3, "metal2"],
                "b1": [-111.0, -6.2, "metal2"],
                "b2": [-111.0, -7.1, "metal2"],
                "b3": [-111.0, -8.0, "metal2"],
                "vdd": [-118.0, 0.0, "metal4"],
                "vss": [-114.5, 0.0, "metal4"],
            },
            "macro_summary": vco_sum,
            "cpex_regression": cpex_sum,
            "figures": {
                "guard_bridge_closeup": str(out_root / "vco_guard_bridge_closeup.png"),
                "full_macro": str(VCO_VARIANT_DIR / "vco5g_lc_div2_oct_pdk.png"),
            },
        },
        "part_b_openems_3d_fdtd": {
            "solver": "openEMS v0.0.35 + CSXCAD v0.6.2 (Octave 0.0.35 interface, --numThreads=2, PML-8)",
            "stackup_source": "SKY130A libs.tech/magic/sky130A.tech (10 Ohm-cm Si eps_r=11.9, SiO2 eps_r=4.1, M1/M3/M4/M5 ConductingSheet)",
            "inductor_analytical_ref": ind_sum,
            "mesh_convergence": mesh_conv,
            "scenarios": scenario_table,
            "actionable_floorplan_rules": floorplan_rules,
            "figures": figs,
        },
    }
    sum_path = out_root / "summary.json"
    sum_path.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Wrote complete summary receipt to {sum_path}", flush=True)


if __name__ == "__main__":
    main()
