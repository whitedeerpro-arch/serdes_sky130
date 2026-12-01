#!/usr/bin/env python3
"""Stage 2 Single-Worker ngspice Verification Suite for SKY130A 5.0 Gb/s HS I/O, ESD & Local Rail Clamp.

STRICT HOST RESOURCE COMPLIANCE:
  - Always runs ngspice strictly sequentially (`max_workers=1`, `.option num_threads=1`).
  - Merges sweeps inside each corner deck (`alter` / `option temp`) to minimize PDK load overhead.

Tests executed and logged to `results/analog/io/hs_io_5g_20261129/`:
  1. AC Return Loss (S11) & Insertion Loss (S21) over 0.1..10 GHz:
       (a) Standard `sky130_fd_io` GPIO baseline (~2.5 pF)
       (b) Custom 60x60 M5 pad + 1.0 kV HBM (240 fF) WITHOUT T-coil
       (c) Custom 60x60 M5 pad + 2.0 kV HBM (320 fF) WITHOUT T-coil
       (d) Custom 60x60 M5 pad + 2.0 kV HBM (320 fF) WITH openEMS M5/M4 Bridged T-Coil
       + Full PVT (TT / SS / FF) x R_term (42.5 / 50.0 / 57.5 Ohm = +-15%) x Wirebond (0 / 0.8 / 1.2 nH)
       + ESD capacitance verification across 500 V / 1.0 kV / 2.0 kV HBM tiers (TT / SS / FF)
  2. Transient 2.0 kV HBM ESD Zap (100 pF / 1.5 kOhm, I_pk ~ 1.33 A, t_r ~ 5 ns):
       - All 4 stress modes (+PAD->VSS, -PAD->VSS, +PAD->VDD, -PAD->VDD)
       - Simulated with BOTH standard PDK `diode_11v0` (`rs`) AND realistic high-injection
         `R_on = 0.979 / 0.870 Ohm` (matching SkyWater `esd_rf_diode_11v0_200`)!
       - Verifies local RC BigFET trigger < 2 ns, V_VDD_local <= 4.0 V, V_core_ox < 6.0 V (< 6.5 V thin-ox limit).
  3. False-Trigger Power-Up Ramp & DC Leakage Signoff:
       - Power-up ramp 0 -> 1.95 V in 10 us AND 100 us (TT & FF, -40/27/85 C): zero false trigger!
       - Steady-state DC leakage at FF 1.95 V / 85 C (clamp + 2 kV HBM dual-diode): < 5 uA!
  4. 5.0 Gb/s NRZ Eye Transparency (128-bit PRBS-7, UI=200 ps, tr=30 ps, 50 Ohm + 70 fF RX core):
       - Compares ideal direct load vs 2 kV HBM without T-coil vs 2 kV HBM with openEMS M5/M4 T-coil!
       - Verifies < 2 ps added deterministic jitter & < 5% eye-height loss!
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parents[4]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))
from serdes_flow import project  # noqa: E402

SPICE_DIR = Path(__file__).resolve().parent
EM_SUMMARY = REPO / "results" / "em" / "hs_io_tcoil_20261129" / "summary.json"
OUT_DIR = REPO / "results" / "analog" / "io" / "hs_io_5g_20261129"
NGSPICE = project.ngspice()
PDK = project.pdk_dir()
PDK_LIB = project.model_library()
DIODE_NO_RS_N = PDK / "libs.ref/sky130_fd_pr/spice/sky130_fd_pr__diode_pw2nd_11v0_no_rs.model.spice"
DIODE_NO_RS_P = PDK / "libs.ref/sky130_fd_pr/spice/sky130_fd_pr__diode_pd2nw_11v0_no_rs.model.spice"


def run_ngspice(deck_path: Path, timeout_s: int = 300) -> str:
    """Run ngspice strictly single-threaded (`num_threads=1`) and sequentially."""
    import os
    (deck_path.parent / ".spiceinit").write_text("set ngbehavior=hsa\nset num_threads=1\n")
    t0 = time.time()
    p = subprocess.run(
        [NGSPICE, "-b", str(deck_path)],
        cwd=deck_path.parent,
        env={**os.environ, "OMP_NUM_THREADS": "1"},
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    dt = time.time() - t0
    log = p.stdout + "\n" + p.stderr
    deck_path.with_suffix(".log").write_text(log)
    if p.returncode != 0 or "Simulation interrupted" in log or "aborted" in log.lower():
        raise RuntimeError(f"ngspice failed on {deck_path.name} ({dt:.1f}s):\n{log[-1800:]}")
    print(f"  [ngspice] {deck_path.name} finished in {dt:.1f}s", flush=True)
    return log


def load_wrdata(path: Path) -> np.ndarray:
    """Load ngspice `wrdata` whitespace-delimited numeric table."""
    rows = []
    for ln in path.read_text().splitlines():
        s = ln.strip()
        if not s:
            continue
        rows.append([float(x) for x in s.split()])
    return np.asarray(rows, dtype=float)


def get_winner_cb_ff() -> tuple[float, dict[str, Any]]:
    em = json.loads(EM_SUMMARY.read_text())
    winner = em["winner"]
    w_data = em["scenarios"][winner]
    cb_opt = float(w_data["optimal_Cb_mim_ff"])
    return cb_opt, em


# ==============================================================================
# TEST 1: AC S11 / S21 Pareto + PVT / R_term / Wirebond + ESD Cap Tiers
# ==============================================================================
def run_ac_pareto(out_dir: Path, cb_mim_ff: float) -> dict[str, Any]:
    print("=== Test 1: AC S11/S21 Pareto + PVT/R_term/Wirebond + ESD Cap Tiers ===", flush=True)
    ac_dir = out_dir / "ac_pareto"
    ac_dir.mkdir(parents=True, exist_ok=True)

    # Optimize exact Cb_mim with real ngspice SKY130A 2 kV HBM diodes (318 fF) first? Use EM optimum!
    # Run 3 corner decks (tt, ss, ff), each sweeps all 4 Pareto topologies + R_term (+-15%) + wirebond (0/0.8/1.2 nH)!
    results_by_corner: dict[str, Any] = {}
    freqs_ghz: list[float] = []

    for corner in ("tt", "ss", "ff"):
        # Build one merged deck per corner with 4 parallel DUT branches (zero cross-coupling!)
        # driven by identical Thevenin 50-Ohm sources V_src = 2 V AC (so S21 = V_core, S11 = V_pin - 1)!
        # WAIT: verify Thevenin S-parameter identity!
        # With V_src = 2.0 V AC in series with R_s = 50 Ohm driving DUT input node `pin`:
        #   a1 = V_src / (2*sqrt(Z0)) = 1 / sqrt(Z0)
        #   V_pin = Z_in / (Z_in + Z0) * 2 = 1 + (Z_in - Z0)/(Z_in + Z0) = 1 + S11 -> S11 = V_pin - 1!!
        #   And at 50 Ohm load `core`: b2 = V_core / sqrt(Z0) -> S21 = b2 / a1 = V_core!!
        # Wait: when R_term != 50 Ohm (e.g., 42.5 or 57.5 Ohm), transducer S21_50 vs voltage gain V_core:
        #   V_core still equals 2 * V_load / V_src = V_load / (V_src/2) = voltage transfer ratio (0 dB for matched 50 Ohm)!
        #   And S11 = (V_pin - 1.0) is EXACT 50-Ohm input return loss for ANY R_term!!
        deck = ac_dir / f"ac_{corner}.cir"
        cir = f"""* AC S11/S21 Pareto & Corner Verification ({corner})
