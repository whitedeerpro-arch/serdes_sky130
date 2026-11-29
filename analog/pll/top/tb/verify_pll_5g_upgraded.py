#!/usr/bin/env python3
"""Comprehensive CPEX Verification Suite for Upgraded 5G Plan-C PLL Core Macros.

Verifies all 4 freshly signed-off SKY130A PDK CPEX macros (DRC=0, LVS=MATCH, M5=0%):
  - lf_5g_prog_pdk   (analog/pll/loop_filter/layout/variants/prog_5g_pdk/lf_5g_prog_pdk_pex.spice)
  - pfd_5g_prog_pdk  (analog/pll/pfd/layout/variants/prog_5g_pdk/pfd_5g_prog_pdk_pex.spice)
  - cp_5g_prog_pdk   (analog/pll/cp/layout/variants/v5_prog_pdk/cp_5g_prog_pdk_pex.spice)
  - pll_mon_5g_pdk   (analog/common/monitor/layout/variants/pll_mon_5g_pdk/pll_mon_5g_pdk_pex.spice)

Parts:
  A: Unit characterization across 5 corners (TT 1.8V 27C, SS 1.65V -40C ss_hh,
     FF 1.95V 85C ff_ll, SF 1.8V 27C, FS 1.8V 27C) on CPEX netlists.
  B: Closed-loop 5G (N=20, Kvco=141 MHz/V TT / 97-229 MHz/V PVT) & 4G (N=16)
     CPEX AC stability matrix + full transistor-level CPEX transient step response,
     lock time, overshoot (<12%), steady-state Vctrl ripple, 250/500 MHz spurs,
     and gear-shift acquisition (400 uA -> 200 uA).
  C: Quantitative A/B Supply-Noise Experiment (PFD@VDD_Q vs PFD@VDD_A) using
     calibrated VDD_Q PDN impedance matching stability_5g_20261126/summary.json
     (Z_dc=0.11 Ohm, Z_pk=41.89 Ohm @ 69.4 MHz, Z_250M=11.05 Ohm, Z_2.5G=1.35 Ohm).

Resource policy: strictly 1 concurrent /opt/ngspice47/bin/ngspice process (num_threads=1).
Outputs consolidated signoff receipt to results/analog/pll/pll_5g_upgrade_20261127/summary.json.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "src"))

from serdes_flow import spice  # noqa: E402

PDK_LIB = Path("/home/host/.volare/sky130A/libs.tech/ngspice/sky130.lib.spice")
OUT_DIR = REPO / "results/analog/pll/pll_5g_upgrade_20261127"

MACROS = {
    "lf_5g_prog_pdk": {
        "variant_dir": REPO / "analog/pll/loop_filter/layout/variants/prog_5g_pdk",
        "schematic_spice": REPO / "analog/pll/loop_filter/spice/passive_rc_5g_prog.spice",
        "builder_py": REPO / "analog/pll/loop_filter/layout/build_lf_5g_prog_pdk.py",
    },
    "pfd_5g_prog_pdk": {
        "variant_dir": REPO / "analog/pll/pfd/layout/variants/prog_5g_pdk",
        "schematic_spice": REPO / "analog/pll/pfd/spice/pfd_sc_prog.spice",
        "builder_py": REPO / "analog/pll/pfd/layout/build_pfd_5g_prog_pdk.py",
    },
    "cp_5g_prog_pdk": {
        "variant_dir": REPO / "analog/pll/cp/layout/variants/v5_prog_pdk",
        "schematic_spice": REPO / "analog/pll/cp/spice/charge_pump_steer_v5_prog.spice",
        "builder_py": REPO / "analog/pll/cp/layout/build_cp_5g_prog_pdk.py",
    },
    "pll_mon_5g_pdk": {
        "variant_dir": REPO / "analog/common/monitor/layout/variants/pll_mon_5g_pdk",
        "schematic_spice": REPO / "analog/common/monitor/layout/variants/pll_mon_5g_pdk/pll_mon_5g_pdk_ref.spice",
        "builder_py": REPO / "analog/common/monitor/layout/build_pll_mon_5g_pdk.py",
    },
}

PEX = {k: v["variant_dir"] / f"{k}_pex.spice" for k, v in MACROS.items()}

CORNERS = [
    {"id": "tt_27c",  "label": "TT 1.80V 27C",        "lib": "tt",    "vdd": 1.80, "temp": 27.0,  "kvco_mhz_v": 141.0},
    {"id": "ss_m40c", "label": "SS 1.65V -40C ss_hh", "lib": "ss_hh", "vdd": 1.65, "temp": -40.0, "kvco_mhz_v": 97.0},
    {"id": "ff_p85c", "label": "FF 1.95V 85C ff_ll",  "lib": "ff_ll", "vdd": 1.95, "temp": 85.0,  "kvco_mhz_v": 174.0},
    {"id": "sf_27c",  "label": "SF 1.80V 27C",        "lib": "sf",    "vdd": 1.80, "temp": 27.0,  "kvco_mhz_v": 101.7},
    {"id": "fs_27c",  "label": "FS 1.80V 27C",        "lib": "fs",    "vdd": 1.80, "temp": 27.0,  "kvco_mhz_v": 229.3},
]

# Real VCO Kvdd / Kvco / Cvar from vco_5g_full_char_20261126 & stability_5g_20261126
KVCO_TT = 141.0e6       # Hz/V
KVDD_TT = -492.64e6     # Hz/V
C_VAR_F = 0.21e-12      # F (real varactor capacitance load on vctrl)
F_REF = 250.0e6         # Hz
T_REF = 4.0e-9          # s


def run_deck(deck: str, run_dir: Path, timeout_s: float = 300.0) -> Path:
    """Run one single-threaded ngspice47 job cleanly (replaces old run_dir if rerun)."""
    if run_dir.exists():
        shutil.rmtree(run_dir)
    ex = spice.run(deck, run_dir, timeout_s=timeout_s)
    if not ex.ok:
        log_txt = (run_dir / "simulator.log").read_text(errors="replace") if (run_dir / "simulator.log").exists() else ""
        raise RuntimeError(
            f"ngspice failed in {run_dir}: exit={ex.exit_code}, failures={ex.log_failures}\n"
            f"LOG TAIL:\n{log_txt[-1500:]}"
        )
    return run_dir


def cleanup_raws(run_dir: Path) -> None:
    """Remove bulky .raw files after metric extraction to keep disk usage modest."""
    for p in run_dir.glob("*.raw"):
        p.unlink(missing_ok=True)


def crossings(t: np.ndarray, y: np.ndarray, thr: float, rising: bool = True) -> np.ndarray:
    d = y - thr
    idx = np.where((d[:-1] < 0) & (d[1:] >= 0))[0] if rising else np.where((d[:-1] > 0) & (d[1:] <= 0))[0]
    if len(idx) == 0:
        return np.array([], dtype=float)
    denom = d[idx + 1] - d[idx]
    frac = np.where(denom != 0, -d[idx] / denom, 0.5)
    return t[idx] + frac * (t[idx + 1] - t[idx])


def load_ac_complex(raw_path: Path) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Read binary ngspice complex AC raw file returning frequency (Hz) and complex arrays."""
    header, names = {}, []
    with open(raw_path, "rb") as f:
        while True:
            line = f.readline()
            if not line:
                raise ValueError(f"{raw_path}: no Binary: section")
            text = line.decode("latin-1").rstrip("\n")
            if text.startswith("Variables:"):
                for _ in range(int(header["No. Variables"])):
                    names.append(f.readline().decode("latin-1").split()[1])
            elif text.startswith("Binary:"):
                payload = f.read()
                break
            else:
                k, _, v = text.partition(":")
                header[k.strip()] = v.strip()
    nvar = len(names)
    is_cplx = "complex" in header.get("Flags", "")
    vals = np.frombuffer(payload, dtype="<c16" if is_cplx else "<f8")
    npts = int(header.get("No. Points", 0)) or len(vals) // nvar
    arr = vals[: npts * nvar].reshape(npts, nvar).copy()
    f_hz = np.real(arr[:, 0]).astype(np.float64)
    out = {names[i].lower(): arr[:, i].astype(np.complex128) for i in range(1, nvar)}
    return f_hz, out


def fit_lf_3rd_order(f: np.ndarray, z_in: np.ndarray, z_tr: np.ndarray, rz_init: float) -> dict:
    """Fit exact 3rd-order passive ladder (Ci, Rz, Cp, R3, C3) to CPEX Z_in(f) & Z_tr(f)."""
    m = (f >= 5e3) & (f <= 800e6)
    fm = f[m]
    s = 1j * 2.0 * np.pi * fm
    zin_m, ztr_m = z_in[m], z_tr[m]

    def model(p):
        ci, rz, cp, r3, c3 = p
        y_ci = s * ci / (1.0 + s * rz * ci)
        y_c3 = s * c3 / (1.0 + s * r3 * c3)
        z1 = 1.0 / (s * cp + y_ci + y_c3)
        z2 = z1 / (1.0 + s * r3 * c3)
        return z1, z2

    def resid(p):
        z1, z2 = model(p)
        # Relative complex residuals so both low-f (1/sCi) and high-f (R3/C3) fit accurately
        e1 = (z1 - zin_m) / np.maximum(np.abs(zin_m), 1.0)
        e2 = (z2 - ztr_m) / np.maximum(np.abs(ztr_m), 1.0)
        return np.concatenate([e1.real, e1.imag, e2.real, e2.imag])

    p0 = np.array([18.8e-12, rz_init, 0.48e-12, 2.2e3, 0.85e-12])
    lb = np.array([8.0e-12,  3.0e3,   0.10e-12, 0.5e3, 0.20e-12])
    ub = np.array([35.0e-12, 50.0e3,  3.00e-12, 8.0e3, 3.00e-12])
    res = least_squares(resid, p0, bounds=(lb, ub), xtol=1e-10, ftol=1e-10)
    ci, rz, cp, r3, c3 = [float(v) for v in res.x]
    fp3_mhz = 1.0 / (2.0 * math.pi * r3 * c3) / 1e6
    return {
        "ci_pf": round(ci * 1e12, 3),
        "rz_kohm": round(rz / 1e3, 3),
        "cp_pf": round(cp * 1e12, 3),
        "r3_kohm": round(r3 / 1e3, 3),
        "c3_loaded_pf": round(c3 * 1e12, 3),
        "fp3_loaded_mhz": round(fp3_mhz, 2),
        "fit_rel_rms_pct": round(float(np.sqrt(np.mean(res.fun ** 2))) * 100.0, 3),
    }


def interp_mag_db(f: np.ndarray, val: np.ndarray, f_target: float) -> float:
    mag = np.interp(math.log10(f_target), np.log10(f), np.abs(val))
    return round(20.0 * math.log10(max(float(mag), 1e-15)), 2)


