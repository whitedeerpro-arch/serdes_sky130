#!/usr/bin/env python3
"""Generate 4-Panel 5.0 Gb/s HS I/O, ESD & T-Coil Pareto Figure and Unified Signoff Summary JSON."""
from __future__ import annotations

import json
import time
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

REPO = Path(__file__).resolve().parents[4]
EM_JSON = REPO / "results" / "em" / "hs_io_tcoil_20261129" / "summary.json"
SPICE_JSON = REPO / "results" / "analog" / "io" / "hs_io_5g_20261129" / "stage2_spice_summary.json"
LAYOUT_JSON = REPO / "results" / "analog" / "io" / "hs_io_5g_20261129" / "layout_signoff" / "layout_summary.json"
OUT_JSON = REPO / "results" / "analog" / "io" / "hs_io_5g_20261129" / "summary.json"
OUT_PNG = REPO / "results" / "preview_20261127" / "images" / "hs_io_5g_pareto_20261129.png"


def main() -> None:
    em = json.loads(EM_JSON.read_text())
    sp = json.loads(SPICE_JSON.read_text())
    lo = json.loads(LAYOUT_JSON.read_text())

    fig, axes = plt.subplots(2, 2, figsize=(16.5, 11.2), facecolor="white")
    fig.subplots_adjust(hspace=0.34, wspace=0.28)

    # ------------------------------------------------------------------
    # Panel A: 3D openEMS M5/M4 Bridged T-Coil Pareto + EM vs SPICE Fit
    # ------------------------------------------------------------------
    ax = axes[0, 0]
    ax.set_facecolor("white")
    colors_em = {
        "tcoil_44": "#0284c7", "tcoil_50": "#0ea5e9",
        "tcoil_52_m43": "#059669", "tcoil_52_m43_refined": "#111827", "tcoil_56": "#7c3aed",
    }
    labels_em = {
        "tcoil_44": "44×44 µm M5/M4 (2.0µm)",
        "tcoil_50": "50×50 µm M5/M4 (2.0µm)",
        "tcoil_52_m43": "52×52 µm M5/(M4||M3) (2.0µm)",
        "tcoil_52_m43_refined": "52×52 µm Winner Ref (1.0µm)",
        "tcoil_56": "56×56 µm M5/M4 (2.0µm)",
    }
    ax2 = ax.twinx()
    for sc in ("tcoil_44", "tcoil_50", "tcoil_52_m43", "tcoil_52_m43_refined", "tcoil_56"):
        if sc not in em["scenarios"]:
            continue
        d = em["scenarios"][sc]
        f = np.asarray(d["freqs_ghz"])
        lt = np.asarray(d["Ltot_nh"])
        qt = np.asarray(d["Qtot"])
        ls = "--" if "refined" in sc else "-"
        lw = 2.4 if sc == em["winner"] else 1.6
        ax.plot(f, lt, color=colors_em[sc], ls=ls, lw=lw, label=f"{labels_em[sc]}: Ltot={d['at_freq']['2.5GHz']['Ltot_nh']:.2f}nH, k={d['at_freq']['2.5GHz']['k']:.2f}")
        ax2.plot(f, qt, color=colors_em[sc], ls=":", lw=1.3, alpha=0.75)

    ax.axvline(2.5, color="#dc2626", ls="--", lw=1.0, alpha=0.6)
    ax.axvline(5.0, color="#ea580c", ls="--", lw=1.0, alpha=0.6)
    ax.set_xlim(0.5, 10.0)
    ax.set_ylim(0.35, 1.25)
    ax2.set_ylim(0.0, 14.0)
    ax.set_xlabel("Frequency (GHz)", fontsize=10)
    ax.set_ylabel("Total Inductance L_tot = La + Lb + 2M (nH)", fontsize=10, color="#111827")
    ax2.set_ylabel("Effective Quality Factor Q_tot (dotted)", fontsize=9.5, color="#4b5563")
    conv = em.get("mesh_convergence", {})
    ax.set_title(
        f"(A) 3D openEMS Stacked M5/M4 T-Coil Pareto\n"
        f"2× Mesh Conv: ΔL={conv.get('dLtot_2p5g_pct', 0):.2f}%, ΔQ={conv.get('dQtot_2p5g_pct', 0):.2f}% | "
        f"EM-SPICE |ΔS21|≤{em['scenarios'][em['winner']]['lumped_spice_fit']['max_S21_err_0p5_10g_db']:.2f} dB",
        fontsize=9.8, fontweight="bold",
    )
    ax.grid(True, alpha=0.35)
    ax.legend(fontsize=7.6, loc="upper left", frameon=True, framealpha=0.92)

    # ------------------------------------------------------------------
    # Panel B: AC Return Loss S11 & Insertion Loss S21 (0.1..10 GHz)
    # ------------------------------------------------------------------
    ax = axes[0, 1]
    ax.set_facecolor("white")
    f_ac = np.asarray(sp["ac_pareto"]["freqs_ghz"])
    tt = sp["ac_pareto"]["corners"]["tt"]
    ss = sp["ac_pareto"]["corners"]["ss"]
    ff = sp["ac_pareto"]["corners"]["ff"]

    ax.plot(f_ac, tt["gpio_baseline"]["S11_curve_db"], color="#9ca3af", ls="--", lw=1.8,
            label=f"Std GPIO (~2.5pF): S11(2.5G)={tt['gpio_baseline']['S11_2p5g_db']:.1f} dB")
    ax.plot(f_ac, tt["custom_1kV_no_tcoil"]["S11_curve_db"], color="#f59e0b", ls="-.", lw=1.7,
            label=f"60µm Pad + 1kV ESD (no T-coil): {tt['custom_1kV_no_tcoil']['S11_2p5g_db']:.1f} dB")
    ax.plot(f_ac, tt["custom_2kV_no_tcoil"]["S11_curve_db"], color="#ef4444", ls="-.", lw=1.8,
            label=f"60µm Pad + 2kV ESD (no T-coil): {tt['custom_2kV_no_tcoil']['S11_2p5g_db']:.1f} dB")
    ax.plot(f_ac, tt["custom_2kV_with_tcoil"]["S11_curve_db"], color="#059669", ls="-", lw=2.5,
            label=f"2kV + openEMS T-Coil (TT): {tt['custom_2kV_with_tcoil']['S11_2p5g_db']:.1f} / {tt['custom_2kV_with_tcoil']['S11_5p0g_db']:.1f} dB")
    # Shaded PVT + R_term +-15% envelope for die-level T-coil
    s11_env = np.vstack([
        tt["custom_2kV_with_tcoil"]["S11_curve_db"],
        ss["custom_2kV_with_tcoil"]["S11_curve_db"],
        ff["custom_2kV_with_tcoil"]["S11_curve_db"],
        tt["tcoil_rterm_m15pct"]["S11_curve_db"],
        tt["tcoil_rterm_p15pct"]["S11_curve_db"],
    ])
    ax.fill_between(f_ac, np.min(s11_env, axis=0), np.max(s11_env, axis=0), color="#10b981", alpha=0.18,
                    label="PVT (TT/SS/FF) + R_term ±15% envelope")
    ax.plot(f_ac, tt["tcoil_qfn_wb_0p8nh"]["S11_curve_db"], color="#2563eb", ls=":", lw=1.7,
            label=f"+0.8 nH QFN wirebond: {tt['tcoil_qfn_wb_0p8nh']['S11_2p5g_db']:.1f} / {tt['tcoil_qfn_wb_0p8nh']['S11_5p0g_db']:.1f} dB")
    ax.plot(f_ac, tt["tcoil_qfn_wb_1p2nh"]["S11_curve_db"], color="#7c3aed", ls=":", lw=1.6,
            label=f"+1.2 nH QFN wirebond: {tt['tcoil_qfn_wb_1p2nh']['S11_2p5g_db']:.1f} / {tt['tcoil_qfn_wb_1p2nh']['S11_5p0g_db']:.1f} dB")

    # Spec gates
    ax.plot([0.1, 2.5], [-15.0, -15.0], color="#dc2626", lw=1.5, ls="--")
    ax.plot([2.5, 5.0], [-12.0, -12.0], color="#dc2626", lw=1.5, ls="--")
    ax.text(0.3, -14.1, "Die Spec ≤ -15 dB @ 2.5G", fontsize=7.5, color="#dc2626", fontweight="bold")
    ax.text(2.65, -11.1, "≤ -12 dB @ 5.0G", fontsize=7.5, color="#dc2626", fontweight="bold")

    ax.set_xlim(0.1, 10.0)
    ax.set_ylim(-38.0, 0.0)
    ax.set_xlabel("Frequency (GHz)", fontsize=10)
    ax.set_ylabel("Input Return Loss S11 (dB)", fontsize=10)
    g_ac = sp["ac_pareto"]["gates"]
    ax.set_title(
        f"(B) Broadband S11 Pareto (0.1–10 GHz, 50Ω || 70fF Core)\n"
        f"Die WC: S11(2.5G)={g_ac['die_wc_S11_2p5g_db']:.1f} dB, S11(5G)={g_ac['die_wc_S11_5p0g_db']:.1f} dB, IL(2.5G)={g_ac['die_wc_IL_2p5g_db']:.2f} dB",
        fontsize=10.5, fontweight="bold",
    )
    ax.grid(True, alpha=0.35)
    ax.legend(fontsize=7.3, loc="lower right", frameon=True, framealpha=0.92)

    # ------------------------------------------------------------------
    # Panel C: 2.0 kV HBM ESD Transient Clamping (+PAD -> VSS, Ipk=1.33 A)
    # ------------------------------------------------------------------
    ax = axes[1, 0]
    ax.set_facecolor("white")
    w_hi = sp["hbm_2kv_esd"]["hi_injection_ron"]["waveforms_pos_pad_to_vss"]
    w_std = sp["hbm_2kv_esd"]["std_pdk_rs"]["waveforms_pos_pad_to_vss"]
    t_hi = np.asarray(w_hi["t_ns"])
    t_std = np.asarray(w_std["t_ns"])

    ax.plot(t_hi, w_hi["V_pad_V"], color="#0284c7", lw=2.2, label=f"V_pad (High-Inj R_on~0.9Ω): pk={sp['hbm_2kv_esd']['hi_injection_ron']['pos_pad_to_vss']['V_pad_peak_V']:.2f}V")
    ax.plot(t_hi, w_hi["V_core_V"], color="#059669", lw=2.2, label=f"V_core_ox (High-Inj R_on): pk={sp['hbm_2kv_esd']['hi_injection_ron']['pos_pad_to_vss']['V_core_ox_peak_V']:.2f}V")
    ax.plot(t_hi, w_hi["V_vdd_V"], color="#7c3aed", lw=2.0, label=f"V_VDD_local (BigFET Clamp): pk={sp['hbm_2kv_esd']['hi_injection_ron']['pos_pad_to_vss']['V_vdd_peak_V']:.2f}V")
    ax.plot(t_hi, w_hi["V_gate_big_V"], color="#f59e0b", ls=":", lw=1.6, label=f"V_gate_big (t_trig={sp['hbm_2kv_esd']['hi_injection_ron']['pos_pad_to_vss']['t_trigger_ns']:.2f}ns)")
    ax.plot(t_std, w_std["V_core_V"], color="#dc2626", ls="--", lw=1.5, alpha=0.85,
            label=f"V_core_ox (Std PDK rs=3-5Ω): pk={sp['hbm_2kv_esd']['std_pdk_rs']['pos_pad_to_vss']['V_core_ox_peak_V']:.2f}V")

    ax.axhline(6.5, color="#b91c1c", ls="--", lw=1.4)
    ax.text(85, 6.64, "SKY130A Thin-Ox 100ns Limit (6.5 V)", fontsize=7.6, color="#b91c1c", fontweight="bold", ha="center")
    ax.axhline(4.0, color="#6d28d9", ls=":", lw=1.2)
    ax.text(246, 4.14, "V_VDD_local Target (≤ 4.0 V)", fontsize=7.5, color="#6d28d9", ha="right")

    ax.set_xlim(0.0, 250.0)
    ax.set_ylim(0.0, max(8.2, float(np.max(w_hi["V_pad_V"])) * 1.25))
    ax.set_xlabel("Time (ns)", fontsize=10)
    ax.set_ylabel("Clamped Node Voltage (V)", fontsize=10)
    lk = sp["ramp_and_leakage"]["gates"]
    ax.set_title(
        f"(C) 2.0 kV JEDEC HBM ESD Clamping (+PAD→VSS, I_pk=1.33 A)\n"
        f"FF 1.95V/85°C Leak={lk['ff_1p95v_85c_total_leak_uA']:.2f} µA | 10/100µs Ramp V_gb={lk['max_ramp_gate_big_mV']:.0f} mV (0 False Trig)",
        fontsize=9.8, fontweight="bold",
    )
    ax.grid(True, alpha=0.35)
    ax.legend(fontsize=7.3, loc="upper right", frameon=True, framealpha=0.92)

    # ------------------------------------------------------------------
    # Panel D: 5.0 Gb/s NRZ Eye Transparency (UI = 200 ps, 50Ω || 70fF)
    # ------------------------------------------------------------------
    ax = axes[1, 1]
    ax.set_facecolor("white")
    e_ref = sp["eye_5g_transparency"]["ideal_ref"]
    e_no = sp["eye_5g_transparency"]["custom_2kV_no_tcoil"]
    e_tc = sp["eye_5g_transparency"]["custom_2kV_with_tcoil"]
    eg = sp["eye_5g_transparency"]["gates"]
    gp = np.asarray(e_tc["grid_ps"])

    for idx, tr in enumerate(e_no["traces_mV"][:32]):
        ax.plot(gp, tr, color="#ef4444", lw=0.7, alpha=0.22, label="2kV ESD w/o T-Coil" if idx == 0 else None)
    for idx, tr in enumerate(e_ref["traces_mV"][:32]):
        ax.plot(gp, tr, color="#6b7280", lw=0.7, ls="--", alpha=0.25, label="Ideal Direct Load (50Ω||70fF)" if idx == 0 else None)
    for idx, tr in enumerate(e_tc["traces_mV"][:36]):
        ax.plot(gp, tr, color="#059669", lw=1.0, alpha=0.45, label="2kV ESD + openEMS M5/M4 T-Coil" if idx == 0 else None)

    ax.set_xlim(0.0, 200.0)
    ax.set_xlabel("Unit Interval Phase (ps, 5.0 Gb/s UI = 200 ps)", fontsize=10)
    ax.set_ylabel("RX Core Single-Ended Signal (mV around Vcm)", fontsize=10)
    ax.set_title(
        f"(D) 5.0 Gb/s PRBS-7 Eye Transparency (50Ω || 70fF RX Core)\n"
        f"T-Coil: EH={eg['tcoil_eye_height_mV']:.1f}mV (-{eg['tcoil_eh_loss_pct']:.1f}%), ΔDJ={eg['tcoil_added_dj_ps']:+.2f}ps | "
        f"No T-Coil: -{eg['notcoil_eh_loss_pct']:.1f}%",
        fontsize=9.8, fontweight="bold",
    )
    ax.grid(True, alpha=0.35)
    ax.legend(fontsize=8.0, loc="upper right", frameon=True, framealpha=0.92)

    fig.suptitle(
        "SKY130A 5.0 Gb/s SerDes Hard-IP: Custom Low-C HS I/O, Stacked M5/M4 Bridged T-Coil, 2.0 kV HBM ESD & 1.8 V Rail Clamp Signoff",
        fontsize=13, fontweight="bold", y=0.985,
    )
    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_PNG, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"Wrote 4-panel Pareto figure -> {OUT_PNG}", flush=True)

    # Save complete unified master signoff summary JSON
    master = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "scope": "SKY130A 5.0 Gb/s SerDes Hard-IP Custom HS I/O, Stacked M5/M4 Bridged T-Coil, 2.0 kV HBM Dual-Diode ESD & Local 1.8 V Active RC BigFET Clamp",
        "artifacts": {
            "em_script": "verification/em/run_hs_io_tcoil_openems.py",
            "em_summary": str(EM_JSON.relative_to(REPO)),
            "spice_dir": "analog/io/hs_5g/spice/",
            "layout_builder": "analog/io/hs_5g/layout/build_hs_io_5g_pdk.py",
            "layout_variants_dir": "analog/io/hs_5g/layout/variants/hs_io_5g_pdk/",
            "pareto_figure": str(OUT_PNG.relative_to(REPO)),
        },
        "stage1_openems": {
            "winner": em["winner"],
            "mesh_convergence": em.get("mesh_convergence", {}),
            "pareto_2p5g": {
                k: v["at_freq"]["2.5GHz"]
                for k, v in em["scenarios"].items()
            },
            "winner_lumped_spice_fit": em["scenarios"][em["winner"]]["lumped_spice_fit"],
        },
        "stage2_spice": {
            "ac_gates": sp["ac_pareto"]["gates"],
            "esd_cap_tiers_tt_ff": sp["ac_pareto"]["corners"]["tt"]["esd_cap_1g_ff"],
            "esd_cap_tiers_ss_ff": sp["ac_pareto"]["corners"]["ss"]["esd_cap_1g_ff"],
            "ac_tt_comparison": {
                k: {m: sp["ac_pareto"]["corners"]["tt"][k][m] for m in ("S11_2p5g_db", "S11_5p0g_db", "S21_2p5g_db", "S21_5p0g_db")}
                for k in ("gpio_baseline", "custom_1kV_no_tcoil", "custom_2kV_no_tcoil", "custom_2kV_with_tcoil",
                          "custom_2kV_with_tcoil_plus_cdm", "tcoil_rterm_m15pct", "tcoil_rterm_p15pct",
                          "tcoil_qfn_wb_0p8nh", "tcoil_qfn_wb_1p2nh")
            },
            "hbm_2kv_hi_injection_ron": {k: v for k, v in sp["hbm_2kv_esd"]["hi_injection_ron"].items() if k != "waveforms_pos_pad_to_vss"},
            "hbm_2kv_std_pdk_rs": {k: v for k, v in sp["hbm_2kv_esd"]["std_pdk_rs"].items() if k != "waveforms_pos_pad_to_vss"},
            "ramp_and_leakage": sp["ramp_and_leakage"],
            "eye_5g_gates": sp["eye_5g_transparency"]["gates"],
        },
        "stage3_layout": lo,
    }
    OUT_JSON.write_text(json.dumps(master, indent=2) + "\n")
    print(f"Wrote master signoff JSON -> {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