.lib "{PDK_LIB}" {corner}
.include "{DIODE_NO_RS_N}"
.include "{DIODE_NO_RS_P}"
.include "{SPICE_DIR / 'hs_tcoil_m5m4_em.spice'}"
.include "{SPICE_DIR / 'hs_io_esd_5g.spice'}"
.temp 27

Vvdd vdd 0 dc 1.8

* --- ESD Capacitance Tier Probes (500V=80um2, 1kV=150um2, 2kV=200um2 @ Vdc=0.9V) ---
Vc500  nc500  0 dc 0.9 ac 1
Xesd500 nc500 vdd 0 hs_esd_diode_pair_std d_area=80  d_pj=164
Vc1k   nc1k   0 dc 0.9 ac 1
Xesd1k  nc1k  vdd 0 hs_esd_diode_pair_std d_area=150 d_pj=306
Vc2k   nc2k   0 dc 0.9 ac 1
Xesd2k  nc2k  vdd 0 hs_esd_diode_pair_std d_area=200 d_pj=408

* --- Branch A: Standard sky130_fd_io GPIO Baseline (~2.5 pF) ---
Vsa sa 0 dc 0.9 ac 2
Rsa sa pa 50
Xgpio pa ca vdd 0 hs_io_gpio_baseline
Rla ca vcm 50
Cla ca 0 70f

* --- Branch B: Custom 60x60 M5 Pad + 1.0 kV HBM (240 fF) WITHOUT T-Coil ---
Vsb sb 0 dc 0.9 ac 2
Rsb sb pb 50
Xno1k pb cb vdd 0 hs_io_5g_notcoil d_area=150 d_pj=306 cpad=32f
Rlb cb vcm 50
Clb cb 0 70f

* --- Branch C: Custom 60x60 M5 Pad + 2.0 kV HBM (320 fF) WITHOUT T-Coil ---
Vsc sc 0 dc 0.9 ac 2
Rsc sc pc 50
Xno2k pc cc vdd 0 hs_io_5g_notcoil d_area=200 d_pj=408 cpad=32f
Rlc cc vcm 50
Clc cc 0 70f

* --- Branch D: Custom 60x60 M5 Pad + 2.0 kV HBM (320 fF) WITH openEMS M5/M4 T-Coil ---
* Includes parametric wirebond Lwb (default 1pH = die-only) & R_term (default 50 Ohm)!
Vsd sd 0 dc 0.9 ac 2
Rsd sd pin_d 50
Lwb pin_d pd 1p
Xtc pd cd vdd 0 hs_io_5g_tcoil_std d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f cpad=32f
Rld cd vcm 50
Cld cd 0 70f

* --- Branch E: Same as D + Optional 25 fF RX Secondary CDM Diode on Core ---
Vse se 0 dc 0.9 ac 2
Rse se pe 50
Xtce pe ce vdd 0 hs_io_5g_tcoil_std d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f cpad=32f
Xcdm ce vdd 0 hs_esd_cdm_rx
Rle ce vcm 50
Cle ce 0 70f

Vvcm vcm 0 dc 0.9

.option num_threads=1
.control
set noaskquit
set wr_singlescale
set wr_vecnames