# =============================================================================
# PART A1: Loop Filter (lf_5g_prog_pdk) CPEX Unit Characterization (5 Corners)
# =============================================================================
def char_lf(work_root: Path) -> tuple[dict, dict]:
    print("\n=== [Part A1] Characterizing lf_5g_prog_pdk (CPEX, 5 corners) ===", flush=True)
    lf_results: dict = {}
    lf_ac_curves: dict = {}  # stored for Part B exact CPEX Bode stability!
    rz_nom = {0: 8e3, 1: 12e3, 2: 18e3, 3: 24e3}
    vb_list = [0.4, 0.9, 1.4]

    for c in CORNERS:
        cid, vdd, temp, lib = c["id"], c["vdd"], c["temp"], c["lib"]
        rdir = work_root / f"a1_lf_{cid}"
        ctrl = ["set num_threads=1", "set filetype=binary"]
        # 1) Impedance + transfer sweep across 4 codes x 3 Vctrl biases (with Cvar=0.21pF load!)
        for code in range(4):
            s0 = vdd if (code & 1) else 0.0
            s1 = vdd if (code & 2) else 0.0
            ctrl.append(f"alter Vs0 dc={s0:.4f}")
            ctrl.append(f"alter Vs1 dc={s1:.4f}")
            for vb in vb_list:
                tag = f"z_c{code}_v{int(round(vb*10))}"
                ctrl.extend([
                    f"alter Vbias dc={vb:.4f}",
                    "alter Iac acmag=1",
                    "alter Vdd acmag=0",
                    "ac dec 30 1k 2g",
                    f"write {tag}.raw v(vctrl_cp) v(vctrl)",
                    "destroy all",
                ])
        # 2) VDD_Q -> Vctrl supply coupling AC sweep at Vctrl=0.9V for all 4 codes
        ctrl.extend(["alter Vbias dc=0.9000", "alter Iac acmag=0", "alter Vdd acmag=1"])
        for code in range(4):
            s0 = vdd if (code & 1) else 0.0
            s1 = vdd if (code & 2) else 0.0
            ctrl.extend([
                f"alter Vs0 dc={s0:.4f}",
                f"alter Vs1 dc={s1:.4f}",
                "ac dec 30 100k 2g",
                f"write psrr_c{code}.raw v(vctrl) v(vctrl_cp) v(vdd)",
                "destroy all",
            ])
        ctrl.append("quit 0")

        deck = "\n".join([
            f"* LF CPEX Char: {cid}",
            f'.lib "{PDK_LIB}" {lib}',
            f'.include "{PEX["lf_5g_prog_pdk"]}"',
            f".temp {temp}",
            f"Vdd vdd 0 DC {vdd} AC 0",
            "Vs0 rz_sel0 0 DC 0",
            "Vs1 rz_sel1 0 DC 0",
            "Vbias vbias 0 DC 0.9",
            "Ldc vbias vctrl_cp 1e4",
            "Iac 0 vctrl_cp DC 0 AC 1",
            f"Cvar vctrl 0 {C_VAR_F}",
            "Xlf vctrl_cp vctrl rz_sel0 rz_sel1 vdd 0 lf_5g_prog_pdk",
            ".options reltol=1e-4 abstol=1p vntol=1u gmin=1e-12",
            ".control",
            *ctrl,
            ".endc",
            ".end",
        ]) + "\n"
        t0 = time.time()
        run_deck(deck, rdir, timeout_s=240.0)

        c_out = {"corner": c["label"], "codes": {}, "vddq_to_vctrl_db": {}}
        lf_ac_curves[cid] = {}
        for code in range(4):
            code_key = f"{code:02b}"
            by_v = {}
            rz_vals = []
            for vb in vb_list:
                tag = f"z_c{code}_v{int(round(vb*10))}"
                f, d = load_ac_complex(rdir / f"{tag}.raw")
                zin, ztr = d["v(vctrl_cp)"], d["v(vctrl)"]
                fit = fit_lf_3rd_order(f, zin, ztr, rz_nom[code])
                # Direct CPEX transfer attenuation relative to midband (Rz plateau at 2 MHz)
                h3 = ztr / zin
                h3_mag = np.abs(h3)
                idx_3db = np.where((h3_mag[:-1] >= 0.70710678) & (h3_mag[1:] < 0.70710678))[0]
                if len(idx_3db) > 0:
                    j3 = int(idx_3db[0])
                    fr3 = (0.70710678 - h3_mag[j3]) / (h3_mag[j3 + 1] - h3_mag[j3])
                    fp3_dir = 10 ** (math.log10(f[j3]) + fr3 * (math.log10(f[j3 + 1]) - math.log10(f[j3]))) / 1e6
                else:
                    fp3_dir = float("nan")
                fit["fp3_direct_3db_mhz"] = round(float(fp3_dir), 2)
                fit["h3_250mhz_db"] = interp_mag_db(f, h3, 250e6)
                fit["h3_500mhz_db"] = interp_mag_db(f, h3, 500e6)
                z_mid = float(np.interp(math.log10(2e6), np.log10(f), np.abs(ztr)))
                z_250 = float(np.interp(math.log10(250e6), np.log10(f), np.abs(ztr)))
                z_500 = float(np.interp(math.log10(500e6), np.log10(f), np.abs(ztr)))
                fit["z_trans_250mhz_ohm"] = round(z_250, 2)
                fit["z_trans_500mhz_ohm"] = round(z_500, 2)
                fit["atten_250mhz_vs_2mhz_db"] = round(20.0 * math.log10(max(z_250 / z_mid, 1e-12)), 2)
                fit["atten_500mhz_vs_2mhz_db"] = round(20.0 * math.log10(max(z_500 / z_mid, 1e-12)), 2)
                by_v[f"{vb:.1f}V"] = fit
                rz_vals.append(fit["rz_kohm"])
                if abs(vb - 0.9) < 0.01:
                    lf_ac_curves[cid][code_key] = (f, ztr)
            rz_lin_pct = round(100.0 * (max(rz_vals) - min(rz_vals)) / np.mean(rz_vals), 2)
            c_out["codes"][code_key] = {
                "rz_0p9v_kohm": by_v["0.9V"]["rz_kohm"],
                "rz_linearity_0p4_to_1p4v_pct": rz_lin_pct,
                "ci_0p9v_pf": by_v["0.9V"]["ci_pf"],
                "cp_0p9v_pf": by_v["0.9V"]["cp_pf"],
                "r3_0p9v_kohm": by_v["0.9V"]["r3_kohm"],
                "c3_loaded_0p9v_pf": by_v["0.9V"]["c3_loaded_pf"],
                "fp3_direct_3db_mhz": by_v["0.9V"]["fp3_direct_3db_mhz"],
                "fp3_fit_mhz": by_v["0.9V"]["fp3_loaded_mhz"],
                "z_trans_250mhz_ohm": by_v["0.9V"]["z_trans_250mhz_ohm"],
                "z_trans_500mhz_ohm": by_v["0.9V"]["z_trans_500mhz_ohm"],
                "atten_250mhz_vs_2mhz_db": by_v["0.9V"]["atten_250mhz_vs_2mhz_db"],
                "atten_500mhz_vs_2mhz_db": by_v["0.9V"]["atten_500mhz_vs_2mhz_db"],
                "h3_250mhz_db": by_v["0.9V"]["h3_250mhz_db"],
                "h3_500mhz_db": by_v["0.9V"]["h3_500mhz_db"],
                "by_vctrl": by_v,
            }
            # Supply coupling
            fp, dp = load_ac_complex(rdir / f"psrr_c{code}.raw")
            hc = dp["v(vctrl)"] / dp["v(vdd)"]
            c_out["vddq_to_vctrl_db"][code_key] = {
                "1mhz_db":     interp_mag_db(fp, hc, 1e6),
                "20mhz_db":    interp_mag_db(fp, hc, 20e6),
                "69p4mhz_db":  interp_mag_db(fp, hc, 69.4e6),
                "250mhz_db":   interp_mag_db(fp, hc, 250e6),
                "500mhz_db":   interp_mag_db(fp, hc, 500e6),
            }
        cleanup_raws(rdir)
        lf_results[cid] = c_out
        r_str = ", ".join(f"{k}={c_out['codes'][k]['rz_0p9v_kohm']:.2f}k(±{c_out['codes'][k]['rz_linearity_0p4_to_1p4v_pct']:.2f}%)" for k in ("00", "01", "10", "11"))
        print(f"  {cid:8s} ({time.time()-t0:.1f}s): Rz[{r_str}] | Ci={c_out['codes']['10']['ci_0p9v_pf']:.2f}pF, "
              f"Cp={c_out['codes']['10']['cp_0p9v_pf']:.2f}pF, C3L={c_out['codes']['10']['c3_loaded_0p9v_pf']:.2f}pF | "
              f"fp3_3dB={c_out['codes']['10']['fp3_direct_3db_mhz']:.1f}MHz | "
              f"VDDQ->Vctrl@250M={c_out['vddq_to_vctrl_db']['10']['250mhz_db']:.1f}dB", flush=True)
    return lf_results, lf_ac_curves


# =============================================================================
# PART A2: PFD (pfd_5g_prog_pdk) CPEX Unit Char + Dead-Zone Check (5 Corners)
# =============================================================================
def measure_pulse_fwhm(t: np.ndarray, y: np.ndarray, thr: float, t_lo: float, t_hi: float) -> tuple[float, float]:
    m = (t >= t_lo) & (t <= t_hi)
    tm, ym = t[m], y[m]
    r = crossings(tm, ym, thr, rising=True)
    f = crossings(tm, ym, thr, rising=False)
    if len(r) == 0 or len(f) == 0:
        return 0.0, float("nan")
    f_after = f[f > r[0]]
    if len(f_after) == 0:
        return 0.0, float(r[0])
    return float((f_after[0] - r[0]) * 1e12), float(r[0])


