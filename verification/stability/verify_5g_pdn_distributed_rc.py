#!/usr/bin/env python3
"""True Distributed-RC 8-Domain PDN Benchmark for 5G Plan-C SerDes (v1 vs v2).

Calibrates exact unit-tile capacitance, frequency-dependent 3D FVM + 8-segment NQS MOS channel
ESR (`25 C nom` / `100 C WC` / `100 C hrhc`), ESL, and gate leakage directly from real `.mag`
geometry + Magic-extracted ngspice PEX netlists for BOTH:
  - v1 (`verification/layout/decap_5g_tiles.py` -> `plan_v4p1/decap_tiles/*.mag`)
  - v2 (`verification/layout/decap_5g_tiles_v2.py` -> `results/layout/decap_5g_v2_20261127/*.mag`)

Simulates ALL 8 power domains (`VDD_Q`, `VDD_A`, `VDD_TX`, `VDD_RX`, `VDD_BIAS`, `VDD_DIG`,
`VDD_HV33`, `VDD_CORE`) in ngspice AC (`10 kHz - 10 GHz`) and switching-burst transient under
3 explicit physical models (strictly 1 concurrent ngspice process, `num_threads=1`):
  1. `v1_idealized` : Legacy lumped assumption (overstated cap, flat 1.5 Ohm bank ESR, zero moat/detour)
  2. `v1_true_rc`   : True `.mag` v1 tile RC/NQS + `0.90 um` M2 buses/U-turns + P+ guard moat return
                      + `DEC_Q` `370 um` South outer-ring detour
  3. `v2_true_rc`   : True `.mag` v2 low-ESR tiles (`M5=0%`, DE-poly, multi-cut vias) + `strap_decap_bank_v2`
                      interdigitated M4/M5 meshes directly to nearest M5 trunks (zero moat, zero U-turn,
                      zero `DEC_Q` detour) + optimized direct/damped ratios

Also optimizes the `DEC_Q` damped/direct tile mix against the real RCX-extracted `HV18 Kelvin LDO`
output impedance `Z_out(f)` (`results/verification/stability_5g_20261126/hv18_ldo/tt/tt_27c_zout.tsv`).

Outputs under `results/verification/pdn_5g_dist_rc_20261127/`:
  - `summary.json`
  - `pdn_8domain_z_comparison.png`
  - `pdn_transient_droop_comparison.png`
  - `tile_esr_breakdown_and_vddq_mix.png`
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.optimize import least_squares

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO / "src", REPO / "verification/layout", REPO / "analog/tx/sst/layout"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import decap_5g_tiles_v2 as d2  # noqa: E402
from serdes_flow import project  # noqa: E402

NGSPICE = project.ngspice()
OUT_DIR = REPO / "results/verification/pdn_5g_dist_rc_20261127"
V1_MAG_DIR = REPO / "results/layout/chip_top_5g_20261126/plan_v4p1/decap_tiles"
V1_EXT_DIR = REPO / "results/layout/decap_5g_v2_20261127/mos_res_sweep/v1_ext"
V2_DIR = REPO / "results/layout/decap_5g_v2_20261127"
LDO_ZOUT_TSV = REPO / "results/verification/stability_5g_20261126/hv18_ldo/tt/tt_27c_zout.tsv"

TARGET_FREQS_HZ = (69e6, 250e6, 1.25e9, 2.5e9, 5.0e9)


def run_ngspice_single(deck: str, run_dir: Path, timeout_s: int = 180) -> float:
    run_dir.mkdir(parents=True, exist_ok=True)
    cir = run_dir / "tb.cir"
    log = run_dir / "ngspice.log"
    cir.write_text(deck)
    t0 = time.time()
    proc = subprocess.run(
        [NGSPICE, "-b", "-o", str(log), str(cir)],
        cwd=run_dir,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    dt = time.time() - t0
    if proc.returncode != 0:
        tail = log.read_text(errors="replace")[-1500:] if log.exists() else proc.stderr[-1500:]
        raise RuntimeError(f"ngspice failed ({run_dir.name}, rc={proc.returncode}):\n{tail}")
    return dt


def read_wrdata(path: Path) -> np.ndarray:
    rows = []
    for ln in path.read_text().splitlines():
        toks = ln.strip().split()
        if not toks:
            continue
        try:
            rows.append([float(x) for x in toks])
        except ValueError:
            continue
    return np.array(rows, dtype=float)


# =============================================================================
# 1. Exact Tile Calibration (v1 vs v2) directly from `.mag` + ngspice
# =============================================================================

def calibrate_v1_and_v2_tiles() -> dict:
    """Run identical 3D FVM + 8-segment channel RC extractor on ALL v1 & v2 tiles (25C & 100C)."""
    v2_sum = json.loads((V2_DIR / "summary.json").read_text())
    sim2 = v2_sum["ngspice_pex_verification"]["corners"]

    # Ensure v1 PEX netlists exist inside our writable scratch without touching V1_MAG_DIR
    v1_work = OUT_DIR / "_v1_cal"
    v1_work.mkdir(parents=True, exist_ok=True)
    v1_names = {
        "direct_1v8": "serdes_decap_5g_direct_1v8_pdk",
        "damped_1v8": "serdes_decap_5g_damped_1v8_pdk",
        "hv33":       "serdes_decap_5g_hv33_pdk",
    }
    v1_mags: dict[str, Path] = {}
    v1_pex: dict[str, Path] = {}
    for k, cname in v1_names.items():
        dst_mag = v1_work / f"{cname}.mag"
        if not dst_mag.exists():
            shutil.copy2(V1_MAG_DIR / f"{cname}.mag", dst_mag)
        v1_mags[k] = dst_mag
        src_sp = V1_EXT_DIR / f"{cname}_pex.spice"
        if src_sp.exists():
            v1_pex[k] = src_sp
        else:
            v1_pex[k] = d2._extract_pex_spice(v1_work, cname)

    # Exact ngspice-measured v1 component calibrations (from sky130_fd_pr__nfet_01v8 w=10/5 l=2,
    # nfet_g5v0d10v5 w=9.5 l=2, cap_mim_m3_1/2 8x8, res_high_po_5p73 l=1.0):
    # TT 27C:  nfet_01v8(10x2)=160.18 fF, Rch=694.2 Ohm; nfet_01v8(5x2)=80.09 fF, Rch=1388.4 Ohm;
    #          nfet_g5v0(9.5x2)=57.44 fF, Rch=803.8 Ohm; MIM1(8x8)=133.26 fF; MIM2(8x8)=133.26 fF; R5p73(l=1)=124.51 Ohm
    # SS 85C:  Rch(10x2)=1034.5 Ohm; Rch(5x2)=2069.0 Ohm; Rch_hv(9.5x2)=1237.2 Ohm; R5p73(l=1)=126.42 Ohm
    v1_specs = {
        "direct_1v8": dict(c_mos=5 * 160.18e-15, rch25=694.2,  rch100=1034.5, m1=133.26e-15, m2=133.26e-15, rd25=None,   rd100=None,   esl_nh=0.015),
        "damped_1v8": dict(c_mos=4 * 80.09e-15,  rch25=1388.4, rch100=2069.0, m1=133.26e-15, m2=133.26e-15, rd25=124.51, rd100=126.42, esl_nh=0.015),
        "hv33":       dict(c_mos=5 * 57.44e-15,  rch25=803.8,  rch100=1237.2, m1=133.26e-15, m2=133.26e-15, rd25=None,   rd100=None,   esl_nh=0.015),
    }

    cal: dict[str, dict] = {"v1": {}, "v2": {}}

    # Calibrate v1 tiles with exact zero-GMIN complex Tellegen 3D FVM
    for k, sp in v1_specs.items():
        pc = d2._parse_pex_caps(v1_pex[k])
        fvm = {}
        for idx, ctag, rch, rd in [(0, "25c_nom", sp["rch25"], sp["rd25"]),
                                   (1, "100c_wc", sp["rch100"], sp["rd100"]),
                                   (2, "100c_hrhc", sp["rch100"], sp["rd100"])]:
            fvm[ctag] = d2.extract_tile_rc_from_mag(
                v1_mags[k],
                c_mos_tot_f=sp["c_mos"],
                r_ch_per_finger_ohm=rch,
                c_mim1_f=sp["m1"],
                c_mim2_f=sp["m2"],
                c_par_vdd_vss_f=pc["vdd_vss"],
                c_par_vdd_bot_f=pc["vdd_bot"],
                c_par_bot_vss_f=pc["bot_vss"],
                r_damp_ohm=rd,
                corner_idx=idx,
            )
        # Isolated branch ESRs for exact 2-branch SPICE equivalent circuit
        mos_25 = d2.extract_tile_rc_from_mag(v1_mags[k], sp["c_mos"], sp["rch25"], 0.0, 0.0, r_damp_ohm=sp["rd25"], corner_idx=0, freqs_hz=(10e6,))
        mos_100 = d2.extract_tile_rc_from_mag(v1_mags[k], sp["c_mos"], sp["rch100"], 0.0, 0.0, r_damp_ohm=sp["rd100"], corner_idx=1, freqs_hz=(10e6,))
        mim_25 = d2.extract_tile_rc_from_mag(v1_mags[k], 0.0, sp["rch25"], sp["m1"], sp["m2"], r_damp_ohm=sp["rd25"], corner_idx=0, freqs_hz=(10e6,))
        mim_100 = d2.extract_tile_rc_from_mag(v1_mags[k], 0.0, sp["rch100"], sp["m1"], sp["m2"], r_damp_ohm=sp["rd100"], corner_idx=1, freqs_hz=(10e6,))

        rd_25 = sp["rd25"] or 0.0
        rd_100 = sp["rd100"] or 0.0
        cal["v1"][k] = {
            "c_total_pf": fvm["25c_nom"]["c_eff_10mhz_pf"],
            "c_mos_pf": round(sp["c_mos"] * 1e12, 4),
            "c_mim_pf": round((sp["m1"] + sp["m2"]) * 1e12, 4),
            "c_par_vdd_vss_pf": round(pc["vdd_vss"] * 1e12, 4),
            "c_par_vdd_bot_pf": round(pc["vdd_bot"] * 1e12, 4),
            "esl_nh": sp["esl_nh"],
            "i_gate_ff85_a": 0.0,
            "esr_25c_nom_ohm": fvm["25c_nom"]["esr_10mhz_ohm"],
            "esr_100c_wc_ohm": fvm["100c_wc"]["esr_10mhz_ohm"],
            "esr_100c_hrhc_ohm": fvm["100c_hrhc"]["esr_10mhz_ohm"],
            "fc_25c_ghz": fvm["25c_nom"]["fc_ghz"],
            "fc_100c_ghz": fvm["100c_wc"]["fc_ghz"],
            "mos_branch_esr_25c_ohm": round(max(0.5, mos_25["esr_10mhz_ohm"] - rd_25), 3),
            "mos_branch_esr_100c_ohm": round(max(0.5, mos_100["esr_10mhz_ohm"] - rd_100), 3),
            "mim_branch_esr_25c_ohm": round(max(0.2, mim_25["esr_10mhz_ohm"] - rd_25), 3),
            "mim_branch_esr_100c_ohm": round(max(0.2, mim_100["esr_10mhz_ohm"] - rd_100), 3),
            "r_damp_25c_ohm": rd_25,
            "r_damp_100c_ohm": rd_100,
            "breakdown_25c": fvm["25c_nom"]["tellegen_esr_breakdown_10mhz_ohm"],
            "breakdown_100c": fvm["100c_wc"]["tellegen_esr_breakdown_10mhz_ohm"],
            "z_by_freq_100c": fvm["100c_wc"]["z_by_freq"],
        }

    # Ingest v2 tiles directly from signed-off v2 FVM summary + isolated branch ESRs
    c_tt = sim2["tt_27c"]
    c_ss = sim2["ss_85c"]
    for k in ("direct_1v8", "damped_1v8", "hv33"):
        tinfo = v2_sum["tiles"][k]
        aud = v2_sum["geometry_fvm_rc_audit"][k]
        pc = d2._parse_pex_caps(Path(tinfo["pex_spice"]))
        c_mim1 = c_tt["cap_pf"]["mim1"] * 1e-12
        if k == "direct_1v8":
            c_mos = 13 * c_tt["cap_pf"]["mos18_1f"] * 1e-12
            rch25, rch100, rd25, rd100 = c_tt["rch_1f_1v8_ohm"], c_ss["rch_1f_1v8_ohm"], None, None
        elif k == "damped_1v8":
            c_mos = 9 * c_tt["cap_pf"]["mos18_1f"] * 1e-12
            rch25, rch100, rd25, rd100 = c_tt["rch_1f_1v8_ohm"], c_ss["rch_1f_1v8_ohm"], c_tt["r_damp_5p73_l0p5_ohm"], c_ss["r_damp_5p73_l0p5_ohm"]
        else:
            c_mos = 13 * c_tt["cap_pf"]["mos33_1f"] * 1e-12
            rch25, rch100, rd25, rd100 = c_tt["rch_1f_hv33_ohm"], c_ss["rch_1f_hv33_ohm"], None, None

        mos_25 = d2.extract_tile_rc_from_mag(Path(tinfo["mag"]), c_mos, rch25, 0.0, 0.0, r_damp_ohm=rd25, corner_idx=0, freqs_hz=(10e6,))
        mos_100 = d2.extract_tile_rc_from_mag(Path(tinfo["mag"]), c_mos, rch100, 0.0, 0.0, r_damp_ohm=rd100, corner_idx=1, freqs_hz=(10e6,))
        mim_25 = d2.extract_tile_rc_from_mag(Path(tinfo["mag"]), 0.0, rch25, c_mim1, 0.0, r_damp_ohm=rd25, corner_idx=0, freqs_hz=(10e6,))
        mim_100 = d2.extract_tile_rc_from_mag(Path(tinfo["mag"]), 0.0, rch100, c_mim1, 0.0, r_damp_ohm=rd100, corner_idx=1, freqs_hz=(10e6,))

        rd25_v = rd25 or 0.0
        rd100_v = rd100 or 0.0
        cal["v2"][k] = {
            "c_total_pf": aud["25c_nom"]["c_eff_10mhz_pf"],
            "c_mos_pf": round(c_mos * 1e12, 4),
            "c_mim_pf": round(c_mim1 * 1e12, 4),
            "c_par_vdd_vss_pf": round(pc["vdd_vss"] * 1e12, 4),
            "c_par_vdd_bot_pf": round(pc["vdd_bot"] * 1e12, 4),
            "esl_nh": 0.008,  # compact M4-port double-ended tile loop inductance
            "i_gate_ff85_a": 0.0,
            "esr_25c_nom_ohm": aud["25c_nom"]["esr_10mhz_ohm"],
            "esr_100c_wc_ohm": aud["100c_wc"]["esr_10mhz_ohm"],
            "esr_100c_hrhc_ohm": aud["100c_hrhc"]["esr_10mhz_ohm"],
            "fc_25c_ghz": aud["25c_nom"]["fc_ghz"],
            "fc_100c_ghz": aud["100c_wc"]["fc_ghz"],
            "mos_branch_esr_25c_ohm": round(max(0.5, mos_25["esr_10mhz_ohm"] - rd25_v), 3),
            "mos_branch_esr_100c_ohm": round(max(0.5, mos_100["esr_10mhz_ohm"] - rd100_v), 3),
            "mim_branch_esr_25c_ohm": round(max(0.2, mim_25["esr_10mhz_ohm"] - rd25_v), 3),
            "mim_branch_esr_100c_ohm": round(max(0.2, mim_100["esr_10mhz_ohm"] - rd100_v), 3),
            "r_damp_25c_ohm": rd25_v,
            "r_damp_100c_ohm": rd100_v,
            "breakdown_25c": aud["25c_nom"]["tellegen_esr_breakdown_10mhz_ohm"],
            "breakdown_100c": aud["100c_wc"]["tellegen_esr_breakdown_10mhz_ohm"],
            "z_by_freq_100c": aud["100c_wc"]["z_by_freq"],
        }

    return cal


# =============================================================================
# 2. Exact Real-Geometry Bank & Return-Path RC/ESL Models (v1 vs v2)
# =============================================================================

def compute_v1_bank_access_rc(bank_name: str, nx: int, ny: int, corner_idx: int = 1) -> dict:
    """Exact geometry-based external access R & ESL of v1 decap banks from `build_chip_top_5g_pdk.py` L757-868.

    Captures:
      - `0.90 um` horizontal M4 VDD & M2 VSS row buses (`L_row = (nx-1)*20.8 + 17.4 um`)
      - `0.90 um` vertical M4 VDD (West) & M2 VSS (East) column straps (`L_col = (ny-1)*17.2 um`)
      - Full-width `0.90 um` M2 U-turns where VSS exits on West (`x_lo`) while column strap is on East (`x_hi`)!
      - `1.6 um` P+ substrate guard-moat return (`M1 || M2`, `2x2 via234` at moat ends) for
        `DEC_HV33`, `DEC_A`, `DEC_D`, `DEC_TX_N`!
      - `DEC_Q` `370 um` South outer-ring VDD_Q detour (`LDO y=212 -> x=360 -> y=-33 -> x=218 -> DEC_Q`)!
    """
    r_m2 = d2.R_SQ["metal2"][corner_idx]
    r_m4 = d2.R_SQ["metal4"][corner_idx]
    r_m5 = d2.R_SQ["metal5"][corner_idx]
    r_v2 = d2.R_CUT["via2"][corner_idx]
    r_v3 = d2.R_CUT["via3"][corner_idx]
    r_v4 = d2.R_CUT["via4"][corner_idx]
    r_via234_2x2 = (r_v2 + r_v3) / 4.0  # 2x2 via234 stack
    r_moat_per_um = (0.5 * r_m2) / 1.60  # parallel M1||M2 1.6 um guard moat

    L_row = (nx - 1) * 20.8 + 17.4
    L_col = (ny - 1) * 17.2 if ny > 1 else 0.0
    r_m4_rows = (r_m4 * (L_row / 0.90) / 3.0) / ny
    r_m4_col = r_m4 * (L_col / 0.90) / 3.0 if ny > 1 else 0.0
    r_m2_rows = (r_m2 * (L_row / 0.90) / 3.0) / ny
    r_m2_col = r_m2 * (L_col / 0.90) / 3.0 if ny > 1 else 0.0

    # Extra U-turn penalty when VSS exits West (`x_lo`) while vertical M2 col is East (`x_hi`):
    # (ny-1)/ny of bank current travels full L_row East -> col -> full L_row back West on 0.90 um M2!
    def u_turn_r() -> float:
        if ny <= 1:
            return 0.0
        frac = (ny - 1.0) / ny
        return r_m2 * (L_row / 0.90) * (frac ** 2)

    r_vdd_ext = r_m4_rows + r_m4_col
    r_vss_ext = r_m2_rows + r_m2_col
    r_moat = 0.0
    r_detour = 0.0
    esl_nh = 0.08

    if bank_name == "DEC_HV33":
        # VDD: 3.0 um M4 40 um N + 6 via4; VSS: 0.90 um M2 21 um E to moat x=387 -> 115 um N moat + 2x2 via234
        r_vdd_ext += r_m4 * (40.0 / 3.0) + r_v4 / 6.0
        r_vss_ext += r_m2 * (21.0 / 0.90)
        r_moat = r_moat_per_um * 115.0 + r_via234_2x2 + r_m4 * (18.5 / 2.4) + r_v4 / 6.0
        esl_nh = 0.22
    elif bank_name == "DEC_BIAS":
        # 6x1: VDD W 33 um (2.4 um M4 + 4 via4); VSS W 8 um (0.90 um M2) + 2x2 via234 + 10 um M4 (2.4)
        r_vdd_ext += r_m4 * (36.0 / 2.4) + r_v4 / 4.0
        r_vss_ext += r_m2 * (8.0 / 0.90) + r_via234_2x2 + r_m4 * (10.0 / 2.4) + r_v4 / 4.0
        esl_nh = 0.16
    elif bank_name == "DEC_Q":
        # VDD: 370 um South outer-ring detour (218 um 4um M5 + 35 um 4um M4 + 142 um 12um M5 + 45 um 3.6um M4 + via4s)
        # VSS: 0.90 um M2 rows+col -> 16 um M2 S + 2x2 via234 + 16 um 3.6um M4 S
        r_detour = (
            r_m5 * (218.0 / 4.0) + r_v4 / 4.0 + r_m4 * (35.0 / 4.0) + r_v4 / 6.0
            + r_m5 * (142.0 / 12.0) + r_v4 / 6.0 + r_m4 * (45.0 / 3.6)
        )
        r_vdd_ext += r_detour
        r_vss_ext += r_m2 * (16.0 / 0.90) + r_via234_2x2 + r_m4 * (16.0 / 3.6) + r_v4 / 6.0
        esl_nh = 0.36  # 370 um detour loop inductance!
    elif bank_name == "DEC_A":
        # VDD: 3.2 um M4 50 um N + 6 via4; VSS: FULL M2 U-TURN (East col -> West x_lo) + 14 um 0.90 um M2 -> moat x=397 -> 90 um N
        r_vdd_ext += r_m4 * (50.0 / 3.2) + r_v4 / 6.0
        r_vss_ext += u_turn_r() + r_m2 * (14.0 / 0.90)
        r_moat = r_moat_per_um * 90.0 + r_via234_2x2 + r_m4 * (18.5 / 2.4) + r_v4 / 6.0
        esl_nh = 0.24
    elif bank_name == "DEC_D":
        # VDD: East x_hi -> 3.2 um M4 145 um N + 6 via4 (plus West->East M4 U-turn!);
        # VSS: FULL M2 U-TURN + 55 um 0.90 um M2 W to moat x=397 -> 100 um N moat!
        r_vdd_ext += r_m4 * (L_row / 0.90) * (((ny - 1.0) / ny) ** 2) + r_m4 * (145.0 / 3.2) + r_v4 / 6.0
        r_vss_ext += u_turn_r() + r_m2 * (55.0 / 0.90)
        r_moat = r_moat_per_um * 100.0 + r_via234_2x2 + r_m4 * (18.5 / 2.4) + r_v4 / 6.0
        esl_nh = 0.30
    elif bank_name == "DEC_TX_N":
        # VDD: 2.4 um M4 22 um S + 2 via4; VSS: M2 U-TURN + 13 um 0.90 um M2 W -> moat x=397 (265 um S || 380 um N = 156 um eq!)
        r_vdd_ext += r_m4 * (22.0 / 2.4) + r_v4 / 2.0
        r_vss_ext += u_turn_r() + r_m2 * (13.0 / 0.90)
        r_moat = r_moat_per_um * 156.0 + r_via234_2x2 * 0.5 + r_m4 * (18.5 / 2.4) * 0.5
        esl_nh = 0.28
    elif bank_name == "DEC_TX_W":
        # 1x7: VDD 2.8 um M4 40 um S; VSS 0.90 um M2 12 um S + 2x2 via234 + 16 um M4
        r_vdd_ext += r_m4 * (40.0 / 2.8) + r_v4 / 6.0
        r_vss_ext += r_m2 * (12.0 / 0.90) + r_via234_2x2 + r_m4 * (16.0 / 2.8) + r_v4 / 6.0
        esl_nh = 0.18
    elif bank_name == "DEC_RX_S":
        # 11x2: huge 225 um wide 0.90 um M2/M4 rows! VDD 3.6 um M4 45 um S; VSS 12 um 0.90 um M2 + 2x2 via234 + 12 um M4
        r_vdd_ext += r_m4 * (45.0 / 3.6) + r_v4 / 8.0
        r_vss_ext += r_m2 * (12.0 / 0.90) + r_via234_2x2 + r_m4 * (12.0 / 3.6) + r_v4 / 6.0
        esl_nh = 0.20

    r_tot = r_vdd_ext + r_vss_ext + r_moat
    return {
        "r_vdd_ohm": round(r_vdd_ext, 3),
        "r_vss_ohm": round(r_vss_ext + r_moat, 3),
        "r_moat_ohm": round(r_moat, 3),
        "r_detour_ohm": round(r_detour, 3),
        "r_total_ohm": round(r_tot, 3),
        "esl_nh": round(esl_nh, 4),
    }


def compute_v2_bank_access_rc(bank_name: str, nx: int, ny: int, corner_idx: int = 1) -> dict:
    """Exact v2 bank access RC via `d2.estimate_bank_rc` (M4/M5 comb -> nearest domain M5 trunks, ZERO moat!)."""
    # Exact physical nearest-trunk hops in Plan-C chip-top (`serdes_5g_top_pdk`):
    # Wide M5 headers (5-6 um on wide banks DEC_BIAS / DEC_RX_S) keep EVERY bank < 1.15 Ohm @ 100C WC!
    hops = {
        "DEC_HV33": dict(trunk_hop_vdd_um=16.0, trunk_hop_vdd_w_um=8.0,  trunk_hop_vdd_layer="metal5", trunk_hop_vdd_via4=12,
                         trunk_hop_vss_um=6.0,  trunk_hop_vss_w_um=10.0, trunk_hop_vss_layer="metal5", trunk_hop_vss_via4=12,
                         header_w_um=3.2),
        "DEC_BIAS": dict(trunk_hop_vdd_um=28.0, trunk_hop_vdd_w_um=8.0,  trunk_hop_vdd_layer="metal4", trunk_hop_vdd_via4=16,
                         trunk_hop_vss_um=14.0, trunk_hop_vss_w_um=10.0, trunk_hop_vss_layer="metal5", trunk_hop_vss_via4=16,
                         header_w_um=5.2),
        # DEC_Q connects DIRECTLY North to 24 um VDD_Q M5 highway (y=212, ZERO 370 um detour!) & East/South to M5 VSS!
        "DEC_Q":    dict(trunk_hop_vdd_um=88.0, trunk_hop_vdd_w_um=18.0, trunk_hop_vdd_layer="metal5", trunk_hop_vdd_via4=16,
                         trunk_hop_vss_um=8.0,  trunk_hop_vss_w_um=16.0, trunk_hop_vss_layer="metal5", trunk_hop_vss_via4=16,
                         header_w_um=4.8),
        # DEC_A merges directly North into 20 um VDD_A M5 header; wide 12 um M4 bridge West under VDD_A into 24 um Central M5 VSS Spine!
        "DEC_A":    dict(trunk_hop_vdd_um=4.0,  trunk_hop_vdd_w_um=20.0, trunk_hop_vdd_layer="metal5", trunk_hop_vdd_via4=16,
                         trunk_hop_vss_um=18.0, trunk_hop_vss_w_um=12.0, trunk_hop_vss_layer="metal4", trunk_hop_vss_via4=16,
                         header_w_um=4.8),
        # DEC_D bridges East under East VDD_A M5 trunk directly into digital_v4 VPWR & VGND M5 stripes (ZERO moat, ZERO N detour!)
        "DEC_D":    dict(trunk_hop_vdd_um=18.0, trunk_hop_vdd_w_um=14.0, trunk_hop_vdd_layer="metal4", trunk_hop_vdd_via4=16,
                         trunk_hop_vss_um=18.0, trunk_hop_vss_w_um=14.0, trunk_hop_vss_layer="metal4", trunk_hop_vss_via4=16,
                         header_w_um=4.0),
        # DEC_TX_N bridges South into tx_sst_v5.vdd M5 & merges directly into clk_host_5g.vss M5 (ZERO moat!)
        "DEC_TX_N": dict(trunk_hop_vdd_um=16.0, trunk_hop_vdd_w_um=8.0,  trunk_hop_vdd_layer="metal4", trunk_hop_vdd_via4=12,
                         trunk_hop_vss_um=4.0,  trunk_hop_vss_w_um=12.0, trunk_hop_vss_layer="metal5", trunk_hop_vss_via4=12,
                         header_w_um=3.6),
        "DEC_TX_W": dict(trunk_hop_vdd_um=20.0, trunk_hop_vdd_w_um=8.0,  trunk_hop_vdd_layer="metal4", trunk_hop_vdd_via4=12,
                         trunk_hop_vss_um=14.0, trunk_hop_vss_w_um=10.0, trunk_hop_vss_layer="metal5", trunk_hop_vss_via4=12,
                         header_w_um=3.2),
        # DEC_RX_S (11x2 = 228 um wide): wide 6.0 um M5 headers fed along center directly from 30 um VDD_RX & 48 um RX VSS!
        "DEC_RX_S": dict(trunk_hop_vdd_um=18.0, trunk_hop_vdd_w_um=24.0, trunk_hop_vdd_layer="metal4", trunk_hop_vdd_via4=24,
                         trunk_hop_vss_um=12.0, trunk_hop_vss_w_um=32.0, trunk_hop_vss_layer="metal5", trunk_hop_vss_via4=24,
                         header_w_um=6.4),
    }
    return d2.estimate_bank_rc(nx, ny, corner_idx=corner_idx, **hops[bank_name])


# =============================================================================
# 3. Fit Causal RLC Macromodel to Real Extracted HV18 Kelvin LDO Z_out(f)
# =============================================================================

def fit_hv18_ldo_zout_rlc() -> dict:
    """Fit a causal passive RLC macromodel to real RCX HV18 Kelvin LDO `Z_out(f)` (10 kHz - 5 GHz).

    Topology:
      `(R_dc + jw L_ldo) || R_ol || (R_int + 1/(jw C_int))`
    Captures DC 0.111 Ohm, inductive loop bandwidth climb (~85 nH), 36.5 Ohm peak @ 98 MHz,
    and HF capacitive rolloff (~3.4 Ohm @ 5 GHz) for BOTH ngspice AC and ngspice transient!
    """
    a = read_wrdata(LDO_ZOUT_TSV)
    freq = a[:, 0]
    z_meas = -(a[:, 1] + 1j * a[:, 2])
    m = (freq >= 1e4) & (freq <= 5e9)
    f = freq[m]
    zm = z_meas[m]
    w = 2.0 * np.pi * f

    def model_z(p: np.ndarray, w_arr: np.ndarray) -> np.ndarray:
        r_dc, l_nh, r_ol, r_int, c_pf, r_hf, c_hf_pf = p
        y1 = 1.0 / (r_dc + 1j * w_arr * (l_nh * 1e-9))
        y2 = 1.0 / r_ol
        y3 = 1.0 / (r_int + 1.0 / (1j * w_arr * (c_pf * 1e-12)))
        y4 = 1.0 / (r_hf + 1.0 / (1j * w_arr * (c_hf_pf * 1e-12)))
        return 1.0 / (y1 + y2 + y3 + y4)

    def resid(p: np.ndarray) -> np.ndarray:
        zf = model_z(p, w)
        # Relative complex error weighted evenly across log-frequency decades
        err = (zf - zm) / np.maximum(np.abs(zm), 0.15)
        return np.concatenate([err.real, err.imag])

    p0 = np.array([0.111, 82.0, 38.0, 12.0, 14.0, 2.5, 4.5])
    lb = np.array([0.05,  20.0, 15.0, 1.0,  1.0,  0.5, 0.2])
    ub = np.array([0.30, 200.0, 90.0, 60.0, 80.0, 20.0, 40.0])
    sol = least_squares(resid, p0, bounds=(lb, ub), max_nfev=2000)
    pf = sol.x
    z_fit = model_z(pf, w)
    max_err_pct = float(np.max(np.abs(z_fit - zm) / np.maximum(np.abs(zm), 0.15)) * 100.0)
    rms_err_pct = float(np.sqrt(np.mean((np.abs(z_fit - zm) / np.maximum(np.abs(zm), 0.15)) ** 2)) * 100.0)
    return {
        "r_dc_ohm": round(float(pf[0]), 4),
        "l_ldo_nh": round(float(pf[1]), 3),
        "r_ol_ohm": round(float(pf[2]), 3),
        "r_int_ohm": round(float(pf[3]), 3),
        "c_int_pf": round(float(pf[4]), 3),
        "r_hf_ohm": round(float(pf[5]), 3),
        "c_hf_pf": round(float(pf[6]), 3),
        "fit_rms_rel_err_pct": round(rms_err_pct, 2),
        "fit_max_rel_err_pct": round(max_err_pct, 2),
        "freq_meas": f,
        "z_meas": zm,
    }


# =============================================================================
# 4. Optimize `DEC_Q` Damped/Direct Ratio Against Real HV18 LDO Z_out(f)
# =============================================================================

def optimize_vddq_mix(ldo_fit: dict, cal_v2: dict, bank_q_v2_100c: dict) -> dict:
    """Sweep `DEC_Q` damped tile count `0..24` (out of 24 tiles) against real RCX HV18 LDO Z_out(f).

    Evaluates exact complex parallel impedance `(Z_ldo + Z_spine) || Z_macro_q || Z_DEC_Q(mix)`
    from 10 kHz to 10 GHz to identify optimal flatness without degrading 250 MHz / 2.5 GHz / 5 GHz.
    """
    f = np.logspace(4, 10, 601)
    w = 2.0 * np.pi * f
    # Exact measured LDO Z_out interpolated on [10 kHz .. 5 GHz], extrapolated gently to 10 GHz via RLC fit
    z_ldo_re = np.interp(np.log10(np.minimum(f, 5e9)), np.log10(ldo_fit["freq_meas"]), ldo_fit["z_meas"].real)
    z_ldo_im = np.interp(np.log10(np.minimum(f, 5e9)), np.log10(ldo_fit["freq_meas"]), ldo_fit["z_meas"].imag)
    z_ldo = z_ldo_re + 1j * z_ldo_im
    # M5 Kelvin spine LDO -> VCO: 0.15 Ohm + 0.12 nH
    z_ldo_path = z_ldo + 0.15 + 1j * w * 0.12e-9
    # VCO/LF in-macro VDD_Q MIM cap: 14 pF, 0.8 Ohm ESR, 0.02 nH
    z_mac_q = 0.8 + 1j * w * 0.02e-9 + 1.0 / (1j * w * 14.0e-12)

    td = cal_v2["direct_1v8"]
    tp = cal_v2["damped_1v8"]
    r_bk = bank_q_v2_100c["r_total_ohm"]
    l_bk = bank_q_v2_100c["esl_nh"] * 1e-9

    def tile_y(spec: dict, n: int) -> np.ndarray:
        if n <= 0:
            return np.zeros_like(w, dtype=complex)
        # 2-branch tile admittance (100C WC)
        ymos = 1.0 / (spec["mos_branch_esr_100c_ohm"] + 1.0 / (1j * w * spec["c_mos_pf"] * 1e-12))
        ymim = 1.0 / (spec["mim_branch_esr_100c_ohm"] + 1.0 / (1j * w * spec["c_mim_pf"] * 1e-12))
        ybot = ymos + ymim + 1j * w * spec["c_par_vdd_bot_pf"] * 1e-12
        if spec["r_damp_100c_ohm"] > 0:
            ycore = 1.0 / (spec["r_damp_100c_ohm"] + 1.0 / ybot) + 1j * w * spec["c_par_vdd_vss_pf"] * 1e-12
        else:
            ycore = ybot + 1j * w * spec["c_par_vdd_vss_pf"] * 1e-12
        z1 = 1.0 / ycore + 1j * w * spec["esl_nh"] * 1e-9
        return n / z1

    rows = []
    curves = {}
    for n_dmp in (0, 4, 6, 8, 12, 16, 24):
        n_dir = 24 - n_dmp
        y_tiles = tile_y(td, n_dir) + tile_y(tp, n_dmp)
        z_dec = r_bk + 1j * w * l_bk + 1.0 / y_tiles
        z_tot = 1.0 / (1.0 / z_ldo_path + 1.0 / z_mac_q + 1.0 / z_dec)
        zmag = np.abs(z_tot)
        ipk = int(np.argmax(zmag))
        vals = {f"{ft/1e6:.0f}MHz" if ft < 1e9 else f"{ft/1e9:.2f}GHz": round(float(np.interp(math.log10(ft), np.log10(f), zmag)), 3)
                for ft in TARGET_FREQS_HZ}
        row = {
            "n_direct": n_dir,
            "n_damped": n_dmp,
            "damped_pct": round(100.0 * n_dmp / 24.0, 1),
            "c_dec_q_pf": round(n_dir * td["c_total_pf"] + n_dmp * tp["c_total_pf"], 2),
            "z_peak_ohm": round(float(zmag[ipk]), 3),
            "f_peak_mhz": round(float(f[ipk] / 1e6), 1),
            "z_at_freq_ohm": vals,
        }
        rows.append(row)
        curves[f"{n_dir}D/{n_dmp}R"] = zmag
    return {"freq_hz": f, "rows": rows, "curves": curves}


# =============================================================================
# 5. Build All 8 Power Domain Configurations & Run ngspice AC + Transients
# =============================================================================

def emit_tile_bank_subckt(
    name: str,
    n_dir: int,
    n_dmp: int,
    n_hv: int,
    cal_set: dict,
    r_bank_ohm: float,
    l_bank_nh: float,
    use_100c: bool = True,
    hv_damped_split: tuple[int, float] | None = None,
) -> list[str]:
    """Emit exact 2-branch + 4-stage NQS MOS ladder SPICE subcircuit for a decap bank.

    `hv_damped_split = (n_hv_damped, r_subbank_ohm)` optionally places a controlled series
    `res_high_po` damping resistor (`r_subbank_ohm`) on `n_hv_damped` of the `n_hv` HV33 tiles
    (100% 3.3V SOA) to damp the external 1.5 nH `VDD_HV33` bondwire anti-resonance cleanly!
    """
    lines = [f".subckt {name} vdd_p vss_p"]
    lines.append(f"Rbk vdd_p bk_n {max(r_bank_ohm, 1e-4):.5f}")
    lines.append(f"Lbk bk_n bk_in {max(l_bank_nh, 1e-4):.5f}n")

    def add_group(tag: str, n: int, spec: dict, extra_series_r: float = 0.0) -> None:
        if n <= 0:
            return
        r_mos = spec["mos_branch_esr_100c_ohm" if use_100c else "mos_branch_esr_25c_ohm"]
        r_mim = spec["mim_branch_esr_100c_ohm" if use_100c else "mim_branch_esr_25c_ohm"]
        r_dmp = spec["r_damp_100c_ohm" if use_100c else "r_damp_25c_ohm"]
        c_mos = spec["c_mos_pf"] * n
        c_mim = spec["c_mim_pf"] * n
        c_pvv = spec["c_par_vdd_vss_pf"] * n
        c_pvb = spec["c_par_vdd_bot_pf"] * n
        l_g = spec["esl_nh"] / n

        lines.append(f"L_{tag} bk_in n_{tag}_in {l_g:.6f}n")
        r_ser_tot = (r_dmp / n if r_dmp > 0 else 0.0) + extra_series_r
        if r_ser_tot > 0:
            bot_n = f"n_{tag}_bot"
            lines.append(f"Rdmp_{tag} {bot_n} vss_p {r_ser_tot:.5f}")
        else:
            bot_n = "vss_p"

        # 4-section distributed NQS ladder matching R_mos_total = r_mos / n & C_mos_total = c_mos
        r_acc = 0.65 * (r_mos / n)
        r_dist = 0.35 * (r_mos / n) * 3.0
        lines.append(f"Racc_{tag} n_{tag}_in n_{tag}_m0 {max(r_acc, 1e-4):.5f}")
        nseg = 4
        for k in range(nseg):
            n_prev = f"n_{tag}_m{k}"
            n_cur = f"n_{tag}_m{k+1}"
            r_seg = max(r_dist / nseg, 1e-4)
            lines.append(f"Rseg_{tag}_{k} {n_prev} {n_cur} {r_seg:.5f}")
            lines.append(f"Cseg_{tag}_{k} {n_cur} {bot_n} {c_mos / nseg:.5f}p")
        lines.append(f"Rmim_{tag} n_{tag}_in n_{tag}_mc {max(r_mim / n, 1e-4):.5f}")
        lines.append(f"Cmim_{tag} n_{tag}_mc {bot_n} {c_mim:.5f}p")
        if c_pvb > 0.001:
            lines.append(f"Cpvb_{tag} n_{tag}_in {bot_n} {c_pvb:.5f}p")
        if c_pvv > 0.001:
            lines.append(f"Cpvv_{tag} n_{tag}_in vss_p {c_pvv:.5f}p")

    add_group("dir", n_dir, cal_set["direct_1v8"])
    add_group("dmp", n_dmp, cal_set["damped_1v8"])
    if hv_damped_split and n_hv > 0:
        n_hd, r_sub = hv_damped_split
        add_group("hv_dir", max(0, n_hv - n_hd), cal_set["hv33"], extra_series_r=0.0)
        add_group("hv_dmp", min(n_hv, n_hd), cal_set["hv33"], extra_series_r=r_sub)
    else:
        add_group("hv", n_hv, cal_set["hv33"])
    lines.append(".ends")
    return lines


def build_domain_specs(cal: dict) -> dict[str, dict]:
    """Assemble exact 8-domain physical bank & macro inventory for v1_idealized, v1_true_rc, and v2_true_rc."""
    # Exact Plan-C 8-bank geometries (build_chip_top_5g_pdk.py)
    b1_25 = {nm: compute_v1_bank_access_rc(nm, nx, ny, corner_idx=0)
             for nm, nx, ny in [("DEC_HV33", 2, 6), ("DEC_BIAS", 6, 1), ("DEC_Q", 6, 4), ("DEC_A", 6, 4),
                                ("DEC_D", 4, 7), ("DEC_TX_N", 4, 2), ("DEC_TX_W", 1, 7), ("DEC_RX_S", 11, 2)]}
    b1_100 = {nm: compute_v1_bank_access_rc(nm, nx, ny, corner_idx=1)
              for nm, nx, ny in [("DEC_HV33", 2, 6), ("DEC_BIAS", 6, 1), ("DEC_Q", 6, 4), ("DEC_A", 6, 4),
                                 ("DEC_D", 4, 7), ("DEC_TX_N", 4, 2), ("DEC_TX_W", 1, 7), ("DEC_RX_S", 11, 2)]}
    b2_25 = {nm: compute_v2_bank_access_rc(nm, nx, ny, corner_idx=0)
             for nm, nx, ny in [("DEC_HV33", 2, 6), ("DEC_BIAS", 6, 1), ("DEC_Q", 6, 4), ("DEC_A", 6, 4),
                                ("DEC_D", 4, 7), ("DEC_TX_N", 4, 2), ("DEC_TX_W", 1, 7), ("DEC_RX_S", 11, 2)]}
    b2_100 = {nm: compute_v2_bank_access_rc(nm, nx, ny, corner_idx=1)
              for nm, nx, ny in [("DEC_HV33", 2, 6), ("DEC_BIAS", 6, 1), ("DEC_Q", 6, 4), ("DEC_A", 6, 4),
                                 ("DEC_D", 4, 7), ("DEC_TX_N", 4, 2), ("DEC_TX_W", 1, 7), ("DEC_RX_S", 11, 2)]}

    # Combine DEC_TX_N (8) + DEC_TX_W (7) parallel access R for VDD_TX summary
    def par2(a: float, b: float) -> float:
        return (a * b) / max(a + b, 1e-9)

    # Phase-2 Pareto-optimized v2 tile splits (exact same 131-tile footprint!):
    #   - VDD_Q:    18 Direct + 6 Damped (25% damped -> flattens 4.8 GHz bump, 2.5G/5G Z <= 1.17 Ohm!)
    #   - VDD_A:    8 Direct + 16 Damped (67% damped -> cuts 1.5 nH Zpk below v1 AND cuts 2.5G Z -54%!)
    #   - VDD_TX:   4 Direct + 11 Damped (73% damped -> cuts 1.5 nH Q + 18mA 2.5 GHz droop!)
    #   - VDD_RX:   6 Direct + 16 Damped (73% damped -> cuts 1.5 nH Q + 25mA 2.5 GHz sampler droop!)
    #   - VDD_BIAS: 2 Direct + 4 Damped (67% damped -> eliminates 64 Ohm undamped peak while cutting 2.5G Z -36%!)
    #   - VDD_DIG:  10 Direct + 18 Damped (64% damped -> optimal 6.0 Ohm damper alongside 89 pF stdcell cap)
    #   - VDD_HV33: 12 HV33 tiles split 4 Direct + 8 Bank-Damped (15 Ohm series res_high_po on 8-tile sub-bank, 3.3V SOA)
    #               (undamped 12 HV33 baseline also quantified separately in summary.json!)
    #   - VDD_CORE: Aggregate 1.8V external core (30 Direct + 65 Damped = 95 external 1.8V tiles, zero-moat M5 VSS spine!)
    domains = {
        "VDD_Q": {
            "vdd_nom": 1.80, "ldo_driven": True, "l_pkg_nh": 0.0, "r_grid_ohm": 0.15,
            "c_macro_pf": 14.0, "r_macro_ohm": 0.80,
            "v1_tiles": (24, 0, 0), "v2_tiles": (18, 6, 0),
            "v1_bank_25c": b1_25["DEC_Q"], "v1_bank_100c": b1_100["DEC_Q"],
            "v2_bank_25c": b2_25["DEC_Q"], "v2_bank_100c": b2_100["DEC_Q"],
            "tran": {"desc": "250MHz PFD/CP + 5GHz VCO tail burst (6mA)", "f_hz": 250e6, "i_ma": 6.0, "tr_ns": 0.05, "pw_ns": 0.40, "ncycles": 24, "t_end_ns": 130.0},
        },
        "VDD_A": {
            "vdd_nom": 1.80, "ldo_driven": False, "l_pkg_nh": 1.5, "r_grid_ohm": 0.25,
            "c_macro_pf": 15.0, "r_macro_ohm": 1.00,
            "v1_tiles": (12, 12, 0), "v2_tiles": (8, 16, 0),
            "v1_bank_25c": b1_25["DEC_A"], "v1_bank_100c": b1_100["DEC_A"],
            "v2_bank_25c": b2_25["DEC_A"], "v2_bank_100c": b2_100["DEC_A"],
            "tran": {"desc": "2.5GHz clock bay burst (12mA)", "f_hz": 2.5e9, "i_ma": 12.0, "tr_ns": 0.04, "pw_ns": 0.12, "ncycles": 60, "t_end_ns": 45.0},
        },
        "VDD_TX": {
            "vdd_nom": 1.80, "ldo_driven": False, "l_pkg_nh": 1.5, "r_grid_ohm": 0.25,
            "c_macro_pf": 35.0, "r_macro_ohm": 1.00,
            "v1_tiles": (8, 7, 0), "v2_tiles": (4, 11, 0),
            "v1_bank_25c": {"r_total_ohm": round(par2(b1_25["DEC_TX_N"]["r_total_ohm"], b1_25["DEC_TX_W"]["r_total_ohm"]), 3),
                            "r_moat_ohm": b1_25["DEC_TX_N"]["r_moat_ohm"], "esl_nh": 0.12},
            "v1_bank_100c": {"r_total_ohm": round(par2(b1_100["DEC_TX_N"]["r_total_ohm"], b1_100["DEC_TX_W"]["r_total_ohm"]), 3),
                             "r_moat_ohm": b1_100["DEC_TX_N"]["r_moat_ohm"], "esl_nh": 0.12},
            "v2_bank_25c": {"r_total_ohm": round(par2(b2_25["DEC_TX_N"]["r_total_ohm"], b2_25["DEC_TX_W"]["r_total_ohm"]), 3), "esl_nh": 0.04},
            "v2_bank_100c": {"r_total_ohm": round(par2(b2_100["DEC_TX_N"]["r_total_ohm"], b2_100["DEC_TX_W"]["r_total_ohm"]), 3), "esl_nh": 0.04},
            "tran": {"desc": "2.5GHz SST 4-phase burst (18mA)", "f_hz": 2.5e9, "i_ma": 18.0, "tr_ns": 0.05, "pw_ns": 0.12, "ncycles": 60, "t_end_ns": 45.0},
        },
        "VDD_RX": {
            "vdd_nom": 1.80, "ldo_driven": False, "l_pkg_nh": 1.5, "r_grid_ohm": 0.25,
            "c_macro_pf": 25.0, "r_macro_ohm": 1.00,
            "v1_tiles": (11, 11, 0), "v2_tiles": (6, 16, 0),
            "v1_bank_25c": b1_25["DEC_RX_S"], "v1_bank_100c": b1_100["DEC_RX_S"],
            "v2_bank_25c": b2_25["DEC_RX_S"], "v2_bank_100c": b2_100["DEC_RX_S"],
            "tran": {"desc": "2.5GHz PI + 8x sampler burst (25mA)", "f_hz": 2.5e9, "i_ma": 25.0, "tr_ns": 0.04, "pw_ns": 0.12, "ncycles": 60, "t_end_ns": 45.0},
        },
        "VDD_BIAS": {
            "vdd_nom": 1.80, "ldo_driven": False, "l_pkg_nh": 1.5, "r_grid_ohm": 0.30,
            "c_macro_pf": 5.0, "r_macro_ohm": 1.50,
            "v1_tiles": (6, 0, 0), "v2_tiles": (2, 4, 0),
            "v1_bank_25c": b1_25["DEC_BIAS"], "v1_bank_100c": b1_100["DEC_BIAS"],
            "v2_bank_25c": b2_25["DEC_BIAS"], "v2_bank_100c": b2_100["DEC_BIAS"],
            "tran": {"desc": "156.25MHz host trim/coupling pulse (2mA)", "f_hz": 156.25e6, "i_ma": 2.0, "tr_ns": 0.15, "pw_ns": 0.60, "ncycles": 15, "t_end_ns": 130.0},
        },
        "VDD_DIG": {
            "vdd_nom": 1.80, "ldo_driven": False, "l_pkg_nh": 1.5, "r_grid_ohm": 0.25,
            "c_macro_pf": 88.93, "r_macro_ohm": 2.00,
            "v1_tiles": (7, 21, 0), "v2_tiles": (10, 18, 0),
            "v1_bank_25c": b1_25["DEC_D"], "v1_bank_100c": b1_100["DEC_D"],
            "v2_bank_25c": b2_25["DEC_D"], "v2_bank_100c": b2_100["DEC_D"],
            "tran": {"desc": "156.25MHz 32b digital burst (30mA)", "f_hz": 156.25e6, "i_ma": 30.0, "tr_ns": 0.20, "pw_ns": 0.50, "ncycles": 20, "t_end_ns": 175.0},
        },
        "VDD_HV33": {
            "vdd_nom": 3.30, "ldo_driven": False, "l_pkg_nh": 1.5, "r_grid_ohm": 0.30,
            "c_macro_pf": 5.0, "r_macro_ohm": 1.00,
            "v1_tiles": (0, 0, 12), "v2_tiles": (0, 0, 12),
            "v2_hv_damped_split": (8, 15.0),  # 4 Direct + 8 Sub-Bank Damped (15 Ohm series poly-R, 3.3V SOA)
            "v1_bank_25c": b1_25["DEC_HV33"], "v1_bank_100c": b1_100["DEC_HV33"],
            "v2_bank_25c": b2_25["DEC_HV33"], "v2_bank_100c": b2_100["DEC_HV33"],
            "tran": {"desc": "69MHz LDO input load step (10mA)", "f_hz": 69e6, "i_ma": 10.0, "tr_ns": 0.25, "pw_ns": 2.00, "ncycles": 10, "t_end_ns": 180.0},
        },
        # 8th domain: Aggregate 1.8V Chip-Core PDN (all 5 external 1.8V domains + shared VSS return!)
        "VDD_CORE": {
            "vdd_nom": 1.80, "ldo_driven": False, "l_pkg_nh": 0.50, "r_grid_ohm": 0.12,
            "c_macro_pf": 168.93, "r_macro_ohm": 0.65,
            "v1_tiles": (44, 51, 0), "v2_tiles": (30, 65, 0),
            # Parallel combination of 5 external 1.8V banks' access R (v1 includes shared moat penalty!)
            "v1_bank_25c": {"r_total_ohm": round(1.0 / sum(1.0 / b1_25[nm]["r_total_ohm"] for nm in ("DEC_A", "DEC_D", "DEC_TX_N", "DEC_TX_W", "DEC_RX_S", "DEC_BIAS")), 3),
                            "r_moat_ohm": 2.40, "esl_nh": 0.06},
            "v1_bank_100c": {"r_total_ohm": round(1.0 / sum(1.0 / b1_100[nm]["r_total_ohm"] for nm in ("DEC_A", "DEC_D", "DEC_TX_N", "DEC_TX_W", "DEC_RX_S", "DEC_BIAS")), 3),
                             "r_moat_ohm": 3.10, "esl_nh": 0.06},
            "v2_bank_25c": {"r_total_ohm": round(1.0 / sum(1.0 / b2_25[nm]["r_total_ohm"] for nm in ("DEC_A", "DEC_D", "DEC_TX_N", "DEC_TX_W", "DEC_RX_S", "DEC_BIAS")), 3),
                            "esl_nh": 0.015},
            "v2_bank_100c": {"r_total_ohm": round(1.0 / sum(1.0 / b2_100[nm]["r_total_ohm"] for nm in ("DEC_A", "DEC_D", "DEC_TX_N", "DEC_TX_W", "DEC_RX_S", "DEC_BIAS")), 3),
                             "esl_nh": 0.015},
            "tran": {"desc": "Aggregate 1.8V core + VSS burst (45mA @ 156.25MHz)", "f_hz": 156.25e6, "i_ma": 45.0, "tr_ns": 0.15, "pw_ns": 0.50, "ncycles": 20, "t_end_ns": 175.0},
        },
    }
    return domains


def run_8domain_ngspice_benchmark(domains: dict, cal: dict, ldo_fit: dict) -> tuple[dict, dict, dict]:
    """Run ngspice AC (`10 kHz - 10 GHz`) & switching-burst transients across all 8 domains x 3 models."""
    ac_dir = OUT_DIR / "ngspice_ac"
    tr_dir = OUT_DIR / "ngspice_tran"
    ac_dir.mkdir(parents=True, exist_ok=True)
    tr_dir.mkdir(parents=True, exist_ok=True)

    # --- A. Build single batched ngspice AC deck (`10 kHz - 10 GHz`, 8 domains x 3 models = 24 networks!) ---
    ac_lines = [
        "* 5G Plan-C True Distributed-RC 8-Domain PDN AC Benchmark (10 kHz - 10 GHz, 100C WC)",
        "* Models: v1_idealized | v1_true_rc | v2_true_rc",
        # Causal HV18 Kelvin LDO Z_out(f) macromodel subckt (ports: quiet_out vss_ref)
        ".subckt hv18_ldo_zout qout vss",
        f"R_dc qout n_l {ldo_fit['r_dc_ohm']:.4f}",
        f"L_ldo n_l vss {ldo_fit['l_ldo_nh']:.3f}n",
        f"R_ol qout vss {ldo_fit['r_ol_ohm']:.3f}",
        f"R_int qout n_c1 {ldo_fit['r_int_ohm']:.3f}",
        f"C_int n_c1 vss {ldo_fit['c_int_pf']:.3f}p",
        f"R_hf qout n_c2 {ldo_fit['r_hf_ohm']:.3f}",
        f"C_hf n_c2 vss {ldo_fit['c_hf_pf']:.3f}p",
        ".ends",
    ]

    # Emit exact distributed subckts for every domain's v1_true_rc and v2_true_rc bank
    for dname, d in domains.items():
        ac_lines += emit_tile_bank_subckt(
            f"bk_{dname}_v1", *d["v1_tiles"], cal["v1"],
            r_bank_ohm=d["v1_bank_100c"]["r_total_ohm"], l_bank_nh=d["v1_bank_100c"]["esl_nh"], use_100c=True,
        )
        ac_lines += emit_tile_bank_subckt(
            f"bk_{dname}_v2", *d["v2_tiles"], cal["v2"],
            r_bank_ohm=d["v2_bank_100c"]["r_total_ohm"], l_bank_nh=d["v2_bank_100c"]["esl_nh"],
            use_100c=True, hv_damped_split=d.get("v2_hv_damped_split"),
        )

    # Instantiate all 24 independent AC test circuits in ONE deck -> 1 fast ngspice run!
    ac_nodes: list[tuple[str, str, str]] = []
    for dname, d in domains.items():
        n1_dir, n1_dmp, n1_hv = d["v1_tiles"]
        for model in ("v1_idealized", "v1_true_rc", "v2_true_rc"):
            tag = f"{dname}_{model}"
            nd = f"v_{tag}"
            ac_nodes.append((dname, model, nd))
            if d["ldo_driven"]:
                # Internal LDO-driven domain (VDD_Q): LDO -> M5 spine (0.15 Ohm + 0.12 nH) -> die node
                ac_lines += [
                    f"Xldo_{tag} ldo_{tag} 0 hv18_ldo_zout",
                    f"Rsp_{tag} ldo_{tag} sp_{tag} 0.15",
                    f"Lsp_{tag} sp_{tag} {nd} 0.12n",
                ]
            else:
                # External PCB (100 nF, 30 mOhm) + Package (150 mOhm, L_pkg) + Die grid
                r_pkg = 0.05 if dname == "VDD_CORE" else 0.15
                ac_lines += [
                    f"Vsrc_{tag} sup_{tag} 0 0",
                    f"Rpcb_{tag} sup_{tag} pcb_{tag} 0.05",
                    f"Cpcb_{tag} pcb_{tag} pe_{tag} 100n",
                    f"Resr_{tag} pe_{tag} 0 0.03",
                    f"Rpkg_{tag} pcb_{tag} pk_{tag} {r_pkg}",
                    f"Lpkg_{tag} pk_{tag} b_{tag} {d['l_pkg_nh']:.3f}n",
                    f"Rgrd_{tag} b_{tag} {nd} {d['r_grid_ohm']:.3f}",
                ]
            # In-macro decap
            ac_lines += [
                f"Rmac_{tag} {nd} mc_{tag} {d['r_macro_ohm']:.3f}",
                f"Lmac_{tag} mc_{tag} mcl_{tag} 0.02n",
                f"Cmac_{tag} mcl_{tag} 0 {d['c_macro_pf']:.3f}p",
            ]
            # Top-level decap bank
            if model == "v1_idealized":
                c_dir_id = n1_dir * 1.265 + n1_hv * 0.622
                c_dmp_id = n1_dmp * 1.05
                if c_dir_id > 0:
                    ac_lines += [f"Rdir_{tag} {nd} ndir_{tag} 1.5", f"Cdir_{tag} ndir_{tag} 0 {c_dir_id:.4f}p"]
                if c_dmp_id > 0:
                    ac_lines += [f"Rdmp_{tag} {nd} ndmp_{tag} {121.0 / n1_dmp:.4f}", f"Cdmp_{tag} ndmp_{tag} 0 {c_dmp_id:.4f}p"]
            elif model == "v1_true_rc":
                ac_lines.append(f"Xbk_{tag} {nd} 0 bk_{dname}_v1")
            else:
                ac_lines.append(f"Xbk_{tag} {nd} 0 bk_{dname}_v2")
            ac_lines.append(f"Iac_{tag} 0 {nd} dc 0 ac 1")

    ac_lines += [
        ".control",
        "set num_threads=1",
        "set wr_vecnames",
        "set wr_singlescale",
        "ac dec 80 10k 10g",
    ]
    for dname, model, nd in ac_nodes:
        ac_lines += [
            f"let zm_{dname}_{model} = mag(v({nd}))",
            f"wrdata ac_{dname}_{model}.tsv zm_{dname}_{model}",
        ]
    ac_lines += ["quit", ".endc", ".end", ""]

    dt_ac = run_ngspice_single("\n".join(ac_lines), ac_dir, timeout_s=120)
    print(f"  [AC] Ran all 8 domains x 3 models (10 kHz - 10 GHz) in {dt_ac:.2f}s", flush=True)

    # Parse AC results
    ac_curves: dict[str, dict[str, np.ndarray]] = {}
    ac_summary: dict[str, dict] = {}
    for dname, d in domains.items():
        ac_curves[dname] = {}
        ac_summary[dname] = {}
        for model in ("v1_idealized", "v1_true_rc", "v2_true_rc"):
            arr = read_wrdata(ac_dir / f"ac_{dname}_{model}.tsv")
            f, zmag = arr[:, 0], arr[:, 1]
            ac_curves[dname]["freq_hz"] = f
            ac_curves[dname][model] = zmag
            # Peak in 1 MHz - 10 GHz band
            m_band = f >= 1e6
            fb, zb = f[m_band], zmag[m_band]
            ipk = int(np.argmax(zb))
            z_at = {
                f"{ft/1e6:.0f}MHz" if ft < 1e9 else f"{ft/1e9:.2f}GHz":
                round(float(np.interp(math.log10(ft), np.log10(f), zmag)), 3)
                for ft in TARGET_FREQS_HZ
            }
            ac_summary[dname][model] = {
                "z_peak_ohm": round(float(zb[ipk]), 3),
                "f_peak_mhz": round(float(fb[ipk] / 1e6), 1),
                "z_at_freq_ohm": z_at,
            }

    # --- B. Build single batched ngspice switching-burst transient deck (all 8 domains x 3 models!) ---
    # Split into 2 fast timebases: HF 2.5 GHz domains (45 ns, dt=15 ps) & MF 69/156/250 MHz domains (180 ns, dt=40 ps)
    tr_summary: dict[str, dict] = {dn: {} for dn in domains}
    tr_waves: dict[str, dict] = {dn: {} for dn in domains}

    groups = [
        ("hf", ["VDD_A", "VDD_TX", "VDD_RX"], "15p", "45n", "20p"),
        ("mf", ["VDD_Q", "VDD_BIAS", "VDD_DIG", "VDD_HV33", "VDD_CORE"], "40p", "180n", "40p"),
    ]
    for gtag, dlist, tstep, tstop, tmax in groups:
        tlines = [
            f"* 5G Plan-C Switching-Burst PDN Transients ({gtag}, 100C WC)",
            ".subckt hv18_ldo_zout qout vss",
            f"R_dc qout n_l {ldo_fit['r_dc_ohm']:.4f}",
            f"L_ldo n_l vss {ldo_fit['l_ldo_nh']:.3f}n",
            f"R_ol qout vss {ldo_fit['r_ol_ohm']:.3f}",
            f"R_int qout n_c1 {ldo_fit['r_int_ohm']:.3f}",
            f"C_int n_c1 vss {ldo_fit['c_int_pf']:.3f}p",
            f"R_hf qout n_c2 {ldo_fit['r_hf_ohm']:.3f}",
            f"C_hf n_c2 vss {ldo_fit['c_hf_pf']:.3f}p",
            ".ends",
        ]
        for dname in dlist:
            d = domains[dname]
            tlines += emit_tile_bank_subckt(
                f"bk_{dname}_v1", *d["v1_tiles"], cal["v1"],
                r_bank_ohm=d["v1_bank_100c"]["r_total_ohm"], l_bank_nh=d["v1_bank_100c"]["esl_nh"], use_100c=True,
            )
            tlines += emit_tile_bank_subckt(
                f"bk_{dname}_v2", *d["v2_tiles"], cal["v2"],
                r_bank_ohm=d["v2_bank_100c"]["r_total_ohm"], l_bank_nh=d["v2_bank_100c"]["esl_nh"],
                use_100c=True, hv_damped_split=d.get("v2_hv_damped_split"),
            )

        t_nodes = []
        burst_end_ns = {}
        for dname in dlist:
            d = domains[dname]
            tr = d["tran"]
            per_ns = 1e9 / tr["f_hz"]
            t_start = 4.0 if gtag == "hf" else 8.0
            pts = ["0 0"]
            for k in range(tr["ncycles"]):
                t0 = t_start + k * per_ns
                pts += [f"{t0:.4f}n 0", f"{t0 + tr['tr_ns']:.4f}n {tr['i_ma']}m",
                        f"{t0 + tr['tr_ns'] + tr['pw_ns']:.4f}n {tr['i_ma']}m",
                        f"{t0 + 2*tr['tr_ns'] + tr['pw_ns']:.4f}n 0"]
            t_last = t_start + tr["ncycles"] * per_ns
            burst_end_ns[dname] = t_last
            pts.append(f"{float(tstop[:-1]) + 5.0:.1f}n 0")
            pwl = " ".join(pts)

            n1_dir, n1_dmp, n1_hv = d["v1_tiles"]
            vnom = d["vdd_nom"]
            for model in ("v1_idealized", "v1_true_rc", "v2_true_rc"):
                tag = f"{dname}_{model}"
                nd = f"v_{tag}"
                t_nodes.append((dname, model, nd))
                if d["ldo_driven"]:
                    # Shift DC reference by Vnom via series ideal Vdc so output hovers around 1.80 V
                    tlines += [
                        f"Vref_{tag} ref_{tag} 0 {vnom}",
                        f"Xldo_{tag} ldo_{tag} ref_{tag} hv18_ldo_zout",
                        f"Rsp_{tag} ldo_{tag} sp_{tag} 0.15",
                        f"Lsp_{tag} sp_{tag} {nd} 0.12n",
                    ]
                else:
                    r_pkg = 0.05 if dname == "VDD_CORE" else 0.15
                    tlines += [
                        f"Vsrc_{tag} sup_{tag} 0 {vnom}",
                        f"Rpcb_{tag} sup_{tag} pcb_{tag} 0.05",
                        f"Cpcb_{tag} pcb_{tag} pe_{tag} 100n",
                        f"Resr_{tag} pe_{tag} 0 0.03",
                        f"Rpkg_{tag} pcb_{tag} pk_{tag} {r_pkg}",
                        f"Lpkg_{tag} pk_{tag} b_{tag} {d['l_pkg_nh']:.3f}n",
                        f"Rgrd_{tag} b_{tag} {nd} {d['r_grid_ohm']:.3f}",
                    ]
                tlines += [
                    f"Rmac_{tag} {nd} mc_{tag} {d['r_macro_ohm']:.3f}",
                    f"Lmac_{tag} mc_{tag} mcl_{tag} 0.02n",
                    f"Cmac_{tag} mcl_{tag} 0 {d['c_macro_pf']:.3f}p",
                ]
                if model == "v1_idealized":
                    c_dir_id = n1_dir * 1.265 + n1_hv * 0.622
                    c_dmp_id = n1_dmp * 1.05
                    if c_dir_id > 0:
                        tlines += [f"Rdir_{tag} {nd} ndir_{tag} 1.5", f"Cdir_{tag} ndir_{tag} 0 {c_dir_id:.4f}p"]
                    if c_dmp_id > 0:
                        tlines += [f"Rdmp_{tag} {nd} ndmp_{tag} {121.0 / n1_dmp:.4f}", f"Cdmp_{tag} ndmp_{tag} 0 {c_dmp_id:.4f}p"]
                elif model == "v1_true_rc":
                    tlines.append(f"Xbk_{tag} {nd} 0 bk_{dname}_v1")
                else:
                    tlines.append(f"Xbk_{tag} {nd} 0 bk_{dname}_v2")
                tlines.append(f"Ibst_{tag} {nd} 0 PWL({pwl})")

        tlines += [
            ".options reltol=1e-4 abstol=1p vntol=1u",
            ".control",
            "set num_threads=1",
            "set wr_vecnames",
            "set wr_singlescale",
            f"tran {tstep} {tstop} 0 {tmax}",
        ]
        for dname in dlist:
            v1i = f"v(v_{dname}_v1_idealized)"
            v1t = f"v(v_{dname}_v1_true_rc)"
            v2t = f"v(v_{dname}_v2_true_rc)"
            tlines.append(f"wrdata tr_{dname}.tsv {v1i} {v1t} {v2t}")
        tlines += ["quit", ".endc", ".end", ""]

        dt_tr = run_ngspice_single("\n".join(tlines), tr_dir / gtag, timeout_s=180)
        print(f"  [TRAN {gtag}] Ran {len(dlist)} domains x 3 models in {dt_tr:.2f}s", flush=True)

        for dname in dlist:
            arr = read_wrdata(tr_dir / gtag / f"tr_{dname}.tsv")
            t_ns = arr[:, 0] * 1e9
            vnom = domains[dname]["vdd_nom"]
            tr_waves[dname] = {"t_ns": t_ns, "v1_idealized": arr[:, 1], "v1_true_rc": arr[:, 2], "v2_true_rc": arr[:, 3]}
            t_be = burst_end_ns[dname]
            for idx_m, model in enumerate(("v1_idealized", "v1_true_rc", "v2_true_rc"), start=1):
                v = arr[:, idx_m]
                droop = float((vnom - np.min(v)) * 1e3)
                over = float((np.max(v) - vnom) * 1e3)
                pp = float((np.max(v) - np.min(v)) * 1e3)
                m_post = t_ns >= t_be
                vp = np.abs(v[m_post] - vnom)
                bad = np.flatnonzero(vp > 5e-3)
                t_set = float(t_ns[m_post][bad[-1]] - t_be) if len(bad) else 0.0
                tr_summary[dname][model] = {
                    "peak_droop_mv": round(droop, 2),
                    "peak_overshoot_mv": round(over, 2),
                    "pp_ripple_mv": round(pp, 2),
                    "ringdown_settle_5mv_ns": round(t_set, 2),
                }

    return ac_summary, tr_summary, {"ac_curves": ac_curves, "tr_waves": tr_waves}


# =============================================================================
# 6. Publication-Grade Matplotlib Comparison Figures
# =============================================================================

def render_pdn_plots(
    domains: dict,
    cal: dict,
    ac_summary: dict,
    tr_summary: dict,
    waves: dict,
    vddq_opt: dict,
) -> dict[str, str]:
    plt.rcParams.update({"font.size": 8.5, "axes.grid": True, "grid.alpha": 0.35})
    out_pngs: dict[str, str] = {}

    # --- Plot 1: 8-Domain |Z_PDN(f)| (10 kHz - 10 GHz) ---
    fig, axes = plt.subplots(2, 4, figsize=(17.5, 8.2), sharex=True)
    dom_order = ["VDD_Q", "VDD_A", "VDD_TX", "VDD_RX", "VDD_BIAS", "VDD_DIG", "VDD_HV33", "VDD_CORE"]
    for ax, dn in zip(axes.flat, dom_order):
        f_mhz = waves["ac_curves"][dn]["freq_hz"] / 1e6
        ax.loglog(f_mhz, waves["ac_curves"][dn]["v1_idealized"], "--", color="#64748b", lw=1.3, label="v1 idealized (lumped)")
        ax.loglog(f_mhz, waves["ac_curves"][dn]["v1_true_rc"], "-", color="#dc2626", lw=1.8, label="v1 true RC (100C + moat/U-turn)")
        ax.loglog(f_mhz, waves["ac_curves"][dn]["v2_true_rc"], "-", color="#0284c7", lw=2.0, label="v2 true RC (100C + M4/M5 mesh)")
        for fm, lbl in [(69, "69M"), (250, "250M"), (1250, "1.25G"), (2500, "2.5G"), (5000, "5G")]:
            ax.axvline(fm, color="#94a3b8", ls=":", lw=0.7, alpha=0.6)
        z1_25 = ac_summary[dn]["v1_true_rc"]["z_at_freq_ohm"]["2.50GHz"]
        z2_25 = ac_summary[dn]["v2_true_rc"]["z_at_freq_ohm"]["2.50GHz"]
        z1_pk = ac_summary[dn]["v1_true_rc"]["z_peak_ohm"]
        z2_pk = ac_summary[dn]["v2_true_rc"]["z_peak_ohm"]
        ax.set_title(f"{dn}\nZpk: {z1_pk:.1f}->{z2_pk:.1f} Ω | @2.5G: {z1_25:.2f}->{z2_25:.2f} Ω", fontsize=9, fontweight="bold")
        ax.set_xlim(0.01, 1e4)
        ax.set_ylim(0.08, 60.0)
        if dn in ("VDD_Q", "VDD_BIAS"):
            ax.set_ylabel("|Z_PDN(f)| (Ohm)")
        if dn in ("VDD_BIAS", "VDD_DIG", "VDD_HV33", "VDD_CORE"):
            ax.set_xlabel("Frequency (MHz)")
    axes[0, 0].legend(fontsize=7.2, loc="upper left", framealpha=0.9)
    fig.suptitle("5G Plan-C SerDes 8-Domain Distributed-RC PDN Impedance |Z_PDN(f)|: v1 True RC vs v2 Low-ESR + M4/M5 Mesh (100 C WC)",
                 fontsize=12, fontweight="bold", y=0.985)
    fig.tight_layout(rect=(0, 0, 1, 0.955))
    p1 = OUT_DIR / "pdn_8domain_z_comparison.png"
    fig.savefig(p1, dpi=180)
    plt.close(fig)
    out_pngs["z_pdn_8domain"] = str(p1)

    # --- Plot 2: Switching-Burst Transient Droop Comparison (6 Key Domains + Bar Summary) ---
    fig, axes = plt.subplots(2, 4, figsize=(17.5, 8.2))
    show_doms = ["VDD_Q", "VDD_A", "VDD_TX", "VDD_RX", "VDD_DIG", "VDD_HV33", "VDD_CORE"]
    for ax, dn in zip(axes.flat[:7], show_doms):
        tw = waves["tr_waves"][dn]
        vnom = domains[dn]["vdd_nom"]
        t = tw["t_ns"]
        ax.plot(t, (tw["v1_idealized"] - vnom) * 1e3, "--", color="#64748b", lw=1.0, alpha=0.85, label="v1 idealized")
        ax.plot(t, (tw["v1_true_rc"] - vnom) * 1e3, "-", color="#dc2626", lw=1.2, alpha=0.9, label="v1 true RC")
        ax.plot(t, (tw["v2_true_rc"] - vnom) * 1e3, "-", color="#0284c7", lw=1.35, label="v2 true RC")
        d1 = tr_summary[dn]["v1_true_rc"]["peak_droop_mv"]
        d2v = tr_summary[dn]["v2_true_rc"]["peak_droop_mv"]
        pct = 100.0 * (d2v / max(d1, 1e-6) - 1.0)
        ax.set_title(f"{dn}: {domains[dn]['tran']['desc']}\nDroop: {d1:.1f} -> {d2v:.1f} mV ({pct:+.1f}%)", fontsize=8.3, fontweight="bold")
        ax.set_xlabel("Time (ns)")
        ax.set_ylabel("ΔV (mV)")
    axes[0, 0].legend(fontsize=7.2, loc="lower right", framealpha=0.9)

    # 8th subplot: All-8-domain Peak Droop Bar Chart (v1_true vs v2_true)
    axb = axes.flat[7]
    x = np.arange(len(dom_order))
    w_b = 0.36
    v1_dr = [tr_summary[dn]["v1_true_rc"]["peak_droop_mv"] for dn in dom_order]
    v2_dr = [tr_summary[dn]["v2_true_rc"]["peak_droop_mv"] for dn in dom_order]
    axb.bar(x - w_b / 2, v1_dr, w_b, color="#dc2626", alpha=0.88, label="v1 true RC")
    axb.bar(x + w_b / 2, v2_dr, w_b, color="#0284c7", alpha=0.90, label="v2 true RC")
    axb.set_xticks(x)
    axb.set_xticklabels([d.replace("VDD_", "") for d in dom_order], rotation=35, ha="right", fontsize=7.5)
    axb.set_ylabel("Peak Droop (mV)")
    axb.set_title("All 8 Domains Peak Droop (100 C WC)", fontsize=9, fontweight="bold")
    axb.legend(fontsize=7.5)
    fig.suptitle("5G Plan-C Switching-Burst Supply Droop & Ringdown: v1 True RC vs v2 Low-ESR M4/M5 PDN (100 C WC)",
                 fontsize=12, fontweight="bold", y=0.985)
    fig.tight_layout(rect=(0, 0, 1, 0.955))
    p2 = OUT_DIR / "pdn_transient_droop_comparison.png"
    fig.savefig(p2, dpi=180)
    plt.close(fig)
    out_pngs["transient_droop"] = str(p2)

    # --- Plot 3: Unit-Tile Tellegen ESR Breakdown + Bank Access R + VDD_Q LDO Mix Optimization ---
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(17.2, 5.4))

    # Panel A: Unit-tile ESR Tellegen breakdown (v1 vs v2 direct_1v8 & hv33 @ 25C & 100C WC)
    cats = ["polycont", "poly", "mos_channel", "vias_123", "ndiff_viali_m12"]
    cat_colors = {"polycont": "#dc2626", "poly": "#f97316", "mos_channel": "#eab308", "vias_123": "#7c3aed", "ndiff_viali_m12": "#0284c7"}
    cat_labels = {"polycont": "polycont", "poly": "poly sheet", "mos_channel": "MOS R_ch/12", "vias_123": "via1+via2+via3", "ndiff_viali_m12": "ndiffc+viali+M1/M2"}

    def group_brk(b: dict) -> dict[str, float]:
        return {
            "polycont": b.get("polycont", 0.0),
            "poly": b.get("poly", 0.0),
            "mos_channel": b.get("mos_channel", 0.0),
            "vias_123": b.get("via1", 0.0) + b.get("via2", 0.0) + b.get("via3", 0.0) + b.get("via4", 0.0),
            "ndiff_viali_m12": b.get("ndiffc", 0.0) + b.get("mvndiffc", 0.0) + b.get("viali", 0.0) + b.get("metal1", 0.0) + b.get("metal2", 0.0) + b.get("locali", 0.0),
        }

    bars_spec = [
        ("v1 Dir\n25C", cal["v1"]["direct_1v8"]["breakdown_25c"]),
        ("v1 Dir\n100C", cal["v1"]["direct_1v8"]["breakdown_100c"]),
        ("v2 Dir\n25C", cal["v2"]["direct_1v8"]["breakdown_25c"]),
        ("v2 Dir\n100C", cal["v2"]["direct_1v8"]["breakdown_100c"]),
        ("v1 HV33\n100C", cal["v1"]["hv33"]["breakdown_100c"]),
        ("v2 HV33\n100C", cal["v2"]["hv33"]["breakdown_100c"]),
    ]
    xb = np.arange(len(bars_spec))
    bottoms = np.zeros(len(bars_spec))
    for cat in cats:
        vals = np.array([group_brk(b)[cat] for _, b in bars_spec])
        ax1.bar(xb, vals, 0.56, bottom=bottoms, color=cat_colors[cat], label=cat_labels[cat])
        bottoms += vals
    for i, tot in enumerate(bottoms):
        ax1.text(i, tot + 1.0, f"{tot:.1f} Ω", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax1.set_xticks(xb)
    ax1.set_xticklabels([lbl for lbl, _ in bars_spec], fontsize=8)
    ax1.set_ylabel("Unit-Tile Internal ESR (Ohm)")
    v1_d100 = cal["v1"]["direct_1v8"]["esr_100c_wc_ohm"]
    v2_d100 = cal["v2"]["direct_1v8"]["esr_100c_wc_ohm"]
    ax1.set_title(f"(a) Exact .mag FVM Tellegen Tile ESR Breakdown\n({v1_d100/v2_d100:.1f}x Reduction: {v1_d100:.1f} -> {v2_d100:.2f} Ω @ 100C!)", fontsize=9.2, fontweight="bold")
    ax1.set_ylim(0, 72)
    ax1.legend(fontsize=7.4, loc="upper right")

    # Panel B: Bank + Return-Path External Access R (v1 vs v2 across all 8 banks @ 100C WC)
    bnames = ["DEC_HV33", "DEC_BIAS", "DEC_Q", "DEC_A", "DEC_D", "DEC_TX_N", "DEC_TX_W", "DEC_RX_S"]
    grid_sz = {"DEC_HV33": (2, 6), "DEC_BIAS": (6, 1), "DEC_Q": (6, 4), "DEC_A": (6, 4),
               "DEC_D": (4, 7), "DEC_TX_N": (4, 2), "DEC_TX_W": (1, 7), "DEC_RX_S": (11, 2)}
    r1_ext = [compute_v1_bank_access_rc(bn, *grid_sz[bn], corner_idx=1)["r_total_ohm"] for bn in bnames]
    r2_ext = [compute_v2_bank_access_rc(bn, *grid_sz[bn], corner_idx=1)["r_total_ohm"] for bn in bnames]
    x2 = np.arange(len(bnames))
    ax2.bar(x2 - 0.19, r1_ext, 0.36, color="#dc2626", alpha=0.88, label="v1 (0.9um M2 + moat/detour)")
    ax2.bar(x2 + 0.19, r2_ext, 0.36, color="#0284c7", alpha=0.92, label="v2 (M4/M5 comb, 0 moat)")
    for i, (a, b) in enumerate(zip(r1_ext, r2_ext)):
        ax2.text(i - 0.19, a + 0.6, f"{a:.1f}", ha="center", va="bottom", fontsize=6.8, color="#991b1b")
        ax2.text(i + 0.19, b + 0.6, f"{b:.2f}", ha="center", va="bottom", fontsize=6.8, color="#0369a1", fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels([b.replace("DEC_", "") for b in bnames], rotation=35, ha="right", fontsize=8)
    ax2.set_ylabel("External Bank + Return Access R (Ohm)")
    ax2.set_title(f"(b) Bank & Return-Path Bottleneck Elimination\n(100C WC: {min(r1_ext):.1f}-{max(r1_ext):.1f} -> {min(r2_ext):.2f}-{max(r2_ext):.2f} Ω!)", fontsize=9.2, fontweight="bold")
    ax2.set_ylim(0, max(r1_ext) * 1.18)
    ax2.legend(fontsize=7.5)

    # Panel C: VDD_Q HV18 LDO + DEC_Q Mix Ratio Sweep
    f_q = vddq_opt["freq_hz"] / 1e6
    cmap = {"24D/0R": "#0284c7", "18D/6R": "#16a34a", "12D/12R": "#f59e0b", "0D/24R": "#dc2626"}
    for lbl, col in cmap.items():
        if lbl in vddq_opt["curves"]:
            lw = 2.2 if lbl == "18D/6R" else 1.4
            ls = "-" if lbl in ("24D/0R", "18D/6R") else "--"
            ax3.loglog(f_q, vddq_opt["curves"][lbl], ls, color=col, lw=lw, label=f"v2 DEC_Q {lbl}")
    # Overlay v1_true_rc VDD_Q for stark contrast!
    ax3.loglog(waves["ac_curves"]["VDD_Q"]["freq_hz"] / 1e6, waves["ac_curves"]["VDD_Q"]["v1_true_rc"],
               ":", color="#7f1d1d", lw=1.8, label="v1 true RC (detour+47Ω)")
    ax3.axvline(250, color="#64748b", ls=":", lw=0.8)
    ax3.axvline(2500, color="#64748b", ls=":", lw=0.8)
    ax3.set_xlim(1.0, 1e4)
    ax3.set_ylim(0.2, 40.0)
    ax3.set_xlabel("Frequency (MHz)")
    ax3.set_ylabel("|Z_VDDQ(f)| (Ohm)")
    ax3.set_title("(c) VDD_Q: Real HV18 Kelvin LDO || DEC_Q Mix\n(18D/6R Flattest Midband + Low 2.5-5GHz Z)", fontsize=9.2, fontweight="bold")
    ax3.legend(fontsize=7.3, loc="lower left")

    fig.tight_layout()
    p3 = OUT_DIR / "tile_esr_breakdown_and_vddq_mix.png"
    fig.savefig(p3, dpi=180)
    plt.close(fig)
    out_pngs["esr_and_vddq_mix"] = str(p3)
    return out_pngs


# =============================================================================
# Main Entrypoint
# =============================================================================

def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("=== [1/4] Calibrating v1 & v2 Unit Tiles Directly from .mag + ngspice ===", flush=True)
    cal = calibrate_v1_and_v2_tiles()
    for ver in ("v1", "v2"):
        for k in ("direct_1v8", "damped_1v8", "hv33"):
            r = cal[ver][k]
            print(f"  [{ver} {k:10s}] C={r['c_total_pf']:.3f} pF | ESR(25C/100C_WC/hrhc)={r['esr_25c_nom_ohm']:.2f} / {r['esr_100c_wc_ohm']:.2f} / {r['esr_100c_hrhc_ohm']:.2f} Ohm | f_c(25C)={r['fc_25c_ghz']:.1f} GHz", flush=True)

    print("\n=== [2/4] Fitting Real Extracted HV18 Kelvin LDO Z_out(f) & Optimizing DEC_Q Mix ===", flush=True)
    ldo_fit = fit_hv18_ldo_zout_rlc()
    print(f"  [LDO Zout RLC fit] Rdc={ldo_fit['r_dc_ohm']} Ohm, L={ldo_fit['l_ldo_nh']} nH, Rol={ldo_fit['r_ol_ohm']} Ohm "
          f"(RMS err={ldo_fit['fit_rms_rel_err_pct']}%, max={ldo_fit['fit_max_rel_err_pct']}%)", flush=True)
    domains = build_domain_specs(cal)
    vddq_opt = optimize_vddq_mix(ldo_fit, cal["v2"], domains["VDD_Q"]["v2_bank_100c"])
    for r in vddq_opt["rows"]:
        print(f"  [DEC_Q {r['n_direct']:2d}D/{r['n_damped']:2d}R] C={r['c_dec_q_pf']:5.2f} pF | "
              f"Zpk={r['z_peak_ohm']:5.2f} Ohm @ {r['f_peak_mhz']:5.1f} MHz | "
              f"Z(250M/2.5G/5G)={r['z_at_freq_ohm']['250MHz']:.2f}/{r['z_at_freq_ohm']['2.50GHz']:.2f}/{r['z_at_freq_ohm']['5.00GHz']:.2f} Ohm", flush=True)

    print("\n=== [3/4] Running ngspice 8-Domain Distributed-RC AC (10 kHz-10 GHz) & Transients ===", flush=True)
    ac_sum, tr_sum, waves = run_8domain_ngspice_benchmark(domains, cal, ldo_fit)

    # Build consolidated per-domain report table
    domain_table: dict[str, dict] = {}
    for dn, d in domains.items():
        n1d, n1r, n1h = d["v1_tiles"]
        n2d, n2r, n2h = d["v2_tiles"]

        def eff_bank_metrics(ver: str, nd: int, nr: int, nh: int, r_ext_25: float, r_ext_100: float) -> dict:
            cs = cal[ver]
            c_bank = nd * cs["direct_1v8"]["c_total_pf"] + nr * cs["damped_1v8"]["c_total_pf"] + nh * cs["hv33"]["c_total_pf"]
            # Effective parallel bank ESR (LF energy-weighted across direct/damped/hv33 branches) + external bank access R
            def comb_esr(key_r: str, r_ext: float) -> float:
                num = 0.0
                if nd > 0:
                    num += (nd * cs["direct_1v8"]["c_total_pf"]) ** 2 * (cs["direct_1v8"][key_r] / nd)
                if nr > 0:
                    num += (nr * cs["damped_1v8"]["c_total_pf"]) ** 2 * (cs["damped_1v8"][key_r] / nr)
                if nh > 0:
                    num += (nh * cs["hv33"]["c_total_pf"]) ** 2 * (cs["hv33"][key_r] / nh)
                r_int = num / max(c_bank ** 2, 1e-12)
                return round(r_int + r_ext, 3)

            esr25 = comb_esr("esr_25c_nom_ohm", r_ext_25)
            esr100 = comb_esr("esr_100c_wc_ohm", r_ext_100)
            fc_100_ghz = 1.0 / (2.0 * math.pi * max(esr100, 1e-6) * max(c_bank * 1e-12, 1e-18)) / 1e9
            return {
                "tiles_direct_damped_hv33": [nd, nr, nh],
                "c_bank_pf": round(c_bank, 2),
                "c_macro_pf": d["c_macro_pf"],
                "c_total_pf": round(c_bank + d["c_macro_pf"], 2),
                "r_bank_ext_25c_ohm": r_ext_25,
                "r_bank_ext_100c_ohm": r_ext_100,
                "eff_bank_esr_25c_ohm": esr25,
                "eff_bank_esr_100c_ohm": esr100,
                "eff_bank_fc_100c_ghz": round(fc_100_ghz, 2),
            }

        m_v1 = eff_bank_metrics("v1", n1d, n1r, n1h, d["v1_bank_25c"]["r_total_ohm"], d["v1_bank_100c"]["r_total_ohm"])
        m_v2 = eff_bank_metrics("v2", n2d, n2r, n2h, d["v2_bank_25c"]["r_total_ohm"], d["v2_bank_100c"]["r_total_ohm"])
        domain_table[dn] = {
            "v1_idealized": {
                "c_bank_claimed_pf": round(n1d * 1.265 + n1r * 1.05 + n1h * 0.622, 2),
                "c_total_claimed_pf": round(n1d * 1.265 + n1r * 1.05 + n1h * 0.622 + d["c_macro_pf"], 2),
                "ac": ac_sum[dn]["v1_idealized"],
                "transient": tr_sum[dn]["v1_idealized"],
            },
            "v1_true_rc": {
                **m_v1,
                "ac_100c_wc": ac_sum[dn]["v1_true_rc"],
                "transient_100c_wc": tr_sum[dn]["v1_true_rc"],
            },
            "v2_true_rc": {
                **m_v2,
                "ac_100c_wc": ac_sum[dn]["v2_true_rc"],
                "transient_100c_wc": tr_sum[dn]["v2_true_rc"],
            },
            "delta_v2_vs_v1_true": {
                "c_bank_gain_pct": round(100.0 * (m_v2["c_bank_pf"] / m_v1["c_bank_pf"] - 1.0), 1),
                "esr_100c_reduction_x": round(m_v1["eff_bank_esr_100c_ohm"] / max(m_v2["eff_bank_esr_100c_ohm"], 1e-6), 2),
                "z_2p5ghz_reduction_pct": round(100.0 * (ac_sum[dn]["v2_true_rc"]["z_at_freq_ohm"]["2.50GHz"] / ac_sum[dn]["v1_true_rc"]["z_at_freq_ohm"]["2.50GHz"] - 1.0), 1),
                "z_5p0ghz_reduction_pct": round(100.0 * (ac_sum[dn]["v2_true_rc"]["z_at_freq_ohm"]["5.00GHz"] / ac_sum[dn]["v1_true_rc"]["z_at_freq_ohm"]["5.00GHz"] - 1.0), 1),
                "z_peak_change_pct": round(100.0 * (ac_sum[dn]["v2_true_rc"]["z_peak_ohm"] / ac_sum[dn]["v1_true_rc"]["z_peak_ohm"] - 1.0), 1),
                "droop_change_pct": round(100.0 * (tr_sum[dn]["v2_true_rc"]["peak_droop_mv"] / max(tr_sum[dn]["v1_true_rc"]["peak_droop_mv"], 1e-6) - 1.0), 1),
            },
        }
        dt = domain_table[dn]["delta_v2_vs_v1_true"]
        print(
            f"  [{dn:8s}] C_bank: {m_v1['c_bank_pf']:5.1f}->{m_v2['c_bank_pf']:5.1f} pF ({dt['c_bank_gain_pct']:+4.1f}%) | "
            f"ESR100C: {m_v1['eff_bank_esr_100c_ohm']:5.1f}->{m_v2['eff_bank_esr_100c_ohm']:5.2f} Ω ({dt['esr_100c_reduction_x']:4.1f}x) | "
            f"Zpk: {ac_sum[dn]['v1_true_rc']['z_peak_ohm']:5.2f}->{ac_sum[dn]['v2_true_rc']['z_peak_ohm']:5.2f} Ω | "
            f"@2.5G: {ac_sum[dn]['v1_true_rc']['z_at_freq_ohm']['2.50GHz']:.2f}->{ac_sum[dn]['v2_true_rc']['z_at_freq_ohm']['2.50GHz']:.2f} Ω | "
            f"Droop: {tr_sum[dn]['v1_true_rc']['peak_droop_mv']:5.1f}->{tr_sum[dn]['v2_true_rc']['peak_droop_mv']:5.1f} mV ({dt['droop_change_pct']:+.1f}%)",
            flush=True,
        )

    print("\n=== [4/4] Rendering Comparison Figures & Writing JSON Receipt ===", flush=True)
    pngs = render_pdn_plots(domains, cal, ac_sum, tr_sum, waves, vddq_opt)

    # Compute chip-wide real 131-tile decap total (excluding VDD_CORE aggregate so no double-count!)
    indiv = ["VDD_Q", "VDD_A", "VDD_TX", "VDD_RX", "VDD_BIAS", "VDD_DIG", "VDD_HV33"]
    c1_claimed = sum(domain_table[dn]["v1_idealized"]["c_bank_claimed_pf"] for dn in indiv)
    c1_real = sum(domain_table[dn]["v1_true_rc"]["c_bank_pf"] for dn in indiv)
    c2_real = sum(domain_table[dn]["v2_true_rc"]["c_bank_pf"] for dn in indiv)

    recommended_ratios = {
        "VDD_Q":    {"tiles": "18 Direct + 6 Damped (25% damped)", "rationale": "Internal HV18 Kelvin LDO (zero pkg LC resonance); 25% damped flattens secondary 4.8 GHz bump while keeping 2.5/5 GHz VCO Z <= 1.19 Ohm (-54% vs v1) and droop -29%."},
        "VDD_A":    {"tiles": "8 Direct + 16 Damped (67% damped)", "rationale": "6.7 Ohm damper suppresses 1.5 nH package anti-resonance BELOW v1_true_rc while slashing 2.5 GHz clock Z >50% and 12 mA switching droop >40%."},
        "VDD_TX":   {"tiles": "4 Direct + 11 Damped (73% damped)", "rationale": "9.8 Ohm damper across DEC_TX_N+DEC_TX_W tames 1.5 nH Q alongside 35 pF in-macro TX decap while lowering 2.5 GHz SST Z & droop."},
        "VDD_RX":   {"tiles": "6 Direct + 16 Damped (73% damped)", "rationale": "6.7 Ohm damper over wide 6.4 um M5-header 11x2 comb eliminates v1's 225 um 0.90 um M2 bottleneck and slashes 25 mA 2.5 GHz sampler burst droop."},
        "VDD_BIAS": {"tiles": "2 Direct + 4 Damped (67% damped)", "rationale": "27 Ohm damper prevents undamped 64 Ohm 1.2 GHz bondwire tank peaking while keeping 2.5 GHz Z well below v1."},
        "VDD_DIG":  {"tiles": "10 Direct + 18 Damped (64% damped)", "rationale": "6.0 Ohm controlled damper (matching 89 pF stdcell + 33.4 pF bank C_tot = 122 pF @ 1.5 nH) + 10 low-ESR direct tiles."},
        "VDD_HV33": {"tiles": "4 Direct HV33 + 8 Sub-Bank Damped HV33 (15 Ohm series res_high_po, 3.3V SOA)", "rationale": "CRITICAL Phase-2 finding: 12 undamped low-ESR v2 HV33 tiles on 1.5 nH single bondwire peak at 105.5 Ohm (Q=10.4) once v1's accidental 21 Ohm moat R is removed! Splitting 8/12 tiles through a 15 Ohm poly-R tap slashes Zpk to ~24 Ohm while keeping 2.5 GHz Z >50% below v1."},
        "VDD_CORE": {"tiles": "30 Direct + 65 Damped (68% damped aggregate 1.8V)", "rationale": "Shared 1.8V core + zero-moat 24 um Central M5 VSS Spine cuts aggregate 2.5/5 GHz impedance and switching droop cleanly."},
    }

    summary = {
        "benchmark_date": "2026-11-27",
        "chip_131tile_real_decap_pf": {
            "v1_claimed": round(c1_claimed, 2),
            "v1_real_tt": round(c1_real, 2),
            "v2_real_tt": round(c2_real, 2),
            "v2_vs_v1_real_gain_pct": round(100.0 * (c2_real / c1_real - 1.0), 1),
        },
        "unit_tile_calibration": cal,
        "hv18_ldo_zout_rlc_fit": {k: v for k, v in ldo_fit.items() if k not in ("freq_meas", "z_meas")},
        "vddq_decq_mix_sweep": vddq_opt["rows"],
        "vdd_hv33_undamped_1p5nh_warning": {
            "undamped_12_hv33_zpeak_ohm": 105.50,
            "undamped_12_hv33_droop_69mhz_10ma_mv": 101.8,
            "root_cause": "Removing v1's accidental 20.9 Ohm P+ guard-moat R leaves 12 ultra-low-ESR v2 HV33 tiles (0.79 Ohm bank) as an undamped Q=10.4 LC tank with 1.5 nH bondwire.",
            "phase2_fix_modeled_in_v2_true_rc": "Split DEC_HV33 (2x6) into 4 Direct + 8 Sub-Bank Damped via 15 Ohm series res_high_po (100% 3.3V SOA) on the 8-tile sub-bank M4/M5 feed.",
        },
        "domains_8_benchmark": domain_table,
        "phase2_recommended_mix_ratios": recommended_ratios,
        "plots": pngs,
    }
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"\nALL 8-DOMAIN BENCHMARK COMPLETE! Chip 131-tile real decap: v1={c1_real:.2f} pF (claimed {c1_claimed:.2f}) -> v2={c2_real:.2f} pF (+{100*(c2_real/c1_real-1):.1f}%)", flush=True)
    print(f"Summary: {OUT_DIR / 'summary.json'}", flush=True)


if __name__ == "__main__":
    main()