* 1. Nominal R_term=50, L_wb=0 (die-level)
ac lin 100 0.1G 10.0G
let w = 2 * pi * frequency
let c500_ff = real(-imag(i(Vc500)) / w * 1e15)
let c1k_ff  = real(-imag(i(Vc1k))  / w * 1e15)
let c2k_ff  = real(-imag(i(Vc2k))  / w * 1e15)
let s11_gpio = real(db(v(pa) - 1))
let s21_gpio = real(db(v(ca)))
let s11_no1k = real(db(v(pb) - 1))
let s21_no1k = real(db(v(cb)))
let s11_no2k = real(db(v(pc) - 1))
let s21_no2k = real(db(v(cc)))
let s11_tc   = real(db(v(pin_d) - 1))
let s21_tc   = real(db(v(cd)))
let s11_tccdm = real(db(v(pe) - 1))
let s21_tccdm = real(db(v(ce)))
wrdata {ac_dir}/ac_{corner}_nom.dat s11_gpio s21_gpio s11_no1k s21_no1k s11_no2k s21_no2k s11_tc s21_tc s11_tccdm s21_tccdm c500_ff c1k_ff c2k_ff

* 2. R_term = 42.5 Ohm (-15%), L_wb = 0
alter Rld = 42.5
ac lin 100 0.1G 10.0G
let s11_rlo = db(v(pin_d) - 1)
let s21_rlo = db(v(cd))
wrdata {ac_dir}/ac_{corner}_r42p5.dat s11_rlo s21_rlo

* 3. R_term = 57.5 Ohm (+15%), L_wb = 0
alter Rld = 57.5
ac lin 100 0.1G 10.0G
let s11_rhi = db(v(pin_d) - 1)
let s21_rhi = db(v(cd))
wrdata {ac_dir}/ac_{corner}_r57p5.dat s11_rhi s21_rhi

* 4. QFN Wirebond L_wb = 0.8 nH, R_term = 50 Ohm
alter Rld = 50.0
alter Lwb = 0.8n
ac lin 100 0.1G 10.0G
let s11_wb08 = db(v(pin_d) - 1)
let s21_wb08 = db(v(cd))
wrdata {ac_dir}/ac_{corner}_wb0p8.dat s11_wb08 s21_wb08

* 5. QFN Wirebond L_wb = 1.2 nH, R_term = 50 Ohm
alter Lwb = 1.2n
ac lin 100 0.1G 10.0G
let s11_wb12 = db(v(pin_d) - 1)
let s21_wb12 = db(v(cd))
wrdata {ac_dir}/ac_{corner}_wb1p2.dat s11_wb12 s21_wb12

quit
.endc
.end
"""
        deck.write_text(cir)
        run_ngspice(deck)

        # Parse wrdata files (skip header line)
        def read_dat(p: Path) -> np.ndarray:
            rows = []
            for ln in p.read_text().splitlines()[1:]:
                s = ln.strip()
                if s:
                    rows.append([float(x) for x in s.split()])
            return np.asarray(rows, dtype=float)

        d_nom = read_dat(ac_dir / f"ac_{corner}_nom.dat")
        d_rlo = read_dat(ac_dir / f"ac_{corner}_r42p5.dat")
        d_rhi = read_dat(ac_dir / f"ac_{corner}_r57p5.dat")
        d_w08 = read_dat(ac_dir / f"ac_{corner}_wb0p8.dat")
        d_w12 = read_dat(ac_dir / f"ac_{corner}_wb1p2.dat")

        f_ghz = d_nom[:, 0] / 1e9
        if not freqs_ghz:
            freqs_ghz = np.round(f_ghz, 4).tolist()

        def interp_pair(s11_arr, s21_arr):
            return {
                "S11_2p5g_db": round(float(np.interp(2.5, f_ghz, s11_arr)), 2),
                "S11_5p0g_db": round(float(np.interp(5.0, f_ghz, s11_arr)), 2),
                "S11_7p5g_db": round(float(np.interp(7.5, f_ghz, s11_arr)), 2),
                "S21_2p5g_db": round(float(np.interp(2.5, f_ghz, s21_arr)), 3),
                "S21_5p0g_db": round(float(np.interp(5.0, f_ghz, s21_arr)), 3),
                "S11_curve_db": np.round(s11_arr, 3).tolist(),
                "S21_curve_db": np.round(s21_arr, 3).tolist(),
            }

        # Columns of nom: [freq, s11_gpio, s21_gpio, s11_no1k, s21_no1k, s11_no2k, s21_no2k,
        #                  s11_tc, s21_tc, s11_tccdm, s21_tccdm, c500, c1k, c2k]
        results_by_corner[corner] = {
            "esd_cap_1g_ff": {
                "500V_2x40": round(float(np.interp(1.0, f_ghz, d_nom[:, 11])), 2),
                "1kV_3x50":  round(float(np.interp(1.0, f_ghz, d_nom[:, 12])), 2),
                "2kV_4x50":  round(float(np.interp(1.0, f_ghz, d_nom[:, 13])), 2),
            },
            "gpio_baseline": interp_pair(d_nom[:, 1], d_nom[:, 2]),
            "custom_1kV_no_tcoil": interp_pair(d_nom[:, 3], d_nom[:, 4]),
            "custom_2kV_no_tcoil": interp_pair(d_nom[:, 5], d_nom[:, 6]),
            "custom_2kV_with_tcoil": interp_pair(d_nom[:, 7], d_nom[:, 8]),
            "custom_2kV_with_tcoil_plus_cdm": interp_pair(d_nom[:, 9], d_nom[:, 10]),
            "tcoil_rterm_m15pct": interp_pair(d_rlo[:, 1], d_rlo[:, 2]),
            "tcoil_rterm_p15pct": interp_pair(d_rhi[:, 1], d_rhi[:, 2]),
            "tcoil_qfn_wb_0p8nh": interp_pair(d_w08[:, 1], d_w08[:, 2]),
            "tcoil_qfn_wb_1p2nh": interp_pair(d_w12[:, 1], d_w12[:, 2]),
        }

    # Summarize worst-case die-level S11/S21 across TT/SS/FF
    wc_s11_2p5 = max(results_by_corner[c]["custom_2kV_with_tcoil"]["S11_2p5g_db"] for c in ("tt", "ss", "ff"))
    wc_s11_5p0 = max(results_by_corner[c]["custom_2kV_with_tcoil"]["S11_5p0g_db"] for c in ("tt", "ss", "ff"))
    wc_il_2p5 = min(results_by_corner[c]["custom_2kV_with_tcoil"]["S21_2p5g_db"] for c in ("tt", "ss", "ff"))
    wc_rterm_s11_2p5 = max(
        max(results_by_corner[c]["tcoil_rterm_m15pct"]["S11_2p5g_db"],
            results_by_corner[c]["tcoil_rterm_p15pct"]["S11_2p5g_db"])
        for c in ("tt", "ss", "ff")
    )
    summary = {
        "cb_mim_ff": cb_mim_ff,
        "freqs_ghz": freqs_ghz,
        "corners": results_by_corner,
        "gates": {
            "die_wc_S11_2p5g_db": wc_s11_2p5,
            "die_wc_S11_5p0g_db": wc_s11_5p0,
            "die_wc_IL_2p5g_db": round(-wc_il_2p5, 3),
            "rterm_pm15_wc_S11_2p5g_db": wc_rterm_s11_2p5,
            "pass_S11_2p5g_le_m15db": wc_s11_2p5 <= -15.0,
            "pass_S11_5p0g_le_m12db": wc_s11_5p0 <= -12.0,
            "pass_IL_2p5g_le_0p8db": (-wc_il_2p5) <= 0.8,
        },
    }
    print(f"  AC Gates: {summary['gates']}", flush=True)
    return summary


# ==============================================================================
# TEST 2: Transient 2.0 kV HBM ESD Verification (4 Modes x Both Diode R_on Models)
# ==============================================================================
def run_hbm_esd(out_dir: Path, cb_mim_ff: float) -> dict[str, Any]:
    print("=== Test 2: Transient 2.0 kV HBM ESD Zap (Pos/Neg, PAD->VSS & PAD->VDD) ===", flush=True)
    esd_dir = out_dir / "esd_hbm"
    esd_dir.mkdir(parents=True, exist_ok=True)

    # All 8 scenarios (2 diode models x 4 zap modes) in ONE corner deck (TT 27 C — standard JEDEC HBM)!
    # Each scenario runs in its own isolated sub-test circuit inside one ngspice session!
    # Wait: even cleaner, run 2 decks (std_rs vs hi_ron), each containing all 4 zap modes in parallel
    # on separate isolated local nets (vdd1/vss1, vdd2/vss2, vdd3/vss3, vdd4/vss4) so 1 tran covers all 4!
    # Check: each zap mode has its own local VDD/VSS + 50 pF local domain decap (realistic VDD_TX/RX island)!
    out: dict[str, Any] = {}
    for model_tag, subckt_io in (("std_pdk_rs", "hs_io_5g_tcoil_std"), ("hi_injection_ron", "hs_io_5g_tcoil_hi")):
        deck = esd_dir / f"hbm_2kv_{model_tag}.cir"
        cir = f"""* 2.0 kV JEDEC HBM ESD Transient Signoff ({model_tag})