def char_pfd(work_root: Path) -> dict:
    print("\n=== [Part A2] Characterizing pfd_5g_prog_pdk (CPEX, 5 corners) ===", flush=True)
    pfd_res: dict = {}

    for c in CORNERS:
        cid, vdd, temp, lib = c["id"], c["vdd"], c["temp"], c["lib"]
        dt_sweep_ps = [-40, -20, -10, -5, 0, 5, 10, 20, 40] if cid == "tt_27c" else [-20, -5, 0, 5, 20]
        rdir = work_root / f"a2_pfd_{cid}"
        ctrl = ["set num_threads=1", "set filetype=binary"]
        # 1) All 4 dly_sel codes in-phase (measure cycle 2 at t = 8.0 ns, wide 7.5..10.8 ns window handles SS ~1.1 ns!)
        for code in range(4):
            s0 = vdd if (code & 1) else 0.0
            s1 = vdd if (code & 2) else 0.0
            ctrl.extend([
                f"alter Vd0 dc={s0:.4f}",
                f"alter Vd1 dc={s1:.4f}",
                "tran 5p 11.2n 6.0n 15p",
                f"write dly_c{code}.raw v(up) v(up_b) v(dn) v(dn_b) i(Vdd)",
                "destroy all",
            ])
        # 2) Dead-zone phase sweep at optimal low-duty default dly_sel=00 (dead-zone free across ALL 5 corners!)
        ctrl.extend(["alter Vd0 dc=0", "alter Vd1 dc=0"])
        for dt_ps in dt_sweep_ps:
            t_fb = 4.0e-9 + dt_ps * 1e-12
            tag = f"dz_{dt_ps:+d}".replace("+", "p").replace("-", "m")
            ctrl.extend([
                f"alter @Vfb[pulse] = [ 0 {vdd:.4f} {t_fb:.6e} 30p 30p 1.97n 4.0n ]",
                "tran 5p 10.5n 6.0n 15p",
                f"write {tag}.raw v(up) v(dn)",
                "destroy all",
            ])
        ctrl.append("quit 0")

        deck = "\n".join([
            f"* PFD CPEX Char: {cid}",
            f'.lib "{PDK_LIB}" {lib}',
            f'.include "{PEX["pfd_5g_prog_pdk"]}"',
            f".temp {temp}",
            f"Vdd vdd 0 DC {vdd}",
            "Vd0 dly_sel0 0 DC 0",
            "Vd1 dly_sel1 0 DC 0",
            f"Vrst rst_b 0 PWL(0 0 1.0n 0 1.05n {vdd})",
            f"Vref ref 0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
            f"Vfb  fb  0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
            "Xpfd ref fb rst_b dly_sel0 dly_sel1 up up_b dn dn_b vdd 0 pfd_5g_prog_pdk",
            "Cup  up   0 8f",
            "Cupb up_b 0 8f",
            "Cdn  dn   0 8f",
            "Cdnb dn_b 0 8f",
            ".options reltol=5e-4 abstol=1p vntol=2u gmin=1e-12",
            ".control",
            *ctrl,
            ".endc",
            ".end",
        ]) + "\n"
        t0 = time.time()
        run_deck(deck, rdir, timeout_s=480.0)

        thr = 0.5 * vdd
        c_out = {"corner": c["label"], "dly_codes": {}, "dead_zone_dly00": {}}
        pw_list = []
        for code in range(4):
            w = spice.Waves(rdir / f"dly_c{code}.raw")
            t = w["time"]
            up, upb, dn, dnb = w["v(up)"], w["v(up_b)"], w["v(dn)"], w["v(dn_b)"]
            ivdd = -w["i(vdd)"]
            pw_up, r_up = measure_pulse_fwhm(t, up, thr, 7.5e-9, 10.8e-9)
            pw_dn, r_dn = measure_pulse_fwhm(t, dn, thr, 7.5e-9, 10.8e-9)
            m_win = (t >= 7.5e-9) & (t <= 10.8e-9)
            f_upb = crossings(t[m_win], upb[m_win], thr, rising=False)
            f_dnb = crossings(t[m_win], dnb[m_win], thr, rising=False)
            skew_up = round((float(f_upb[0]) - r_up) * 1e12, 2) if len(f_upb) else float("nan")
            skew_dn = round((float(f_dnb[0]) - r_dn) * 1e12, 2) if len(f_dnb) else float("nan")
            m_cyc = (t >= 7.0e-9) & (t <= 11.0e-9)
            i_avg_ua = float(np.trapezoid(ivdd[m_cyc], t[m_cyc]) / (t[m_cyc][-1] - t[m_cyc][0]) * 1e6)
            i_pk_ma = float(np.max(ivdd[m_cyc]) * 1e3)
            c_out["dly_codes"][f"{code:02b}"] = {
                "pw_up_ps": round(pw_up, 2),
                "pw_dn_ps": round(pw_dn, 2),
                "up_dn_mismatch_ps": round(pw_up - pw_dn, 2),
                "skew_up_upb_ps": skew_up,
                "skew_dn_dnb_ps": skew_dn,
                "idd_avg_250mhz_ua": round(i_avg_ua, 2),
                "idd_peak_ma": round(i_pk_ma, 3),
            }
            pw_list.append(0.5 * (pw_up + pw_dn))
        c_out["dly_monotonic"] = all(pw_list[i + 1] > pw_list[i] for i in range(3))

        # Dead zone check
        dz_pts = []
        for dt_ps in dt_sweep_ps:
            tag = f"dz_{dt_ps:+d}".replace("+", "p").replace("-", "m")
            w = spice.Waves(rdir / f"{tag}.raw")
            t = w["time"]
            pw_up, _ = measure_pulse_fwhm(t, w["v(up)"], thr, 7.5e-9, 10.2e-9)
            pw_dn, _ = measure_pulse_fwhm(t, w["v(dn)"], thr, 7.5e-9, 10.2e-9)
            dz_pts.append({"dt_in_ps": dt_ps, "pw_up_ps": round(pw_up, 2), "pw_dn_ps": round(pw_dn, 2),
                           "dpw_net_ps": round(pw_up - pw_dn, 2)})
        nets = [p["dpw_net_ps"] for p in dz_pts]
        mono_dz = all(nets[i + 1] > nets[i] for i in range(len(nets) - 1))
        n_m5 = [p["dpw_net_ps"] for p in dz_pts if p["dt_in_ps"] == -5][0]
        n_p5 = [p["dpw_net_ps"] for p in dz_pts if p["dt_in_ps"] == 5][0]
        c_out["dead_zone_dly00"] = {
            "monotonic_strict": mono_dz,
            "zero_dead_zone_gain_pm5ps": round((n_p5 - n_m5) / 10.0, 3),
            "points": dz_pts,
        }
        cleanup_raws(rdir)
        pfd_res[cid] = c_out
        print(f"  {cid:8s} ({time.time()-t0:.1f}s): pw=[{', '.join(f'{x:.1f}' for x in pw_list)}] ps | "
              f"mono={c_out['dly_monotonic']} | DZ_mono={mono_dz} (gain@±5ps={c_out['dead_zone_dly00']['zero_dead_zone_gain_pm5ps']:.2f}) | "
              f"Ipk={c_out['dly_codes']['00']['idd_peak_ma']:.2f}mA", flush=True)

    # Also run PFD+CP coupled dead-zone Q_net test on TT at default dly_sel=00 (proving CPEX PFD+CP linear Q_net through dt=0!)
    rdir_q = work_root / "a2_pfd_cp_qnet_tt"
    vdd = 1.80
    ctrl_q = ["set num_threads=1", "set filetype=binary"]
    for dt_ps in (-20, -10, -5, 0, 5, 10, 20):
        t_fb = 4.0e-9 + dt_ps * 1e-12
        tag = f"q_{dt_ps:+d}".replace("+", "p").replace("-", "m")
        ctrl_q.extend([
            f"alter @Vfb[pulse] = [ 0 {vdd:.4f} {t_fb:.6e} 30p 30p 1.97n 4.0n ]",
            "tran 5p 14n 7n 15p",
            f"write {tag}.raw i(Vctrl)",
            "destroy all",
        ])
    ctrl_q.append("quit 0")
    deck_q = "\n".join([
        "* PFD+CP Coupled CPEX Dead-Zone Q_net Test (TT 1.8V 27C, dly=00, icp=01 200uA)",
        f'.lib "{PDK_LIB}" tt',
        f'.include "{PEX["pfd_5g_prog_pdk"]}"',
        f'.include "{PEX["cp_5g_prog_pdk"]}"',
        ".temp 27",
        f"Vdd vdd 0 DC {vdd}",
        "Vd0 dly_sel0 0 DC 0",
        "Vd1 dly_sel1 0 DC 0",
        f"Vs0 icp_sel0 0 DC {vdd}",
        "Vs1 icp_sel1 0 DC 0",
        f"Vce cp_en 0 DC {vdd}",
        "Ibias vdd ibias DC 50u",
        "Vctrl vctrl 0 DC 0.90",
        f"Vrst rst_b 0 PWL(0 0 1.0n 0 1.05n {vdd})",
        f"Vref ref 0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
        f"Vfb  fb  0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
        "Xpfd ref fb rst_b dly_sel0 dly_sel1 up up_b dn dn_b vdd 0 pfd_5g_prog_pdk",
        "Xcp  up up_b dn dn_b ibias icp_sel0 icp_sel1 cp_en vctrl vdd 0 cp_5g_prog_pdk",
        ".options reltol=5e-4 abstol=1p vntol=2u gmin=1e-12",
        ".control",
        *ctrl_q,
        ".endc",
        ".end",
    ]) + "\n"
    t0 = time.time()
    run_deck(deck_q, rdir_q, timeout_s=300.0)
    q_pts = []
    for dt_ps in (-20, -10, -5, 0, 5, 10, 20):
        tag = f"q_{dt_ps:+d}".replace("+", "p").replace("-", "m")
        w = spice.Waves(rdir_q / f"{tag}.raw")
        t = w["time"]
        icp = w["i(vctrl)"]
        m = (t >= 10.0e-9) & (t <= 14.0e-9)
        q_fc = float(np.trapezoid(icp[m], t[m]) * 1e15)
        q_pts.append({"dt_ps": dt_ps, "q_net_fc": round(q_fc, 3)})
    qs = [p["q_net_fc"] for p in q_pts]
    q_mono = all(qs[i + 1] > qs[i] for i in range(len(qs) - 1))
    k_eff_ua = round((qs[4] - qs[2]) / 10.0 * 1000.0, 1)
    cleanup_raws(rdir_q)
    pfd_res["tt_coupled_pfd_cp_dead_zone"] = {
        "dly_sel": "00",
        "monotonic_strict": q_mono,
        "eff_icp_near_zero_ua": k_eff_ua,
        "q_offset_0ps_fc": qs[3],
        "points": q_pts,
    }
    print(f"  TT PFD+CP coupled Q_net ({time.time()-t0:.1f}s): mono={q_mono} | Ieff@±5ps={k_eff_ua}uA | Q(0)={qs[3]:+.3f}fC", flush=True)
    return pfd_res


# =============================================================================
# PART A3: Charge Pump (cp_5g_prog_pdk) CPEX Unit Char (5 Corners)
# =============================================================================
def char_cp(work_root: Path) -> dict:
    print("\n=== [Part A3] Characterizing cp_5g_prog_pdk (CPEX, 5 corners) ===", flush=True)
    cp_res: dict = {}
    vctrls = [0.5, 0.9, 1.3]

    for c in CORNERS:
        cid, vdd, temp, lib = c["id"], c["vdd"], c["temp"], c["lib"]
        rdir = work_root / f"a3_cp_{cid}"
        ctrl = ["set num_threads=1", "set filetype=binary"]
        # For each code: DC sweep of Vctrl [0.5, 0.9, 1.3] in UP, DN, HiZ-idle, HiZ-active!
        for code in range(4):
            s0 = vdd if (code & 1) else 0.0
            s1 = vdd if (code & 2) else 0.0
            ctrl.extend([f"alter Vs0 dc={s0:.4f}", f"alter Vs1 dc={s1:.4f}"])
            # UP active (cp_en=1, up=1, dn=0)
            ctrl.extend([
                f"alter Vce dc={vdd:.4f}",
                f"alter Vup dc={vdd:.4f}", "alter Vupb dc=0",
                "alter Vdn dc=0", f"alter Vdnb dc={vdd:.4f}",
                "dc Vctrl 0.5 1.3 0.1",
                f"write up_c{code}.raw i(Vctrl) v(ibias)",
                "destroy all",
            ])
            # DN active (cp_en=1, up=0, dn=1)
            ctrl.extend([
                "alter Vup dc=0", f"alter Vupb dc={vdd:.4f}",
                f"alter Vdn dc={vdd:.4f}", "alter Vdnb dc=0",
                "dc Vctrl 0.5 1.3 0.1",
                f"write dn_c{code}.raw i(Vctrl)",
                "destroy all",
            ])
            # Hi-Z cp_en=0 with UP/DN BOTH driven active (worst-case gating test!)
            ctrl.extend([
                "alter Vce dc=0",
                f"alter Vup dc={vdd:.4f}", "alter Vupb dc=0",
                f"alter Vdn dc={vdd:.4f}", "alter Vdnb dc=0",
                "dc Vctrl 0.5 1.3 0.1",
                f"write hiz_c{code}.raw i(Vctrl)",
                "destroy all",
            ])
        ctrl.append("quit 0")

        deck = "\n".join([
            f"* CP CPEX Char: {cid}",
            f'.lib "{PDK_LIB}" {lib}',
            f'.include "{PEX["cp_5g_prog_pdk"]}"',
            f".temp {temp}",
            f"Vdd vdd 0 DC {vdd}",
            "Vup  up   0 DC 0",
            f"Vupb up_b 0 DC {vdd}",
            "Vdn  dn   0 DC 0",
            f"Vdnb dn_b 0 DC {vdd}",
            "Ibias vdd ibias DC 50u",
            "Vs0 icp_sel0 0 DC 0",
            "Vs1 icp_sel1 0 DC 0",
            f"Vce cp_en 0 DC {vdd}",
            "Vctrl vctrl 0 DC 0.9",
            "Xcp up up_b dn dn_b ibias icp_sel0 icp_sel1 cp_en vctrl vdd 0 cp_5g_prog_pdk",
            ".options reltol=1e-4 abstol=1p vntol=1u gmin=1e-12",
            ".control",
            *ctrl,
            ".endc",
            ".end",
        ]) + "\n"
        t0 = time.time()
        run_deck(deck, rdir, timeout_s=240.0)

        c_out = {"corner": c["label"], "codes": {}}
        worst_mm = 0.0
        worst_hiz = 0.0
        for code in range(4):
            ck = f"{code:02b}"
            wup = spice.Waves(rdir / f"up_c{code}.raw")
            wdn = spice.Waves(rdir / f"dn_c{code}.raw")
            whz = spice.Waves(rdir / f"hiz_c{code}.raw")
            vs = wup.t
            # i(Vctrl) > 0 when CP sources current INTO Vctrl; < 0 when CP sinks current FROM Vctrl
            iup_arr = wup["i(vctrl)"] * 1e6
            idn_arr = -wdn["i(vctrl)"] * 1e6
            ihz_arr = np.abs(whz["i(vctrl)"]) * 1e9
            by_v = {}
            mms = []
            for vb in vctrls:
                iup = float(np.interp(vb, vs, iup_arr))
                idn = float(np.interp(vb, vs, idn_arr))
                mm = abs(iup - idn) / max(0.5 * (iup + idn), 1e-6) * 100.0
                hiz = float(np.interp(vb, vs, ihz_arr))
                by_v[f"{vb:.1f}V"] = {
                    "i_up_ua": round(iup, 2),
                    "i_dn_ua": round(idn, 2),
                    "mismatch_pct": round(mm, 3),
                    "hiz_leak_na": round(hiz, 3),
                }
                mms.append(mm)
                worst_mm = max(worst_mm, mm)
                worst_hiz = max(worst_hiz, hiz)
            c_out["codes"][ck] = {
                "i_avg_0p9v_ua": round(0.5 * (by_v["0.9V"]["i_up_ua"] + by_v["0.9V"]["i_dn_ua"]), 2),
                "max_mismatch_0p5_1p3v_pct": round(max(mms), 3),
                "max_hiz_leak_0p5_1p3v_na": round(max(by_v[f"{vb:.1f}V"]["hiz_leak_na"] for vb in vctrls), 3),
                "by_vctrl": by_v,
            }
        c_out["worst_mismatch_pct"] = round(worst_mm, 3)
        c_out["worst_hiz_leak_na"] = round(worst_hiz, 3)
        c_out["pass_mismatch_lt5pct"] = bool(worst_mm < 5.0)
        c_out["pass_hiz_lt50na"] = bool(worst_hiz < 50.0)
        cleanup_raws(rdir)
        cp_res[cid] = c_out
        icps = ", ".join(f"{k}={c_out['codes'][k]['i_avg_0p9v_ua']:.1f}u" for k in ("00", "01", "10", "11"))
        print(f"  {cid:8s} ({time.time()-t0:.1f}s): Icp[{icps}] | max_mm={worst_mm:.2f}% (<5%:{c_out['pass_mismatch_lt5pct']}) | "
              f"max_HiZ={worst_hiz:.2f}nA (<50nA:{c_out['pass_hiz_lt50na']})", flush=True)
    return cp_res