.lib "{PDK_LIB}" tt
.include "{DIODE_NO_RS_N}"
.include "{DIODE_NO_RS_P}"
.include "{SPICE_DIR / 'hs_tcoil_m5m4_em.spice'}"
.include "{SPICE_DIR / 'hs_io_esd_5g.spice'}"
.temp 27

* --- Mode 1: +2 kV PAD -> VSS (VSS grounded, VDD floating with 20 pF local PDN decap + rail clamp) ---
Xhbm1  pad1 0 hbm_source_2kv v_zap=2000
Xio1   pad1 core1 vdd1 0 {subckt_io} d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f
Xcdm1  core1 vdd1 0 hs_esd_cdm_rx
Xclp1  vdd1 0 serdes_5g_esd_clamp_1v8_pdk
Cdec1  vdd1 0 20p
Rcore1 core1 0 50
Ccore1 core1 0 70f

* --- Mode 2: -2 kV PAD -> VSS (VSS grounded, negative surge -> forward conducts N-diode directly!) ---
Xhbm2  pad2 0 hbm_source_2kv v_zap=-2000
Xio2   pad2 core2 vdd2 0 {subckt_io} d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f
Xcdm2  core2 vdd2 0 hs_esd_cdm_rx
Xclp2  vdd2 0 serdes_5g_esd_clamp_1v8_pdk
Cdec2  vdd2 0 20p
Rcore2 core2 0 50
Ccore2 core2 0 70f

* --- Mode 3: +2 kV PAD -> VDD (VDD grounded, VSS floating -> P-diode conducts directly to VDD!) ---
Xhbm3  pad3 0 hbm_source_2kv v_zap=2000
Xio3   pad3 core3 0 vss3 {subckt_io} d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f
Xcdm3  core3 0 vss3 hs_esd_cdm_rx
Xclp3  0 vss3 serdes_5g_esd_clamp_1v8_pdk
Cdec3  0 vss3 20p
Rcore3 core3 vss3 50
Ccore3 core3 vss3 70f

* --- Mode 4: -2 kV PAD -> VDD (VDD grounded, VSS floating -> N-diode pulls VSS neg, clamp fires VDD->VSS!) ---
Xhbm4  pad4 0 hbm_source_2kv v_zap=-2000
Xio4   pad4 core4 0 vss4 {subckt_io} d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f
Xcdm4  core4 0 vss4 hs_esd_cdm_rx
Xclp4  0 vss4 serdes_5g_esd_clamp_1v8_pdk
Cdec4  0 vss4 20p
Rcore4 core4 vss4 50
Ccore4 core4 vss4 70f