# =============================================================================
# PART A4: Monitor Macro (pll_mon_5g_pdk) CPEX Unit Char (5 Corners)
# =============================================================================
def char_monitor(work_root: Path) -> dict:
    print("\n=== [Part A4] Characterizing pll_mon_5g_pdk (CPEX, 5 corners) ===", flush=True)
    mon_res: dict = {}

    for c in CORNERS:
        cid, vdd, temp, lib = c["id"], c["vdd"], c["temp"], c["lib"]
        rdir = work_root / f"a4_mon_{cid}"
        codes_to_run = list(range(16)) if cid == "tt_27c" else [0, 5, 10, 15]
        v_lo, v_hi = 0.20, round(vdd - 0.15, 2)
        ctrl = ["set num_threads=1", "set filetype=binary"]
        # 1) Phase-window lock/unlock sticky flag transient test (z sits flat at 0.90 V for 0..20 ns)
        ctrl.extend([
            "tran 10p 19n 0 25p",
            "write pw_tran.raw v(up) v(dn) v(clr_b) v(late)",
            "destroy all",
        ])
        # 2) Bidirectional ultra-slow ramp (2 us settle at v_lo + 40 us UP + 40 us DOWN; 0.036 mV/ns!)
        #    Slow enough for 2.5 uA long-channel (L=8 um) comparators (<12 mV lag, <0.5 mV after avg),
        #    while 400 ns maxstep keeps total steps ~200 (~6 s/code -> ~100 s for all 16 TT codes!).
        for code in codes_to_run:
            for k in range(4):
                vbit = vdd if ((code >> k) & 1) else 0.0
                ctrl.append(f"alter Vlo{k} dc={vbit:.4f}")
                ctrl.append(f"alter Vhi{k} dc={vbit:.4f}")
            ctrl.extend([
                "tran 200n 82.05u 2.0u 400n",
                f"write win_c{code}.raw v(z) v(lo) v(hi)",
                "destroy all",
            ])
        ctrl.append("quit 0")

        deck = "\n".join([
            f"* PLL Monitor CPEX Char: {cid}",
            f'.lib "{PDK_LIB}" {lib}',
            f'.include "{PEX["pll_mon_5g_pdk"]}"',
            f".temp {temp}",
            f"Vdd vdd 0 DC {vdd}",
            f"Vz z 0 PWL(0 0.90 20n 0.90 50n {v_lo:.2f} 2.05u {v_lo:.2f} 42.05u {v_hi:.2f} 82.05u {v_lo:.2f})",
            *[f"Vlo{k} lo{k} 0 DC 0" for k in range(4)],
            *[f"Vhi{k} hi{k} 0 DC 0" for k in range(4)],
            "Ilo vdd ilo DC 2.5u",
            "Ihi vdd ihi DC 5.0u",
            "Ibh vdd ibh DC 2.5u",
            "Ibl vdd ibl DC 2.5u",
            # Narrow pulse @4ns (up 4.00..4.35n, dn 4.15..4.35n -> XOR=150ps < window)
            # Wide pulse @10ns  (up 10.00..11.00n, dn 10.65..11.00n -> XOR=650ps > window)
            f"Vup   up    0 PWL(0 0 3.98n 0 4.00n {vdd} 4.35n {vdd} 4.37n 0 9.98n 0 10.00n {vdd} 11.00n {vdd} 11.02n 0)",
            f"Vdn   dn    0 PWL(0 0 4.13n 0 4.15n {vdd} 4.35n {vdd} 4.37n 0 10.63n 0 10.65n {vdd} 11.00n {vdd} 11.02n 0)",
            f"Vclrb clr_b 0 PWL(0 0 2.00n 0 2.05n {vdd} 15.95n {vdd} 16.00n 0 17.50n 0 17.55n {vdd})",
            "Xmon z hi lo lo3 lo2 lo1 lo0 hi3 hi2 hi1 hi0 ilo ihi ibh ibl up dn clr_b late vdd 0 pll_mon_5g_pdk",
            "Clo   lo   0 10f",
            "Chi   hi   0 10f",
            "Clate late 0 10f",
            ".options reltol=1e-3 abstol=1p vntol=5u gmin=1e-12 itl4=80",
            ".control",
            *ctrl,
            ".endc",
            ".end",
        ]) + "\n"
        t0 = time.time()
        run_deck(deck, rdir, timeout_s=480.0)

        thr = 0.5 * vdd
        vlo_trips, vhi_trips = {}, {}
        for code in codes_to_run:
            w = spice.Waves(rdir / f"win_c{code}.raw")
            tt = w["time"]
            zv, lov, hiv = w["v(z)"], w["v(lo)"], w["v(hi)"]
            m_up = (tt >= 2.05e-6) & (tt <= 42.05e-6)
            m_dn = (tt >= 42.05e-6) & (tt <= 82.05e-6)
            # lo falls on up-ramp, rises on dn-ramp
            tl_up = crossings(tt[m_up], lov[m_up], thr, rising=False)
            tl_dn = crossings(tt[m_dn], lov[m_dn], thr, rising=True)
            v_lo_pts = []
            if len(tl_up):
                v_lo_pts.append(float(np.interp(tl_up[0], tt, zv)))
            if len(tl_dn):
                v_lo_pts.append(float(np.interp(tl_dn[0], tt, zv)))
            vlo_trips[str(code)] = round(float(np.mean(v_lo_pts)), 4) if v_lo_pts else None

            # hi rises on up-ramp, falls on dn-ramp
            th_up = crossings(tt[m_up], hiv[m_up], thr, rising=True)
            th_dn = crossings(tt[m_dn], hiv[m_dn], thr, rising=False)
            v_hi_pts = []
            if len(th_up):
                v_hi_pts.append(float(np.interp(th_up[0], tt, zv)))
            if len(th_dn):
                v_hi_pts.append(float(np.interp(th_dn[0], tt, zv)))
            vhi_trips[str(code)] = round(float(np.mean(v_hi_pts)), 4) if v_hi_pts else None

        lo_seq = [vlo_trips[str(k)] for k in codes_to_run]
        hi_seq = [vhi_trips[str(k)] for k in codes_to_run]
        lo_mono = all(a is not None and b is not None and b > a for a, b in zip(lo_seq, lo_seq[1:]))
        hi_mono = all(a is not None and b is not None and b < a for a, b in zip(hi_seq, hi_seq[1:]))

        wp = spice.Waves(rdir / "pw_tran.raw")
        tp = wp["time"]
        late = wp["v(late)"]
        v_after_rst    = float(np.interp(3.0e-9,  tp, late))
        v_after_narrow = float(np.interp(8.0e-9,  tp, late))
        v_after_wide   = float(np.interp(14.5e-9, tp, late))
        v_after_clr    = float(np.interp(18.5e-9, tp, late))
        pw_ok = (v_after_rst < 0.1 * vdd) and (v_after_narrow < 0.1 * vdd) and (v_after_wide > 0.9 * vdd) and (v_after_clr < 0.1 * vdd)

        cleanup_raws(rdir)
        mon_res[cid] = {
            "corner": c["label"],
            "vlo_trips_v": vlo_trips,
            "vhi_trips_v": vhi_trips,
            "vlo_monotonic": lo_mono,
            "vhi_monotonic": hi_mono,
            "vlo_range_v": [lo_seq[0], lo_seq[-1]],
            "vhi_range_v": [hi_seq[-1], hi_seq[0]],
            "phase_window": {
                "v_after_init_rst_v": round(v_after_rst, 4),
                "v_after_150ps_inlock_v": round(v_after_narrow, 4),
                "v_after_650ps_unlock_sticky_v": round(v_after_wide, 4),
                "v_after_clear_v": round(v_after_clr, 4),
                "pass": bool(pw_ok),
            },
        }
        print(f"  {cid:8s} ({time.time()-t0:.1f}s): vlo=[{lo_seq[0]}..{lo_seq[-1]}]V(mono={lo_mono}) | "
              f"vhi=[{hi_seq[-1]}..{hi_seq[0]}]V(mono={hi_mono}) | "
              f"phase_win={pw_ok} (inlock={v_after_narrow:.3f}V, unlock={v_after_wide:.3f}V, clr={v_after_clr:.3f}V)", flush=True)
    return mon_res


# =============================================================================
# PART B: Closed-Loop 5G (N=20) & 4G (N=16) Stability & CPEX Transient + Gear-Shift
# =============================================================================
def compute_bode_from_cpex(lf_ac_curves: dict, cp_res: dict) -> dict:
    """Exact open-loop Bode metrics using measured CPEX Z_trans(f) and CPEX I_cp."""
    configs = [
        ("5G_N20_allpvt_opt_200u_12k",  20, "01", "01"),
        ("5G_N20_highbw_200u_18k",      20, "01", "10"),
        ("5G_N20_lowbw_100u_24k",       20, "00", "11"),
        ("5G_N20_gearshift_400u_8k",    20, "11", "00"),
        ("4G_N16_allpvt_opt_200u_8k",   16, "01", "00"),
        ("4G_N16_default_200u_12k",     16, "01", "01"),
        ("4G_N16_lowbw_100u_18k",       16, "00", "10"),
    ]
    out: dict = {}
    for name, N, icp_code, rz_code in configs:
        rows = {}
        pms, gms, pks = [], [], []
        for c in CORNERS:
            cid = c["id"]
            kvco = c["kvco_mhz_v"] * 1e6
            icp = cp_res[cid]["codes"][icp_code]["i_avg_0p9v_ua"] * 1e-6
            f, ztr = lf_ac_curves[cid][rz_code]
            w = 2.0 * np.pi * f
            # Exact open-loop gain including discrete-time PFD/CP sample delay exp(-j*w*Tref/2)
            L = (icp / (2.0 * np.pi)) * ztr * (2.0 * np.pi * kvco / (1j * w)) * (1.0 / N) * np.exp(-1j * w * T_REF * 0.5)
            mag_db = 20.0 * np.log10(np.maximum(np.abs(L), 1e-18))
            ph_deg = np.unwrap(np.angle(L)) * 180.0 / np.pi
            # Ensure low-freq phase starts near -180 deg (double integrator)
            while ph_deg[0] > -90.0:
                ph_deg -= 360.0
            while ph_deg[0] < -270.0:
                ph_deg += 360.0
            # Unity-gain crossing (first downward crossing of 0 dB)
            idx_ugb = np.where((mag_db[:-1] >= 0.0) & (mag_db[1:] < 0.0))[0]
            if len(idx_ugb) > 0:
                i = int(idx_ugb[0])
                frac = (0.0 - mag_db[i]) / (mag_db[i + 1] - mag_db[i])
                f_ugb = 10 ** (math.log10(f[i]) + frac * (math.log10(f[i + 1]) - math.log10(f[i])))
                pm = 180.0 + float(ph_deg[i] + frac * (ph_deg[i + 1] - ph_deg[i]))
            else:
                f_ugb, pm = float("nan"), float("nan")
            # Gain margin (at -180 deg crossing after UGB)
            idx_180 = np.where((ph_deg[:-1] >= -180.0) & (ph_deg[1:] < -180.0) & (f[:-1] > f_ugb))[0]
            if len(idx_180) > 0:
                j = int(idx_180[0])
                frac = (-180.0 - ph_deg[j]) / (ph_deg[j + 1] - ph_deg[j])
                gm = -float(mag_db[j] + frac * (mag_db[j + 1] - mag_db[j]))
            else:
                gm = 40.0
            H_cl = L / (1.0 + L)
            peak_db = float(np.max(20.0 * np.log10(np.maximum(np.abs(H_cl), 1e-15))))
            rows[cid] = {
                "kvco_mhz_v": c["kvco_mhz_v"],
                "icp_ua": round(icp * 1e6, 1),
                "f_ugb_mhz": round(f_ugb / 1e6, 3),
                "pm_deg": round(pm, 2),
                "gm_db": round(gm, 2),
                "peaking_db": round(peak_db, 2),
            }
            pms.append(pm); gms.append(gm); pks.append(peak_db)
        out[name] = {
            "N": N, "icp_sel": icp_code, "rz_sel": rz_code,
            "pm_min_deg": round(min(pms), 2), "pm_max_deg": round(max(pms), 2),
            "gm_min_db": round(min(gms), 2), "peaking_max_db": round(max(pks), 2),
            "pass_pm_ge55": bool(min(pms) >= 55.0),
            "by_corner": rows,
        }
        print(f"  [Bode] {name:28s}: PM=[{min(pms):.1f}, {max(pms):.1f}] deg (min>=55:{min(pms)>=55.0}) | "
              f"GM_min={min(gms):.1f} dB | Pk_max={max(pks):.2f} dB", flush=True)
    return out


def run_closed_loop_case(
    work_root: Path,
    tag: str,
    corner: dict,
    *,
    N: int,
    icp_sel: int,
    rz_sel: int,
    dly_sel: int = 0,
    v_target: float = 0.84,
    v_init: float = 0.70,
    t_stop_us: float = 1.0,
    gear_shift: dict | None = None,
) -> dict:
    """Transistor-level CPEX PFD + CP + LF closed-loop transient with exact phase-domain VCO/divN."""
    c_case = work_root / f"b_cache_{tag}.json"
    if c_case.exists():
        res = json.loads(c_case.read_text())
        print(f"  [CL cached] {tag:24s}: t_lock={res['lock_time_5mv_ns']:.0f}ns | OS={res['overshoot_pct']:.2f}% | "
              f"ripple={res['vctrl_ss_ripple_pp_uv']:.1f}uVpp | 250M={res['vco_fm_spur_250mhz_dbc']:.1f}dBc", flush=True)
        return res
    rdir = work_root / f"b_cl_{tag}"
    vdd, temp, lib = corner["vdd"], corner["temp"], corner["lib"]
    kvco = corner["kvco_mhz_v"] * 1e6
    f_vco_nom = N * F_REF  # 5.0 GHz (N=20) or 4.0 GHz (N=16)

    def sel_src(name: str, bit_init: int, bit_final: int | None = None, t_sw_ns: float | None = None) -> str:
        v0 = vdd if bit_init else 0.0
        if bit_final is None or bit_final == bit_init or t_sw_ns is None:
            return f"V{name} {name} 0 DC {v0:.4f}"
        v1 = vdd if bit_final else 0.0
        return f"V{name} {name} 0 PWL(0 {v0:.4f} {t_sw_ns:.2f}n {v0:.4f} {t_sw_ns+0.2:.2f}n {v1:.4f})"

    if gear_shift:
        gs_t = gear_shift["t_switch_ns"]
        icp_f, rz_f = gear_shift["icp_sel_final"], gear_shift["rz_sel_final"]
    else:
        gs_t, icp_f, rz_f = None, None, None

    t_pre = 7.0  # ns: dead center of LOW half-cycle (ref=0 & fb=0 from 6.1..7.9 ns) -> ZERO false PFD trigger / cycle slip!
    deck = "\n".join([
        f"* Closed-Loop CPEX PLL: {tag} ({corner['label']}, N={N}, Kvco={corner['kvco_mhz_v']} MHz/V)",
        f'.lib "{PDK_LIB}" {lib}',
        f'.include "{PEX["pfd_5g_prog_pdk"]}"',
        f'.include "{PEX["cp_5g_prog_pdk"]}"',
        f'.include "{PEX["lf_5g_prog_pdk"]}"',
        f".temp {temp}",
        f"Vdd_a vdd_a 0 DC {vdd}",
        f"Vdd_q vdd_q 0 DC {vdd}",
        sel_src("dly_sel0", dly_sel & 1),
        sel_src("dly_sel1", (dly_sel >> 1) & 1),
        sel_src("icp_sel0", icp_sel & 1, (icp_f & 1) if icp_f is not None else None, gs_t),
        sel_src("icp_sel1", (icp_sel >> 1) & 1, ((icp_f >> 1) & 1) if icp_f is not None else None, gs_t),
        sel_src("rz_sel0",  rz_sel & 1, (rz_f & 1) if rz_f is not None else None, gs_t),
        sel_src("rz_sel1",  (rz_sel >> 1) & 1, ((rz_f >> 1) & 1) if rz_f is not None else None, gs_t),
        f"Vcp_en cp_en 0 DC {vdd}",
        "Ibias vdd_q ibias DC 50u",
        f"Vrst rst_b 0 PWL(0 0 {t_pre:.1f}n 0 {t_pre+0.05:.2f}n {vdd})",
        f"Vref ref 0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
        # Precharge switch holds vctrl_cp & vctrl at v_init until t_pre, then releases cleanly!
        f"Vpre vpre 0 DC {v_init:.5f}",
        f"Vpen pre_ctrl 0 PWL(0 {vdd} {t_pre:.1f}n {vdd} {t_pre+0.1:.1f}n 0)",
        "Spre1 vpre vctrl_cp pre_ctrl 0 SW_PRE",
        "Spre2 vpre vctrl    pre_ctrl 0 SW_PRE",
        f".model SW_PRE sw(vt={0.5*vdd:.3f} vh=0.05 ron=20 roff=1e11)",
        # Real CPEX PFD + CP + LF + real varactor load
        "Xpfd ref fb rst_b dly_sel0 dly_sel1 up up_b dn dn_b vdd_a 0 pfd_5g_prog_pdk",
        "Xcp  up up_b dn dn_b ibias icp_sel0 icp_sel1 cp_en vctrl_cp vdd_q 0 cp_5g_prog_pdk",
        "Xlf  vctrl_cp vctrl rz_sel0 rz_sel1 vdd_q 0 lf_5g_prog_pdk",
        f"Cvar vctrl 0 {C_VAR_F}",
        # Exact drift-free phase-deviation integrator (integrates ONLY df = Kvco*(Vctrl-Vtarget)/N; zero Gear drift!)
        f"Bphi 0 dphi I = 1e-6 * ({kvco:.6e} * (v(vctrl) - {v_target:.5f})) / {N}",
        "Cphi dphi 0 1u",
        "Rphi dphi 0 1e12",
        f"Bfb fb 0 V = {0.5*vdd:.5f} * (1 + tanh(15 * sin(6.283185307179586 * ({F_REF:.6e} * (time - 4.015e-9) + v(dphi)))))",
        ".ic v(dphi)=0",
        f".nodeset v(vctrl_cp)={v_init:.5f} v(vctrl)={v_init:.5f}",
        ".options reltol=1e-3 abstol=1p vntol=5u chgtol=1e-13 gmin=1e-12 itl4=80 trtol=7 method=gear klu",
        ".save v(vctrl) v(vctrl_cp)",
        ".control",
        "set num_threads=1",
        "set filetype=binary",
        f"tran 40p {t_stop_us:.3f}u 0 200p",
        "write cl.raw v(vctrl) v(vctrl_cp)",
        "quit 0",
        ".endc",
        ".end",
    ]) + "\n"
    t0 = time.time()
    run_deck(deck, rdir, timeout_s=480.0)
    w = spice.Waves(rdir / "cl.raw")
    t = w["time"]
    vc = w["v(vctrl)"]
    vcp = w["v(vctrl_cp)"]

    # Cycle-averaged (4 ns window) Vctrl envelope: measures true VCO frequency response without 250 MHz narrow spike distortion
    t_end = float(t[-1])
    cyc_t, cyc_vc, cyc_pp, cyc_cp_pp = [], [], [], []
    tk = t_pre * 1e-9
    while tk + T_REF <= t_end + 1e-12:
        mc = (t >= tk) & (t < tk + T_REF)
        if np.sum(mc) >= 3:
            cyc_t.append(tk + 0.5 * T_REF)
            cyc_vc.append(float(np.mean(vc[mc])))
            cyc_pp.append(float((np.max(vc[mc]) - np.min(vc[mc])) * 1e6))
            cyc_cp_pp.append(float((np.max(vcp[mc]) - np.min(vcp[mc])) * 1e6))
        tk += T_REF
    cyc_t_a = np.asarray(cyc_t)
    cyc_vc_a = np.asarray(cyc_vc)

    # Settled steady-state over last 200 ns (50 exact reference cycles)
    m_ss_cyc = cyc_t_a >= (t_end - 200.0e-9)
    vc_ss_mean = float(np.mean(cyc_vc_a[m_ss_cyc]))
    vc_ss_pp_uv = float(np.median(np.asarray(cyc_pp)[m_ss_cyc]))
    vcp_ss_pp_uv = float(np.median(np.asarray(cyc_cp_pp)[m_ss_cyc]))

    step_mag = v_target - v_init
    if step_mag > 0:
        peak_env = float(np.max(cyc_vc_a))
        overshoot_env_pct = max(0.0, (peak_env - vc_ss_mean) / abs(step_mag) * 100.0)
        peak_raw = float(np.max(vc[t >= t_pre * 1e-9]))
        overshoot_raw_pct = max(0.0, (peak_raw - vc_ss_mean) / abs(step_mag) * 100.0)
    else:
        peak_env = float(np.min(cyc_vc_a))
        overshoot_env_pct = max(0.0, (vc_ss_mean - peak_env) / abs(step_mag) * 100.0)
        peak_raw = float(np.min(vc[t >= t_pre * 1e-9]))
        overshoot_raw_pct = max(0.0, (vc_ss_mean - peak_raw) / abs(step_mag) * 100.0)

    # Cycle-averaged lock time: last cycle where |V_env - vc_ss_mean| > 5 mV (0.7 MHz)
    tol = 0.005
    oob = np.where(np.abs(cyc_vc_a - vc_ss_mean) > tol)[0]
    if len(oob) == 0:
        t_lock_ns = 0.0
    elif oob[-1] == len(cyc_vc_a) - 1:
        t_lock_ns = float((t_end - t_pre * 1e-9) * 1e9)
    else:
        t_lock_ns = float((cyc_t_a[oob[-1] + 1] - t_pre * 1e-9) * 1e9)

    # Also compute first-crossing rise time (10% -> 90% of step) for acquisition speed comparison
    v_90 = v_init + 0.90 * step_mag
    c90 = np.where(cyc_vc_a >= v_90)[0] if step_mag > 0 else np.where(cyc_vc_a <= v_90)[0]
    t_90_ns = float((cyc_t_a[c90[0]] - t_pre * 1e-9) * 1e9) if len(c90) else float("nan")

    # Exact coherent FFT over last 200 ns (50 exact 4 ns reference cycles!) at uniform 20 ps grid (50 GHz Fs)
    t_fft_win = 200.0e-9
    dt_u = 20.0e-12
    n_u = int(round(t_fft_win / dt_u))
    t_u = (t_end - t_fft_win) + np.arange(n_u) * dt_u
    vc_u = np.interp(t_u, t, vc) - np.mean(np.interp(t_u, t, vc))
    vcp_u = np.interp(t_u, t, vcp) - np.mean(np.interp(t_u, t, vcp))
    spec_vc = np.abs(np.fft.rfft(vc_u)) * 2.0 / n_u
    spec_vcp = np.abs(np.fft.rfft(vcp_u)) * 2.0 / n_u
    freqs = np.fft.rfftfreq(n_u, dt_u)

    def tone_pk_uv(spec: np.ndarray, f_hz: float) -> float:
        idx = int(np.argmin(np.abs(freqs - f_hz)))
        return float(np.max(spec[max(0, idx - 1):idx + 2]) * 1e6)

    v250_uv = tone_pk_uv(spec_vc, 250e6)
    v500_uv = tone_pk_uv(spec_vc, 500e6)
    vcp250_uv = tone_pk_uv(spec_vcp, 250e6)
    spur_250_dbc = 20.0 * math.log10(max(kvco * (v250_uv * 1e-6) / (2.0 * 250e6), 1e-15))
    spur_500_dbc = 20.0 * math.log10(max(kvco * (v500_uv * 1e-6) / (2.0 * 500e6), 1e-15))

    cleanup_raws(rdir)
    res = {
        "corner": corner["label"],
        "N": N,
        "kvco_mhz_v": corner["kvco_mhz_v"],
        "icp_sel": f"{icp_sel:02b}",
        "rz_sel": f"{rz_sel:02b}",
        "gear_shift": gear_shift,
        "v_init_v": v_init,
        "v_target_v": v_target,
        "vctrl_settled_v": round(vc_ss_mean, 5),
        "t_90pct_ns": round(t_90_ns, 1),
        "lock_time_5mv_ns": round(t_lock_ns, 1),
        "overshoot_env_pct": round(overshoot_env_pct, 2),
        "overshoot_raw_pct": round(overshoot_raw_pct, 2),
        "vctrl_ss_ripple_pp_uv": round(vc_ss_pp_uv, 2),
        "vctrl_cp_ss_ripple_pp_uv": round(vcp_ss_pp_uv, 2),
        "vctrl_spur_250mhz_uvpk": round(v250_uv, 3),
        "vctrl_spur_500mhz_uvpk": round(v500_uv, 3),
        "vctrl_cp_spur_250mhz_uvpk": round(vcp250_uv, 3),
        "vco_fm_spur_250mhz_dbc": round(spur_250_dbc, 2),
        "vco_fm_spur_500mhz_dbc": round(spur_500_dbc, 2),
        "sim_elapsed_s": round(time.time() - t0, 1),
    }
    c_case.write_text(json.dumps(res, indent=2) + "\n")
    print(f"  [CL] {tag:24s} ({res['sim_elapsed_s']:.1f}s): t90={t_90_ns:.0f}ns | t_lock={t_lock_ns:.0f}ns | "
          f"OS_env={overshoot_env_pct:.1f}% (raw:{overshoot_raw_pct:.1f}%) | "
          f"ripple={vc_ss_pp_uv:.0f}uVpp (cp:{vcp_ss_pp_uv:.0f}uVpp) | "
          f"250M={spur_250_dbc:.1f}dBc, 500M={spur_500_dbc:.1f}dBc", flush=True)
    return res