.ic v(vdd1)=0 v(vdd2)=0 v(vss3)=0 v(vss4)=0
.option num_threads=1 reltol=2e-3 abstol=1e-9 vntol=1e-4 method=gear
.control
set noaskquit
set wr_singlescale
set wr_vecnames
tran 0.25n 250n uic
let v_vdd1 = v(vdd1)
let v_pad1 = v(pad1)
let v_cor1 = v(core1)
let v_gb1  = v(xclp1.gate_big)
let i_zap1 = -i(Xhbm1.Vctrl)
let v_pad2 = v(pad2)
let v_cor2 = v(core2)
let v_vdd2 = v(vdd2)
let v_pad3 = v(pad3)
let v_cor3 = v(core3)
let v_vdd3 = -v(vss3)
let v_pad4 = v(pad4)
let v_cor4 = v(core4) - v(vss4)
let v_vdd4 = -v(vss4)
let v_gb4  = v(xclp4.gate_big) - v(vss4)
wrdata {esd_dir}/hbm_{model_tag}.dat v_vdd1 v_pad1 v_cor1 v_gb1 v_pad2 v_cor2 v_vdd2 v_pad3 v_cor3 v_vdd3 v_pad4 v_cor4 v_vdd4 v_gb4 v(xio1.tap)
quit
.endc
.end
"""
        deck.write_text(cir)
        run_ngspice(deck)

        rows = []
        for ln in (esd_dir / f"hbm_{model_tag}.dat").read_text().splitlines()[1:]:
            s = ln.strip()
            if s:
                rows.append([float(x) for x in s.split()])
        arr = np.asarray(rows, dtype=float)
        t_ns = arr[:, 0] * 1e9
        # Columns: 1=v_vdd1, 2=v_pad1, 3=v_cor1, 4=v_gb1, 5=v_pad2, 6=v_cor2, 7=v_vdd2,
        #          8=v_pad3, 9=v_cor3, 10=v_vdd3, 11=v_pad4, 12=v_cor4, 13=v_vdd4, 14=v_gb4, 15=v_tap1
        # Trigger time: time after switch closes (t_sw = 1.0 ns) until gate_big crosses 1.0 V
        idx_tr1 = np.where((t_ns >= 1.0) & (arr[:, 4] >= 1.0))[0]
        t_trig1_ns = float(t_ns[idx_tr1[0]] - 1.0) if len(idx_tr1) > 0 else -1.0
        idx_tr4 = np.where((t_ns >= 1.0) & (arr[:, 14] >= 1.0))[0]
        t_trig4_ns = float(t_ns[idx_tr4[0]] - 1.0) if len(idx_tr4) > 0 else -1.0

        # Subsample waveform cleanly (every 4th point -> ~250 pts) for Pareto figure plotting
        step = max(1, len(t_ns) // 250)
        res_m = {
            "pos_pad_to_vss": {
                "t_trigger_ns": round(t_trig1_ns, 3),
                "V_vdd_peak_V": round(float(np.max(arr[:, 1])), 3),
                "V_pad_peak_V": round(float(np.max(arr[:, 2])), 3),
                "V_tap_peak_V": round(float(np.max(arr[:, 15])), 3),
                "V_core_ox_peak_V": round(float(np.max(np.abs(arr[:, 3]))), 3),
                "V_gate_big_peak_V": round(float(np.max(arr[:, 4])), 3),
            },
            "neg_pad_to_vss": {
                "V_pad_min_V": round(float(np.min(arr[:, 5])), 3),
                "V_core_ox_peak_V": round(float(np.max(np.abs(arr[:, 6]))), 3),
                "V_vdd_peak_V": round(float(np.max(np.abs(arr[:, 7]))), 3),
            },
            "pos_pad_to_vdd": {
                "V_pad_peak_V": round(float(np.max(arr[:, 8])), 3),
                "V_core_ox_peak_V": round(float(np.max(np.abs(arr[:, 9]))), 3),
                "V_vdd_peak_V": round(float(np.max(np.abs(arr[:, 10]))), 3),
            },
            "neg_pad_to_vdd": {
                "t_trigger_ns": round(t_trig4_ns, 3),
                "V_pad_min_V": round(float(np.min(arr[:, 11])), 3),
                "V_core_ox_peak_V": round(float(np.max(np.abs(arr[:, 12]))), 3),
                "V_vdd_peak_V": round(float(np.max(arr[:, 13])), 3),
                "V_gate_big_peak_V": round(float(np.max(arr[:, 14])), 3),
            },
            "waveforms_pos_pad_to_vss": {
                "t_ns": np.round(t_ns[::step], 2).tolist(),
                "V_vdd_V": np.round(arr[::step, 1], 3).tolist(),
                "V_pad_V": np.round(arr[::step, 2], 3).tolist(),
                "V_core_V": np.round(arr[::step, 3], 3).tolist(),
                "V_gate_big_V": np.round(arr[::step, 4], 3).tolist(),
            },
        }
        wc_vdd = max(res_m["pos_pad_to_vss"]["V_vdd_peak_V"], res_m["neg_pad_to_vdd"]["V_vdd_peak_V"])
        wc_ox = max(
            res_m["pos_pad_to_vss"]["V_core_ox_peak_V"],
            res_m["neg_pad_to_vss"]["V_core_ox_peak_V"],
            res_m["pos_pad_to_vdd"]["V_core_ox_peak_V"],
            res_m["neg_pad_to_vdd"]["V_core_ox_peak_V"],
        )
        res_m["gates"] = {
            "wc_t_trigger_ns": round(max(t_trig1_ns, t_trig4_ns), 3),
            "wc_V_vdd_local_V": wc_vdd,
            "wc_V_core_ox_V": wc_ox,
            "pass_trigger_lt_2ns": (0.0 < max(t_trig1_ns, t_trig4_ns) < 2.0),
            "pass_vdd_le_4p0V": wc_vdd <= 4.0,
            "pass_core_ox_lt_6p0V": wc_ox < 6.0,
        }
        out[model_tag] = res_m
        print(f"  HBM [{model_tag}] gates: {res_m['gates']}", flush=True)
    return out


# ==============================================================================
# TEST 3: False-Trigger Power-Up Ramp (10 us & 100 us) & DC Leakage (FF 1.95V/85C)
# ==============================================================================
def run_ramp_and_leakage(out_dir: Path) -> dict[str, Any]:
    print("=== Test 3: Power-Up Ramp False-Trigger & DC Leakage Signoff ===", flush=True)
    lk_dir = out_dir / "ramp_leak"
    lk_dir.mkdir(parents=True, exist_ok=True)

    out: dict[str, Any] = {}
    for corner, temp_c, vdd_v in (("tt", 27, 1.80), ("ff", 85, 1.95), ("ff", -40, 1.95)):
        tag = f"{corner}_{int(round(vdd_v*100))}v_{'m' if temp_c < 0 else ''}{abs(temp_c)}c"
        deck = lk_dir / f"ramp_leak_{tag}.cir"
        cir = f"""* Clamp + Dual-Diode False-Trigger Ramp & DC Leakage ({tag})