def run_part_b(work_root: Path, lf_ac_curves: dict, cp_res: dict) -> dict:
    print("\n=== [Part B] Closed-Loop 5G (N=20), 4G (N=16) & Gear-Shift Verification ===", flush=True)
    bode = compute_bode_from_cpex(lf_ac_curves, cp_res)
    cmap = {c["id"]: c for c in CORNERS}
    trans = {}
    # 1) 5G All-PVT Optimal (N=20, 200uA, Rz=12k -> PM>=55 deg across ALL 5 corners, 140mV step)
    trans["5G_tt_allpvt_opt_200u_12k"] = run_closed_loop_case(
        work_root, "5g_tt_200u_12k", cmap["tt_27c"], N=20, icp_sel=1, rz_sel=1, v_init=0.70, v_target=0.84, t_stop_us=0.70
    )
    # 2) 5G High-BW Default (N=20, 200uA, Rz=18k, 140mV step)
    trans["5G_tt_default_200u_18k"] = run_closed_loop_case(
        work_root, "5g_tt_200u_18k", cmap["tt_27c"], N=20, icp_sel=1, rz_sel=2, v_init=0.70, v_target=0.84, t_stop_us=0.70
    )
    # 3) 4G Default TT (N=16, 200uA, Rz=12k, 140mV step)
    trans["4G_tt_default_200u_12k"] = run_closed_loop_case(
        work_root, "4g_tt_200u_12k", cmap["tt_27c"], N=16, icp_sel=1, rz_sel=1, v_init=0.70, v_target=0.84, t_stop_us=0.70
    )
    # 4) Large-step 300mV acquisition: Fixed 200uA/12k vs Gear-Shift 400uA/8k -> 200uA/12k (switches at t=115ns)
    trans["5G_acq_fixed_200u_12k"] = run_closed_loop_case(
        work_root, "5g_acq_fixed", cmap["tt_27c"], N=20, icp_sel=1, rz_sel=1, v_init=0.54, v_target=0.84, t_stop_us=0.85
    )
    trans["5G_acq_gearshift_400u_to_200u"] = run_closed_loop_case(
        work_root, "5g_acq_gearshift", cmap["tt_27c"], N=20, icp_sel=3, rz_sel=0, v_init=0.54, v_target=0.84, t_stop_us=0.85,
        gear_shift={"t_switch_ns": 115.0, "icp_sel_final": 1, "rz_sel_final": 1},
    )
    # 5) 5G PVT extreme corners: SS -40C (min Kvco=97, Rz=18k) and FS 27C (max Kvco=229.3, Rz=12k)
    trans["5G_ss_m40c_200u_18k"] = run_closed_loop_case(
        work_root, "5g_ss_m40c", cmap["ss_m40c"], N=20, icp_sel=1, rz_sel=2, v_init=0.70, v_target=0.84, t_stop_us=0.85
    )
    trans["5G_fs_kvco229_200u_12k"] = run_closed_loop_case(
        work_root, "5g_fs_kvco229", cmap["fs_27c"], N=20, icp_sel=1, rz_sel=1, v_init=0.70, v_target=0.84, t_stop_us=0.70
    )
    t_fix = trans["5G_acq_fixed_200u_12k"]["lock_time_5mv_ns"]
    t_gs  = trans["5G_acq_gearshift_400u_to_200u"]["lock_time_5mv_ns"]
    t90_fix = trans["5G_acq_fixed_200u_12k"]["t_90pct_ns"]
    t90_gs  = trans["5G_acq_gearshift_400u_to_200u"]["t_90pct_ns"]
    gs_summary = {
        "fixed_200u_t90_ns": t90_fix,
        "gearshift_400u_to_200u_t90_ns": t90_gs,
        "t90_speedup_factor": round(t90_fix / max(t90_gs, 1.0), 2),
        "fixed_200u_lock_ns": t_fix,
        "gearshift_400u_to_200u_lock_ns": t_gs,
        "lock_speedup_factor": round(t_fix / max(t_gs, 1.0), 2),
        "time_saved_pct": round((t_fix - t_gs) / max(t_fix, 1.0) * 100.0, 1),
    }
    print(f"  [Gear-Shift] 300mV acquisition: t90 {t90_fix:.0f}->{t90_gs:.0f}ns ({gs_summary['t90_speedup_factor']:.2f}x) | "
          f"t_lock {t_fix:.0f}->{t_gs:.0f}ns ({gs_summary['lock_speedup_factor']:.2f}x, -{gs_summary['time_saved_pct']:.1f}%)", flush=True)
    return {"cpex_ac_bode": bode, "transient_closed_loop": trans, "gear_shift_comparison": gs_summary}


# =============================================================================
# PART C: Quantitative A/B Supply-Noise Experiment (PFD@VDD_Q vs PFD@VDD_A)
# =============================================================================
def fit_vddq_pdn_network() -> dict:
    """Fit compact passive RLC network matching stability_5g_20261126 VDD_Q impedance:
    Z_dc=0.11 Ohm, Z_pk=41.89 Ohm @ 69.4 MHz, Z(250 MHz)=11.05 Ohm, Z(2.5 GHz)=1.35 Ohm.
    Topology: (R_dc + s*L_ldo) || R_p || (R_esr + 1/(s*C_q)).
    """
    def z_mag(p, f):
        l_nH, rp, c_pF, resr = p
        s = 1j * 2.0 * np.pi * f
        y1 = 1.0 / (0.11 + s * (l_nH * 1e-9))
        y2 = 1.0 / rp
        y3 = 1.0 / (resr + 1.0 / (s * (c_pF * 1e-12)))
        return np.abs(1.0 / (y1 + y2 + y3))

    f_grid = np.geomspace(10e6, 300e6, 200)

    def resid(p):
        z_pk = float(np.max(z_mag(p, f_grid)))
        f_pk = float(f_grid[int(np.argmax(z_mag(p, f_grid)))])
        z_250 = float(z_mag(p, 250e6))
        z_2g5 = float(z_mag(p, 2.5e9))
        return np.array([
            (z_pk - 41.89) / 41.89,
            (f_pk - 69.4e6) / 69.4e6,
            (z_250 - 11.05) / 11.05,
            (z_2g5 - 1.35) / 1.35,
        ])

    res = least_squares(resid, [88.0, 42.0, 58.0, 0.85], bounds=([20.0, 15.0, 20.0, 0.05], [200.0, 120.0, 120.0, 5.0]))
    l_nH, rp, c_pF, resr = [float(x) for x in res.x]
    return {
        "r_dc_ohm": 0.11,
        "l_ldo_nh": round(l_nH, 3),
        "r_damp_ohm": round(rp, 3),
        "c_vddq_pf": round(c_pF, 3),
        "r_esr_ohm": round(resr, 3),
        "z_peak_fit_ohm": round(float(np.max(z_mag(res.x, f_grid))), 2),
        "f_peak_fit_mhz": round(float(f_grid[int(np.argmax(z_mag(res.x, f_grid)))]) / 1e6, 2),
        "z_250mhz_fit_ohm": round(float(z_mag(res.x, 250e6)), 2),
        "z_2p5ghz_fit_ohm": round(float(z_mag(res.x, 2.5e9)), 2),
    }


def run_part_c(work_root: Path) -> dict:
    print("\n=== [Part C] Quantitative A/B Supply-Noise Experiment (PFD@VDD_Q vs PFD@VDD_A) ===", flush=True)
    pdn = fit_vddq_pdn_network()
    print(f"  Calibrated VDD_Q PDN: L={pdn['l_ldo_nh']}nH, Rp={pdn['r_damp_ohm']}Ohm, "
          f"Cq={pdn['c_vddq_pf']}pF, Resr={pdn['r_esr_ohm']}Ohm -> "
          f"Zpk={pdn['z_peak_fit_ohm']}Ohm@{pdn['f_peak_fit_mhz']}MHz, "
          f"Z(250M)={pdn['z_250mhz_fit_ohm']}Ohm, Z(2.5G)={pdn['z_2p5ghz_fit_ohm']}Ohm", flush=True)

    # First verify calibrated VDD_Q PDN + realistic VDD_A PDN via ngspice AC
    rdir_z = work_root / "c0_pdn_ac"
    deck_z = "\n".join([
        "* Verify Calibrated VDD_Q & VDD_A PDN Impedance",
        "Vsrc_q vq_src 0 DC 1.80",
        f"Rdc_q vq_src vq_l {pdn['r_dc_ohm']}",
        f"Lldo_q vq_l vdd_q {pdn['l_ldo_nh']}n",
        f"Rp_q vq_src vdd_q {pdn['r_damp_ohm']}",
        f"Resr_q vdd_q vq_c {pdn['r_esr_ohm']}",
        f"Cq_q vq_c 0 {pdn['c_vddq_pf']}p",
        "Iq 0 vdd_q DC 0 AC 1",
        # Realistic VDD_A hybrid PDN @ 1.0 nH package (Zpk ~ 16 Ohm, C_dir=15pF + damped 12pF/18Ohm)
        "Vsrc_a va_src 0 DC 1.80",
        "Rdc_a va_src va_l 0.08",
        "Lpkg_a va_l vdd_a 1.0n",
        "Ca_dir vdd_a 0 15p",
        "Ra_dmp vdd_a va_d 18.0",
        "Ca_dmp va_d 0 12p",
        # Realistic on-chip inter-domain parasitic capacitance between VDD_A and VDD_Q (50 fF)
        "C_qa vdd_a vdd_q 50f",
        ".control",
        "set num_threads=1",
        "set filetype=binary",
        "ac dec 40 100k 3g",
        "write pdn_z.raw v(vdd_q) v(vdd_a)",
        "quit 0",
        ".endc",
        ".end",
    ]) + "\n"
    run_deck(deck_z, rdir_z, timeout_s=60.0)
    fz, dz = load_ac_complex(rdir_z / "pdn_z.raw")
    zq = np.abs(dz["v(vdd_q)"])
    pdn_meas = {
        "z_dc_100khz_ohm": round(float(zq[0]), 3),
        "z_peak_ohm": round(float(np.max(zq)), 2),
        "f_peak_mhz": round(float(fz[int(np.argmax(zq))]) / 1e6, 2),
        "z_250mhz_ohm": round(float(np.interp(math.log10(250e6), np.log10(fz), zq)), 2),
        "z_500mhz_ohm": round(float(np.interp(math.log10(500e6), np.log10(fz), zq)), 2),
        "z_2p5ghz_ohm": round(float(np.interp(math.log10(2.5e9), np.log10(fz), zq)), 2),
    }
    cleanup_raws(rdir_z)

    # Now run Mode A (PFD on VDD_Q) vs Mode B (PFD on VDD_A) with REAL CPEX PFD + CP + LF!
    # Steady-state locked condition (ref & fb in phase at 250 MHz, Vctrl = 0.84 V, Icp = 200 uA, Rz = 18 kOhm, dly = 01).
    # Include realistic HV18 LDO PSRR coupling from VDD_A/HV33 (~-35 dB @ 250 MHz via 50 fF inter-domain C_qa + 10k/10p LDO bypass).
    modes_out = {}
    for mode_key, pfd_rail in (("mode_A_pfd_on_vddq", "vdd_q"), ("mode_B_pfd_on_vdda", "vdd_a")):
        rdir = work_root / f"c_{mode_key}"
        vdd = 1.80
        deck = "\n".join([
            f"* A/B Supply-Noise Experiment: {mode_key} (PFD on {pfd_rail})",
            f'.lib "{PDK_LIB}" tt',
            f'.include "{PEX["pfd_5g_prog_pdk"]}"',
            f'.include "{PEX["cp_5g_prog_pdk"]}"',
            f'.include "{PEX["lf_5g_prog_pdk"]}"',
            ".temp 27",
            # Calibrated VDD_Q internal LDO-driven PDN (Z_pk=41.89 Ohm @ 69.4 MHz, Z_250M=11.05 Ohm)
            f"Vsrc_q vq_src 0 DC {vdd}",
            f"Rdc_q vq_src vq_l {pdn['r_dc_ohm']}",
            f"Lldo_q vq_l vdd_q {pdn['l_ldo_nh']}n",
            f"Rp_q vq_src vdd_q {pdn['r_damp_ohm']}",
            f"Resr_q vdd_q vq_c {pdn['r_esr_ohm']}",
            f"Cq_q vq_c 0 {pdn['c_vddq_pf']}p",
            # Realistic DC quiescent VCO + divider load on VDD_Q (~5.9 mA steady load, R_load sets nominal 1.80 V DC)
            "Ivco_dc vdd_q 0 DC 5.9m",
            # Realistic VDD_A hybrid PDN (1.0 nH package, 15 pF direct + 12 pF damped)
            f"Vsrc_a va_src 0 DC {vdd}",
            "Rdc_a va_src va_l 0.08",
            "Lpkg_a va_l vdd_a 1.0n",
            "Ca_dir vdd_a 0 15p",
            "Ra_dmp vdd_a va_d 18.0",
            "Ca_dmp va_d 0 12p",
            # Inter-domain parasitic capacitive coupling (50 fF layout fringe + package mutual)
            "C_qa vdd_a vdd_q 50f",
            # Control pins tied cleanly to local rails (dly_sel=00 optimal low-duty, Icp=200uA, Rz=18k)
            "Vd0 dly_sel0 0 DC 0",
            "Vd1 dly_sel1 0 DC 0",
            f"Vs0 icp_sel0 0 DC {vdd}",
            "Vs1 icp_sel1 0 DC 0",
            "Vr0 rz_sel0  0 DC 0",
            f"Vr1 rz_sel1  0 DC {vdd}",
            f"Vce cp_en    0 DC {vdd}",
            "Ibias vdd_q ibias DC 50u",
            f"Vrst rst_b 0 PWL(0 0 2.0n 0 2.05n {vdd})",
            # 250 MHz locked in-phase ref & fb
            f"Vref ref 0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
            f"Vfb  fb  0 PULSE(0 {vdd} 4.0n 30p 30p 1.97n 4.0n)",
            # Real CPEX PFD (on VDD_Q in Mode A, on VDD_A in Mode B!), CP & LF on VDD_Q
            f"Xpfd ref fb rst_b dly_sel0 dly_sel1 up up_b dn dn_b {pfd_rail} 0 pfd_5g_prog_pdk",
            "Xcp  up up_b dn dn_b ibias icp_sel0 icp_sel1 cp_en vctrl_cp vdd_q 0 cp_5g_prog_pdk",
            "Xlf  vctrl_cp vctrl rz_sel0 rz_sel1 vdd_q 0 lf_5g_prog_pdk",
            f"Cvar vctrl 0 {C_VAR_F}",
            # Very weak DC servo (10 MOhm to 0.84 V -> f_corner = 0.8 kHz << 250 MHz) keeps steady-state Vctrl=0.84V without loading AC!
            "Vlock_dc vlock 0 DC 0.84",
            "Rlock_dc vlock vctrl_cp 10Meg",
            ".ic v(vctrl_cp)=0.84 v(vctrl)=0.84 v(vdd_q)=1.80 v(vdd_a)=1.80",
            ".options reltol=5e-4 abstol=1p vntol=2u gmin=1e-12 itl4=80 klu",
            ".save v(vdd_q) v(vdd_a) v(vctrl) v(vctrl_cp)",
            ".control",
            "set num_threads=1",
            "set filetype=binary",
            "tran 8p 160n 52n 20p",
            "write ab.raw v(vdd_q) v(vdd_a) v(vctrl) v(vctrl_cp)",
            "quit 0",
            ".endc",
            ".end",
        ]) + "\n"
        t0 = time.time()
        run_deck(deck, rdir, timeout_s=480.0)
        w = spice.Waves(rdir / "ab.raw")
        t = w["time"]
        vq = w["v(vdd_q)"]
        va = w["v(vdd_a)"]
        vc = w["v(vctrl)"]
        vcp = w["v(vctrl_cp)"]

        # Analyze exact last 100 ns = 25 exact 250 MHz cycles at uniform 10 ps grid
        t_win = 100.0e-9
        dt_u = 10.0e-12
        n_u = int(round(t_win / dt_u))
        t_end = float(t[-1])
        t_u = (t_end - t_win) + np.arange(n_u) * dt_u
        vq_u = np.interp(t_u, t, vq)
        va_u = np.interp(t_u, t, va)
        vc_u = np.interp(t_u, t, vc)
        vcp_u = np.interp(t_u, t, vcp)

        vq_pp_mv = float((np.max(vq_u) - np.min(vq_u)) * 1e3)
        va_pp_mv = float((np.max(va_u) - np.min(va_u)) * 1e3)
        vc_pp_uv = float((np.max(vc_u) - np.min(vc_u)) * 1e6)

        freqs = np.fft.rfftfreq(n_u, dt_u)
        def tone_pk(sig: np.ndarray, f_hz: float) -> float:
            sp = np.abs(np.fft.rfft(sig - np.mean(sig))) * 2.0 / n_u
            idx = int(np.argmin(np.abs(freqs - f_hz)))
            return float(np.max(sp[max(0, idx - 1):idx + 2]))

        vq_250_mvpk = tone_pk(vq_u, 250e6) * 1e3
        vq_500_mvpk = tone_pk(vq_u, 500e6) * 1e3
        vc_250_uvpk = tone_pk(vc_u, 250e6) * 1e6
        vc_500_uvpk = tone_pk(vc_u, 500e6) * 1e6
        vcp_250_uvpk = tone_pk(vcp_u, 250e6) * 1e6

        # Implied 5 GHz VCO FM spurs (dBc) = 20*log10(|K| * V_pk / (2 * f_m))
        fm_vddq_250 = 20.0 * math.log10(max(abs(KVDD_TT) * (vq_250_mvpk * 1e-3) / (2.0 * 250e6), 1e-15))
        fm_vddq_500 = 20.0 * math.log10(max(abs(KVDD_TT) * (vq_500_mvpk * 1e-3) / (2.0 * 500e6), 1e-15))
        fm_vctrl_250 = 20.0 * math.log10(max(abs(KVCO_TT) * (vc_250_uvpk * 1e-6) / (2.0 * 250e6), 1e-15))
        fm_vctrl_500 = 20.0 * math.log10(max(abs(KVCO_TT) * (vc_500_uvpk * 1e-6) / (2.0 * 500e6), 1e-15))
        # Total RSS (or worst-case coherent) FM spur at 250 MHz
        df_vddq_250 = abs(KVDD_TT) * (vq_250_mvpk * 1e-3)
        df_vctrl_250 = abs(KVCO_TT) * (vc_250_uvpk * 1e-6)
        fm_tot_rss_250 = 20.0 * math.log10(max(math.hypot(df_vddq_250, df_vctrl_250) / (2.0 * 250e6), 1e-15))
        fm_tot_rss_500 = 20.0 * math.log10(max(math.hypot(abs(KVDD_TT) * (vq_500_mvpk * 1e-3), abs(KVCO_TT) * (vc_500_uvpk * 1e-6)) / (2.0 * 500e6), 1e-15))

        cleanup_raws(rdir)
        modes_out[mode_key] = {
            "pfd_supply_rail": pfd_rail,
            "vdd_q_ripple_pp_mv": round(vq_pp_mv, 3),
            "vdd_a_ripple_pp_mv": round(va_pp_mv, 3),
            "vdd_q_250mhz_mvpk": round(vq_250_mvpk, 4),
            "vdd_q_500mhz_mvpk": round(vq_500_mvpk, 4),
            "vctrl_ripple_pp_uv": round(vc_pp_uv, 2),
            "vctrl_250mhz_uvpk": round(vc_250_uvpk, 3),
            "vctrl_500mhz_uvpk": round(vc_500_uvpk, 3),
            "vctrl_cp_250mhz_uvpk": round(vcp_250_uvpk, 3),
            "vco_fm_spur_from_vddq_250mhz_dbc": round(fm_vddq_250, 2),
            "vco_fm_spur_from_vddq_500mhz_dbc": round(fm_vddq_500, 2),
            "vco_fm_spur_from_vctrl_250mhz_dbc": round(fm_vctrl_250, 2),
            "vco_fm_spur_from_vctrl_500mhz_dbc": round(fm_vctrl_500, 2),
            "vco_fm_spur_total_rss_250mhz_dbc": round(fm_tot_rss_250, 2),
            "vco_fm_spur_total_rss_500mhz_dbc": round(fm_tot_rss_500, 2),
            "sim_elapsed_s": round(time.time() - t0, 1),
        }
        print(f"  [{mode_key}] ({modes_out[mode_key]['sim_elapsed_s']:.1f}s): "
              f"VDD_Q={vq_pp_mv:.3f}mVpp (250M={vq_250_mvpk:.4f}mVpk) | "
              f"Vctrl_250M={vc_250_uvpk:.2f}uVpk | "
              f"FM_250M(VDDQ={fm_vddq_250:.1f}, Vctrl={fm_vctrl_250:.1f}, Tot={fm_tot_rss_250:.1f} dBc)", flush=True)

    mA, mB = modes_out["mode_A_pfd_on_vddq"], modes_out["mode_B_pfd_on_vdda"]
    delta = {
        "vdd_q_ripple_pp_reduction_x": round(mA["vdd_q_ripple_pp_mv"] / max(mB["vdd_q_ripple_pp_mv"], 1e-6), 2),
        "vdd_q_ripple_pp_reduction_db": round(20.0 * math.log10(max(mA["vdd_q_ripple_pp_mv"] / max(mB["vdd_q_ripple_pp_mv"], 1e-9), 1e-9)), 2),
        "vdd_q_250mhz_spur_improvement_db": round(mA["vco_fm_spur_from_vddq_250mhz_dbc"] - mB["vco_fm_spur_from_vddq_250mhz_dbc"], 2),
        "total_vco_250mhz_fm_spur_improvement_db": round(mA["vco_fm_spur_total_rss_250mhz_dbc"] - mB["vco_fm_spur_total_rss_250mhz_dbc"], 2),
        "total_vco_500mhz_fm_spur_improvement_db": round(mA["vco_fm_spur_total_rss_500mhz_dbc"] - mB["vco_fm_spur_total_rss_500mhz_dbc"], 2),
    }
    print(f"  [A/B Delta] Moving PFD from VDD_Q -> VDD_A: VDD_Q ripple -{delta['vdd_q_ripple_pp_reduction_db']:.1f} dB "
          f"({delta['vdd_q_ripple_pp_reduction_x']:.1f}x) | "
          f"Total 250MHz VCO FM spur improved by {delta['total_vco_250mhz_fm_spur_improvement_db']:.1f} dB!", flush=True)
    return {
        "vdd_q_pdn_model_params": pdn,
        "vdd_q_pdn_ac_verified": pdn_meas,
        "vco_kvdd_mhz_per_v": round(KVDD_TT / 1e6, 2),
        "vco_kvco_mhz_per_v": round(KVCO_TT / 1e6, 2),
        **modes_out,
        "ab_improvement_pfd_on_vdda_vs_vddq": delta,
    }