.lib "{PDK_LIB}" {corner}
.include "{SPICE_DIR / 'hs_io_esd_5g.spice'}"
.temp {temp_c}

* --- DC Steady-State Leakage Bench ---
Vdd_dc vdd_dc 0 dc {vdd_v}
Xclp_dc vdd_dc 0 serdes_5g_esd_clamp_1v8_pdk
* 2 kV HBM dual-diode at mid-rail (0.9 V)
Vpad_dc pad_dc 0 dc 0.9
Vdd_d   vdd_d  0 dc {vdd_v}
Xesd_dc pad_dc vdd_d 0 hs_esd_diode_pair_std d_area=200 d_pj=408

* --- Fast 10 us Power-Up Ramp (0 -> {vdd_v} V) ---
Vdd_10u vdd_10u 0 pwl(0 0 10u {vdd_v} 15u {vdd_v})
Xclp_10u vdd_10u 0 serdes_5g_esd_clamp_1v8_pdk

* --- Normal 100 us Power-Up Ramp (0 -> {vdd_v} V) ---
Vdd_100u vdd_100u 0 pwl(0 0 100u {vdd_v} 120u {vdd_v})
Xclp_100u vdd_100u 0 serdes_5g_esd_clamp_1v8_pdk

.option num_threads=1
.control
set noaskquit
op
let i_clamp_ua = -i(Vdd_dc) * 1e6
let i_diode_vdd_ua = -i(Vdd_d) * 1e6
let i_diode_pad_ua = abs(i(Vpad_dc)) * 1e6
let v_gb_dc = v(xclp_dc.gate_big)
echo "DC_METRICS" $&i_clamp_ua $&i_diode_vdd_ua $&i_diode_pad_ua $&v_gb_dc

tran 0.1u 15u
let max_gb_10u = maximum(v(xclp_10u.gate_big))
let max_ic_10u_ua = maximum(-i(Vdd_10u)) * 1e6
echo "RAMP_10U" $&max_gb_10u $&max_ic_10u_ua

tran 0.5u 120u
let max_gb_100u = maximum(v(xclp_100u.gate_big))
let max_ic_100u_ua = maximum(-i(Vdd_100u)) * 1e6
echo "RAMP_100U" $&max_gb_100u $&max_ic_100u_ua
quit
.endc
.end
"""
        deck.write_text(cir)
        log = run_ngspice(deck)
        m_dc = re.search(r"DC_METRICS\s+([-+eE0-9.]+)\s+([-+eE0-9.]+)\s+([-+eE0-9.]+)\s+([-+eE0-9.]+)", log)
        m_10 = re.search(r"RAMP_10U\s+([-+eE0-9.]+)\s+([-+eE0-9.]+)", log)
        m_100 = re.search(r"RAMP_100U\s+([-+eE0-9.]+)\s+([-+eE0-9.]+)", log)
        i_clp = float(m_dc.group(1))
        i_dv = float(m_dc.group(2))
        i_dp = float(m_dc.group(3))
        out[tag] = {
            "corner": corner, "temp_c": temp_c, "vdd_V": vdd_v,
            "I_clamp_leak_uA": round(i_clp, 4),
            "I_diode_vdd_leak_uA": round(i_dv, 4),
            "I_diode_pad_leak_uA": round(i_dp, 4),
            "I_total_leak_uA": round(i_clp + i_dv, 4),
            "V_gate_big_dc_mV": round(float(m_dc.group(4)) * 1e3, 4),
            "ramp_10us_max_gate_big_mV": round(float(m_10.group(1)) * 1e3, 3),
            "ramp_10us_max_I_clamp_uA": round(float(m_10.group(2)), 3),
            "ramp_100us_max_gate_big_mV": round(float(m_100.group(1)) * 1e3, 3),
            "ramp_100us_max_I_clamp_uA": round(float(m_100.group(2)), 3),
        }

    ff85 = out["ff_195v_85c"]
    max_ramp_gb = max(max(v["ramp_10us_max_gate_big_mV"], v["ramp_100us_max_gate_big_mV"]) for v in out.values())
    max_ramp_ic = max(max(v["ramp_10us_max_I_clamp_uA"], v["ramp_100us_max_I_clamp_uA"]) for v in out.values())
    gates = {
        "ff_1p95v_85c_total_leak_uA": ff85["I_total_leak_uA"],
        "max_ramp_gate_big_mV": round(max_ramp_gb, 3),
        "max_ramp_I_clamp_uA": round(max_ramp_ic, 3),
        "pass_leak_lt_5uA": ff85["I_total_leak_uA"] < 5.0,
        "pass_zero_false_trigger": (max_ramp_ic < 50.0) and (max_ramp_gb < 350.0),
    }
    print(f"  Ramp & Leakage gates: {gates}", flush=True)
    return {"cases": out, "gates": gates}


# ==============================================================================
# TEST 4: 5.0 Gb/s NRZ Eye Transparency (PRBS-7, UI=200 ps, 50 Ohm || 70 fF)
# ==============================================================================
def prbs7_bits(n_bits: int = 127) -> list[int]:
    reg = 0x7F
    bits = []
    for _ in range(n_bits):
        b = reg & 1
        bits.append(b)
        nb = ((reg >> 6) ^ (reg >> 5)) & 1
        reg = ((reg << 1) | nb) & 0x7F
    return bits


def analyze_eye(t_s: np.ndarray, v: np.ndarray, ui_s: float = 200e-12, skip_ui: int = 12) -> dict[str, Any]:
    """Compute exact NRZ eye height, eye width, and peak-to-peak deterministic jitter (DJ)."""
    t0 = skip_ui * ui_s
    m = t_s >= t0
    t = t_s[m] - t0
    y = v[m]
    v_mid = 0.5 * (float(np.percentile(y, 98)) + float(np.percentile(y, 2)))

    # Crossing times (modulo UI) for DJ measurement
    cross_phases = []
    for k in range(len(y) - 1):
        if (y[k] - v_mid) * (y[k + 1] - v_mid) <= 0 and y[k] != y[k + 1]:
            frac = (v_mid - y[k]) / (y[k + 1] - y[k])
            tc = t[k] + frac * (t[k + 1] - t[k])
            cross_phases.append((tc % ui_s) * 1e12)
    cross_arr = np.asarray(cross_phases, dtype=float)
    # Circular wrap around mean crossing phase
    ang = 2.0 * math.pi * cross_arr / (ui_s * 1e12)
    mean_ph = (math.atan2(float(np.mean(np.sin(ang))), float(np.mean(np.cos(ang)))) % (2.0 * math.pi)) * (ui_s * 1e12) / (2.0 * math.pi)
    diffs = ((cross_arr - mean_ph + 0.5 * ui_s * 1e12) % (ui_s * 1e12)) - 0.5 * ui_s * 1e12
    dj_pp_ps = float(np.max(diffs) - np.min(diffs)) if len(diffs) > 2 else 0.0

    # Eye center = mean_ph + 0.5*UI (mod UI)
    center_ph_ps = (mean_ph + 0.5 * ui_s * 1e12) % (ui_s * 1e12)
    n_ui = int(t[-1] // ui_s)
    hi_vals, lo_vals = [], []
    # Also fold all UIs onto 200-pt phase grid for plotting
    grid_ps = np.linspace(0.0, ui_s * 1e12, 101)
    traces = []
    for u in range(n_ui - 1):
        ts_u = u * ui_s + (grid_ps * 1e-12)
        ys_u = np.interp(ts_u, t, y)
        traces.append(ys_u)
        vc = float(np.interp(u * ui_s + center_ph_ps * 1e-12, t, y))
        if vc >= v_mid:
            hi_vals.append(vc)
        else:
            lo_vals.append(vc)
    eye_h_mv = (min(hi_vals) - max(lo_vals)) * 1e3
    eye_w_ps = ui_s * 1e12 - dj_pp_ps
    return {
        "v_mid_V": round(v_mid, 4),
        "eye_height_mV": round(eye_h_mv, 2),
        "eye_width_ps": round(eye_w_ps, 2),
        "dj_pp_ps": round(dj_pp_ps, 2),
        "center_phase_ps": round(center_ph_ps, 2),
        "grid_ps": np.round(grid_ps, 2).tolist(),
        "traces_mV": [np.round((tr - v_mid) * 1e3, 2).tolist() for tr in traces[:48]],
    }


def run_eye_transparency(out_dir: Path, cb_mim_ff: float) -> dict[str, Any]:
    print("=== Test 4: 5.0 Gb/s NRZ Eye Transparency (127-bit PRBS-7, UI=200 ps) ===", flush=True)
    eye_dir = out_dir / "eye_5g"
    eye_dir.mkdir(parents=True, exist_ok=True)

    bits = prbs7_bits(127)
    ui = 200e-12
    tr = 30e-12
    v_lo, v_hi = 0.70, 1.10  # 400 mVpp source into 50+50 -> 200 mVpp single-ended (400 mVpp diff!)
    pwl_pts = [f"0 {v_lo}"]
    for i, b in enumerate(bits):
        v_tgt = v_hi if b else v_lo
        t_start = i * ui
        t_end = t_start + tr
        if i == 0:
            pwl_pts.append(f"{t_end*1e9:.4f}n {v_tgt}")
        else:
            v_prev = v_hi if bits[i - 1] else v_lo
            if v_tgt != v_prev:
                pwl_pts.append(f"{t_start*1e9:.4f}n {v_prev}")
                pwl_pts.append(f"{t_end*1e9:.4f}n {v_tgt}")
    t_stop_ns = len(bits) * ui * 1e9
    pwl_pts.append(f"{t_stop_ns:.4f}n {v_hi if bits[-1] else v_lo}")
    pwl_str = " ".join(pwl_pts)

    deck = eye_dir / "eye_5g.cir"
    cir = f"""* 5.0 Gb/s NRZ Eye Transparency Verification (PRBS-7, UI=200 ps, 50 Ohm || 70 fF RX Core)