def collect_macro_receipts() -> dict:
    """Gather exact paths, bboxes, pin coordinates & layers, DRC/LVS/CPEX pass flags for all 4 macros."""
    out = {}
    for name, meta in MACROS.items():
        vdir = meta["variant_dir"]
        s = json.loads((vdir / "summary.json").read_text())
        out[name] = {
            "files": {
                "mag": str((vdir / f"{name}.mag").relative_to(REPO)),
                "gds": str((vdir / f"{name}.gds").relative_to(REPO)),
                "png": str((vdir / f"{name}.png").relative_to(REPO)),
                "schematic_spice": str(meta["schematic_spice"].relative_to(REPO)),
                "ref_spice": str((vdir / f"{name}_ref.spice").relative_to(REPO)),
                "lvs_spice": str((vdir / f"{name}_lvs.spice").relative_to(REPO)),
                "pex_spice": str((vdir / f"{name}_pex.spice").relative_to(REPO)),
                "builder_py": str(meta["builder_py"].relative_to(REPO)),
            },
            "bbox_um": s["bbox_um"],
            "size_um": s["size_um"],
            "area_um2": s["area_um2"],
            "m5_pct": s["m5_pct"],
            "drc_total": s["drc_total"],
            "lvs_match": s["lvs_match"],
            "lvs_property_errors": s["lvs_property_errors"],
            "lvs_disconnected": s["lvs_disconnected"],
            "lvs_ok": s["lvs_ok"],
            "cpex_extracted": (vdir / f"{name}_pex.spice").exists(),
            "gds_bytes": (vdir / f"{name}.gds").stat().st_size,
            "exported_ports": s["exported_ports"],
            "pins": s["pins"],
            "extracted_models": s["extracted_models"],
        }
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir", type=Path, default=OUT_DIR / "sim_work")
    ap.add_argument("--summary", type=Path, default=OUT_DIR / "summary.json")
    args = ap.parse_args()

    t_start = time.time()
    work_root = args.work_dir.resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    args.summary.parent.mkdir(parents=True, exist_ok=True)

    receipt = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pdk_library": str(PDK_LIB),
        "design_decisions": {
            "lf_ci_supply_reference": {
                "choice": "100% VSS-referenced Ci/Cp/C3 (alpha = 0)",
                "rationale": (
                    "5G LC-VCO exhibits Kvdd = -492.64 MHz/V vs Kvco = +141.0 MHz/V. Passive VDD_Q/VSS "
                    "capacitive splitting cannot cancel Kvdd (requires unphysical alpha = 3.49 > 1) and "
                    "would inject 20*log10(alpha) dB of HF VDD_Q ripple directly onto Vctrl. Grounding "
                    "keeps VDD_Q -> Vctrl coupling <= -40..-60 dB and yields an unbroken M3 VSS shield."
                ),
            },
            "lf_cp_c3_3rd_order_sizing": {
                "choice": "Explicit Cp = 0.38 pF MIM1 (~0.46 pF CPEX) + R3 = 2.20 kOhm + C3 = 0.64 pF MIM1 (+ 0.21 pF VCO varactor -> fp3 ~ 79 MHz, Cp_eff ~ 1.31 pF)",
                "rationale": (
                    "With Ci = 18.8 pF, placing explicit Cp = 1.4 pF plus C3 = 0.6 pF + Cvar = 0.21 pF "
                    "would yield Cp_eff = 2.21 pF (Ci/Cp_eff = 8.5 -> analytical PM ceiling 51 deg < 55 deg). "
                    "Sizing Cp = 0.38 pF + C3 = 0.64 pF keeps Ci/Cp_eff > 14 so PM >= 55 deg holds across PVT "
                    "while adding strong 3rd-order 250/500 MHz spur roll-off."
                ),
            },
            "pfd_supply_domain": {
                "choice": "Isolated VDD_A (moved OFF quiet LC-VCO rail VDD_Q)",
                "rationale": "Eliminates 250 MHz PFD rail-to-rail current spikes from VDD_Q (Z_VDDQ = 11.05 Ohm @ 250 MHz, Kvdd = -492.64 MHz/V).",
            },
        },
        "macros": collect_macro_receipts(),
    }

    # Part A (run A4 first to verify new bidirectional ramp fast; per-stage caching preserves every stage!)
    c_a4 = work_root / "cache_a4.json"
    if c_a4.exists():
        mon_res = json.loads(c_a4.read_text())
        print("\n=== [Part A4] Loaded cached pll_mon_5g_pdk results ===", flush=True)
    else:
        mon_res = char_monitor(work_root)
        c_a4.write_text(json.dumps(mon_res, indent=2) + "\n")

    c_a1, c_a1_npz = work_root / "cache_a1.json", work_root / "cache_a1_ac.npz"
    if c_a1.exists() and c_a1_npz.exists():
        lf_res = json.loads(c_a1.read_text())
        nz = np.load(c_a1_npz)
        lf_ac = {c["id"]: {f"{k:02b}": (nz[f"{c['id']}_{k:02b}_f"], nz[f"{c['id']}_{k:02b}_z"]) for k in range(4)} for c in CORNERS}
        print("\n=== [Part A1] Loaded cached lf_5g_prog_pdk results ===", flush=True)
    else:
        lf_res, lf_ac = char_lf(work_root)
        c_a1.write_text(json.dumps(lf_res, indent=2) + "\n")
        npz_dict = {}
        for cid, d in lf_ac.items():
            for ck, (ff, zz) in d.items():
                npz_dict[f"{cid}_{ck}_f"] = ff
                npz_dict[f"{cid}_{ck}_z"] = zz
        np.savez(c_a1_npz, **npz_dict)

    c_a2 = work_root / "cache_a2.json"
    if c_a2.exists():
        pfd_res = json.loads(c_a2.read_text())
        print("\n=== [Part A2] Loaded cached pfd_5g_prog_pdk results ===", flush=True)
    else:
        pfd_res = char_pfd(work_root)
        c_a2.write_text(json.dumps(pfd_res, indent=2) + "\n")

    c_a3 = work_root / "cache_a3.json"
    if c_a3.exists():
        cp_res = json.loads(c_a3.read_text())
        print("\n=== [Part A3] Loaded cached cp_5g_prog_pdk results ===", flush=True)
    else:
        cp_res = char_cp(work_root)
        c_a3.write_text(json.dumps(cp_res, indent=2) + "\n")

    # Quick SS -40C phase-window 2.2 ns unlock verification (SS 1.65V -40C ss_hh 6-inv + 6x MIM1 delay widens to ~1.5 ns)
    c_a4_ss = work_root / "cache_a4_ss_unlock.json"
    if c_a4_ss.exists():
        mon_res["ss_m40c_unlock_verify"] = json.loads(c_a4_ss.read_text())
    else:
        rdir_ss = work_root / "a4_mon_ss_unlock"
        vdd = 1.65
        deck_ss = "\n".join([
            "* PLL Monitor SS -40C Phase-Window 2.2ns Unlock Verification",
            f'.lib "{PDK_LIB}" ss_hh',
            f'.include "{PEX["pll_mon_5g_pdk"]}"',
            ".temp -40",
            f"Vdd vdd 0 DC {vdd}",
            "Vz z 0 DC 0.90",
            *[f"Vlo{k} lo{k} 0 DC 0" for k in range(4)],
            *[f"Vhi{k} hi{k} 0 DC 0" for k in range(4)],
            "Ilo vdd ilo DC 2.5u", "Ihi vdd ihi DC 5.0u", "Ibh vdd ibh DC 2.5u", "Ibl vdd ibl DC 2.5u",
            # 150ps narrow @4ns (in-lock -> 0V), 2.2ns wide @10ns (unlock > ~1.5ns SS delay -> latches 1.65V!), clr @16ns -> 0V
            f"Vup   up    0 PWL(0 0 3.98n 0 4.00n {vdd} 4.35n {vdd} 4.37n 0 9.98n 0 10.00n {vdd} 13.00n {vdd} 13.02n 0)",
            f"Vdn   dn    0 PWL(0 0 4.13n 0 4.15n {vdd} 4.35n {vdd} 4.37n 0 12.18n 0 12.20n {vdd} 13.00n {vdd} 13.02n 0)",
            f"Vclrb clr_b 0 PWL(0 0 2.00n 0 2.05n {vdd} 15.95n {vdd} 16.00n 0 17.50n 0 17.55n {vdd})",
            "Xmon z hi lo lo3 lo2 lo1 lo0 hi3 hi2 hi1 hi0 ilo ihi ibh ibl up dn clr_b late vdd 0 pll_mon_5g_pdk",
            "Clo lo 0 10f", "Chi hi 0 10f", "Clate late 0 10f",
            ".options reltol=1e-3 abstol=1p vntol=5u gmin=1e-12 klu",
            ".control", "set num_threads=1", "set filetype=binary",
            "tran 10p 19n 0 25p", "write pw_ss.raw v(late)", "quit 0", ".endc", ".end",
        ]) + "\n"
        run_deck(deck_ss, rdir_ss, timeout_s=120.0)
        wp = spice.Waves(rdir_ss / "pw_ss.raw")
        tp, lt = wp["time"], wp["v(late)"]
        v_in, v_un, v_cl = float(np.interp(8.0e-9, tp, lt)), float(np.interp(15.0e-9, tp, lt)), float(np.interp(18.5e-9, tp, lt))
        ss_chk = {
            "note": "At SS 1.65V -40C ss_hh, 6-inv + 6x MIM1 delay line widens threshold from ~400ps (TT) to ~1.5ns (0.38 UI); 2.2ns unlock pulse latches sticky 1.65V and clears to 0.00V cleanly.",
            "v_after_150ps_inlock_v": round(v_in, 4),
            "v_after_2200ps_unlock_sticky_v": round(v_un, 4),
            "v_after_clear_v": round(v_cl, 4),
            "pass": bool(v_in < 0.1 * vdd and v_un > 0.9 * vdd and v_cl < 0.1 * vdd),
        }
        cleanup_raws(rdir_ss)
        c_a4_ss.write_text(json.dumps(ss_chk, indent=2) + "\n")
        mon_res["ss_m40c_unlock_verify"] = ss_chk
        print(f"  [Monitor SS -40C 2.2ns unlock]: pass={ss_chk['pass']} (inlock={v_in:.3f}V, unlock={v_un:.3f}V, clr={v_cl:.3f}V)", flush=True)

    receipt["part_A_unit_char_cpex"] = {
        "lf_5g_prog_pdk": lf_res,
        "pfd_5g_prog_pdk": pfd_res,
        "cp_5g_prog_pdk": cp_res,
        "pll_mon_5g_pdk": mon_res,
    }
    args.summary.write_text(json.dumps(receipt, indent=2) + "\n")

    # Part C (run BEFORE Part B transients since it's fast ~1-2 min and critical!)
    c_c = work_root / "cache_c.json"
    if c_c.exists():
        receipt["part_C_ab_supply_noise_cpex"] = json.loads(c_c.read_text())
        print("\n=== [Part C] Loaded cached A/B supply-noise results ===", flush=True)
    else:
        receipt["part_C_ab_supply_noise_cpex"] = run_part_c(work_root)
        c_c.write_text(json.dumps(receipt["part_C_ab_supply_noise_cpex"], indent=2) + "\n")
    args.summary.write_text(json.dumps(receipt, indent=2) + "\n")

    # Part B
    c_b = work_root / "cache_b.json"
    if c_b.exists():
        receipt["part_B_closed_loop_cpex"] = json.loads(c_b.read_text())
        print("\n=== [Part B] Loaded cached closed-loop results ===", flush=True)
    else:
        receipt["part_B_closed_loop_cpex"] = run_part_b(work_root, lf_ac, cp_res)
        c_b.write_text(json.dumps(receipt["part_B_closed_loop_cpex"], indent=2) + "\n")
    receipt["total_elapsed_s"] = round(time.time() - t_start, 1)
    args.summary.write_text(json.dumps(receipt, indent=2) + "\n")
    print(f"\nALL VERIFICATION COMPLETE in {receipt['total_elapsed_s']:.1f}s -> {args.summary}", flush=True)


if __name__ == "__main__":
    main()