.lib "{PDK_LIB}" tt
.include "{DIODE_NO_RS_N}"
.include "{DIODE_NO_RS_P}"
.include "{SPICE_DIR / 'hs_tcoil_m5m4_em.spice'}"
.include "{SPICE_DIR / 'hs_io_esd_5g.spice'}"
.temp 27

Vvdd vdd 0 dc 1.8
Vvcm vcm 0 dc 0.9

* Shared PRBS-7 5.0 Gb/s Voltage Source (buffered into 3 isolated 50-Ohm sources)
Vprbs src 0 pwl({pwl_str})

* Branch 0: Ideal Reference (zero pad/ESD -> 50 Ohm || 70 fF RX core)
E0 s0 0 src 0 1
Rs0 s0 c_ref 50
Rl0 c_ref vcm 50
Cl0 c_ref 0 70f

* Branch 1: Custom 60x60 Pad + 2.0 kV HBM ESD WITHOUT T-Coil
E1 s1 0 src 0 1
Rs1 s1 p1 50
Xno2k p1 c_notcoil vdd 0 hs_io_5g_notcoil d_area=200 d_pj=408 cpad=32f
Rl1 c_notcoil vcm 50
Cl1 c_notcoil 0 70f

* Branch 2: Custom 60x60 Pad + 2.0 kV HBM ESD WITH openEMS M5/M4 Bridged T-Coil
E2 s2 0 src 0 1
Rs2 s2 p2 50
Xtc2 p2 c_tcoil vdd 0 hs_io_5g_tcoil_std d_area=200 d_pj=408 cb_mim={cb_mim_ff:.2f}f cpad=32f
Rl2 c_tcoil vcm 50
Cl2 c_tcoil 0 70f

.option num_threads=1
.control
set noaskquit
set wr_singlescale
set wr_vecnames
tran 2p {t_stop_ns:.2f}n
wrdata {eye_dir}/eye_5g.dat v(c_ref) v(c_notcoil) v(c_tcoil)
quit
.endc
.end
"""
    deck.write_text(cir)
    run_ngspice(deck)

    rows = []
    for ln in (eye_dir / "eye_5g.dat").read_text().splitlines()[1:]:
        s = ln.strip()
        if s:
            rows.append([float(x) for x in s.split()])
    arr = np.asarray(rows, dtype=float)
    t_s = arr[:, 0]
    e_ref = analyze_eye(t_s, arr[:, 1])
    e_no = analyze_eye(t_s, arr[:, 2])
    e_tc = analyze_eye(t_s, arr[:, 3])

    eh_loss_tc_pct = 100.0 * (e_ref["eye_height_mV"] - e_tc["eye_height_mV"]) / e_ref["eye_height_mV"]
    eh_loss_no_pct = 100.0 * (e_ref["eye_height_mV"] - e_no["eye_height_mV"]) / e_ref["eye_height_mV"]
    dj_add_tc_ps = e_tc["dj_pp_ps"] - e_ref["dj_pp_ps"]
    dj_add_no_ps = e_no["dj_pp_ps"] - e_ref["dj_pp_ps"]

    gates = {
        "ref_eye_height_mV": e_ref["eye_height_mV"],
        "notcoil_eye_height_mV": e_no["eye_height_mV"],
        "tcoil_eye_height_mV": e_tc["eye_height_mV"],
        "notcoil_eh_loss_pct": round(eh_loss_no_pct, 2),
        "tcoil_eh_loss_pct": round(eh_loss_tc_pct, 2),
        "ref_dj_ps": e_ref["dj_pp_ps"],
        "notcoil_added_dj_ps": round(dj_add_no_ps, 2),
        "tcoil_added_dj_ps": round(dj_add_tc_ps, 2),
        "pass_added_dj_lt_2ps": dj_add_tc_ps < 2.0,
        "pass_eh_loss_lt_5pct": eh_loss_tc_pct < 5.0,
    }
    print(f"  5 Gb/s Eye Gates: {gates}", flush=True)
    return {
        "ideal_ref": e_ref,
        "custom_2kV_no_tcoil": e_no,
        "custom_2kV_with_tcoil": e_tc,
        "gates": gates,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cb_mim_ff, em_data = get_winner_cb_ff()
    print(f"Loaded EM winner={em_data['winner']}, optimal Cb_mim={cb_mim_ff:.1f} fF", flush=True)

    ac_res = run_ac_pareto(OUT_DIR, cb_mim_ff)
    hbm_res = run_hbm_esd(OUT_DIR, cb_mim_ff)
    lk_res = run_ramp_and_leakage(OUT_DIR)
    eye_res = run_eye_transparency(OUT_DIR, cb_mim_ff)

    stage2_summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "em_winner": em_data["winner"],
        "cb_mim_ff": cb_mim_ff,
        "ac_pareto": ac_res,
        "hbm_2kv_esd": hbm_res,
        "ramp_and_leakage": lk_res,
        "eye_5g_transparency": eye_res,
    }
    (OUT_DIR / "stage2_spice_summary.json").write_text(json.dumps(stage2_summary, indent=2) + "\n")
    print(f"Saved Stage 2 SPICE signoff summary -> {OUT_DIR / 'stage2_spice_summary.json'}", flush=True)


if __name__ == "__main__":
    main()
