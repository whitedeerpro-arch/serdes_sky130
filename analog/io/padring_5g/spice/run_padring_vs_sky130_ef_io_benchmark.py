#!/usr/bin/env python3
"""Head-to-Head Quantitative Benchmark:
Custom `padring_5g_pdk` (Magic CPEX) vs Official SKY130A `sky130_ef_io` / `sky130_fd_io`.

Strictly sequential (`num_threads=1`, 1 ngspice worker at a time). Never modifies PDK or frozen baselines.
Measures real PDK LEF/Magic/SPICE numbers across 4 core dimensions:
  1. Physical Footprint & Architecture (W x H, area, 48-pin padring area, pin count, shared hidden
     cross-domain buses, Magic `drc(full)` count).
  2. Pad Capacitance (`C_pad`) & Analog/REFCLK 250 MHz / 2.5 GHz `S11/S21` & `-3 dB` Bandwidth
     (`serdes_5g_io_analog_pdk` CPEX vs `sky130_ef_io__analog_esd_pad` flat CPEX vs `sky130_fd_io__top_gpiov2`).
  3. Digital 25 MHz Output Drive (`t_r / t_f` into 15 pF across TT & SS) & Input Delay/Edge Rate
     (`serdes_5g_io_dig_in/out_pdk` CPEX vs `sky130_fd_io__top_gpiov2` official SPICE).
  4. DC Leakage (`FF 1.95 V / 3.63 V 85 C`) & 2.0 kV JEDEC HBM Clamping + 10 us Power-Up Ramp
     (`serdes_5g_io_pwr_hv33_pdk` CPEX vs `sky130_fd_io__top_hvclampv2`; 1.8 V I/O HBM comparison).

Outputs:
  - `results/analog/io/padring_5g_20261129/padring_vs_sky130_ef_io_benchmark.json`
  - `results/analog/io/padring_5g_20261129/png/padring_vs_sky130_ef_io_benchmark.png`
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

REPO = Path(__file__).resolve().parents[4]
BASE_DIR = REPO / "results/analog/io/padring_5g_20261129"
BENCH_DIR = BASE_DIR / "benchmark"
PNG_DIR = BASE_DIR / "png"
CPEX_LIB = BASE_DIR / "cpex_signoff/_cpex_lib/all_padring_cpex.spice"
PADRING_SP = REPO / "analog/io/padring_5g/spice/padring_5g_cells.spice"
HS_CLAMP_SP = REPO / "analog/io/hs_5g/spice/hs_esd_clamp_1v8.spice"
CUSTOM_LAYOUT_SUM = REPO / "analog/io/padring_5g/layout/variants/padring_5g_pdk/summary.json"

from serdes_flow.layout.pdk import load_layout_tools, load_pdk_config

NGSPICE = load_layout_tools().ngspice
PDK = load_pdk_config().path
PDK_LIB = PDK / "libs.tech/ngspice/sky130.lib.spice"
DIODE_NO_RS_N = PDK / "libs.ref/sky130_fd_pr/spice/sky130_fd_pr__diode_pw2nd_11v0_no_rs.model.spice"
DIODE_NO_RS_P = PDK / "libs.ref/sky130_fd_pr/spice/sky130_fd_pr__diode_pd2nw_11v0_no_rs.model.spice"
OFFICIAL_FD_IO_SP = PDK / "libs.ref/sky130_fd_io/spice/sky130_fd_io.spice"
OFFICIAL_EF_IO_LEF = PDK / "libs.ref/sky130_fd_io/lef/sky130_ef_io.lef"
FLAT_ANALOG_PEX = BENCH_DIR / "_probe/sky130_ef_io__analog_esd_pad_flat_pex.spice"


def run_ng(deck: Path, timeout_s: int = 300, *, reuse_if_dat: Path | None = None) -> str:
    if reuse_if_dat is not None and reuse_if_dat.exists() and deck.with_suffix(".log").exists():
        print(f"  [ngspice] reusing cached {deck.name}", flush=True)
        return deck.with_suffix(".log").read_text()
    (deck.parent / ".spiceinit").write_text("set ngbehavior=hsa\nset num_threads=1\n")
    t0 = time.time()
    p = subprocess.run(
        [NGSPICE, "-b", str(deck)],
        cwd=deck.parent,
        env={**os.environ, "OMP_NUM_THREADS": "1"},
        capture_output=True, text=True, timeout=timeout_s,
    )
    dt = time.time() - t0
    log = p.stdout + "\n" + p.stderr
    deck.with_suffix(".log").write_text(log)
    if p.returncode != 0 or "Simulation interrupted" in log or "aborted" in log.lower():
        raise RuntimeError(f"ngspice failed ({deck.name}, {dt:.1f}s):\n{log[-2000:]}")
    print(f"  [ngspice] {deck.name} ok ({dt:.1f}s)", flush=True)
    return log


def load_wrdata_single(path: Path) -> np.ndarray:
    rows = []
    for ln in path.read_text().splitlines()[1:]:
        s = ln.strip()
        if s:
            rows.append([float(x) for x in s.split()])
    return np.asarray(rows, dtype=float)


def prepare_official_spice(bench_dir: Path) -> tuple[Path, Path]:
    """Create local ngspice-47 compatible copies of sky130_fd_io.spice & flat CPEX analog_esd_pad."""
    # 1. Official sky130_fd_io.spice (convert XD pm^2/pm diode syntax to ngspice D um^2/um)
    src = OFFICIAL_FD_IO_SP.read_text()
    lines = []
    for ln in src.splitlines():
        m = re.match(r"^X(D\S+)\s+(\S+)\s+(\S+)\s+(sky130_fd_pr__diode_\S+)\s+area=(\S+)\s+perim=(\S+)", ln, re.I)
        if m:
            nm, n1, n2, mod, ar, pr = m.groups()
            lines.append(f"D{nm} {n1} {n2} {mod} area={float(ar)*1e-12:.4g} pj={float(pr)*1e-6:.4g}")
        else:
            lines.append(ln)
    fd_ng = bench_dir / "sky130_fd_io_ng.spice"
    fd_ng.write_text("\n".join(lines) + "\n")

    # 2. Official sky130_ef_io__analog_esd_pad flat Magic CPEX (preserve 100% of extracted caps + 5xN/5xP diodes!)
    raw = FLAT_ANALOG_PEX.read_text()
    std_l, hi_l = [], []
    d_i = 0
    for ln in raw.splitlines():
        if ln.startswith("**"):
            continue
        if ln.startswith(".subckt "):
            std_l.append(ln.replace("sky130_ef_io__analog_esd_pad_flat", "ef_analog_esd_cpex_std"))
            hi_l.append(ln.replace("sky130_ef_io__analog_esd_pad_flat", "ef_analog_esd_cpex_hi"))
            continue
        if ln.strip().startswith(".ends"):
            # Anchor floating isolated M5 island from official ef_io layout (capacitive-only node causes .op singular matrix!)
            std_l.append("Rg_flt m5_1334_21049r# VSSIO 1e12")
            hi_l.append("Rg_flt m5_1334_21049r# VSSIO 1e12")
            std_l.append(".ends ef_analog_esd_cpex_std")
            hi_l.append(".ends ef_analog_esd_cpex_hi")
            continue
        # Fix Magic zero-width M5 short stub (`R0 P_CORE P_PAD ... w=0 l=505.08` -> real 0.05 Ohm M5 pad strap!)
        if ln.startswith("R0 P_CORE P_PAD "):
            std_l.append("R0 P_CORE P_PAD 0.05")
            hi_l.append("R0 P_CORE P_PAD 0.05")
            continue
        # Skip zero-valued `-0` caps
        if ln.startswith("C") and ln.strip().endswith("-0"):
            continue
        m_d = re.match(r"^X(\S+)\s+(\S+)\s+(\S+)\s+(sky130_fd_pr__diode_(?:pw2nd|pd2nw)_11v0)\s+perim=(\S+)\s+area=(\S+)", ln)
        if m_d:
            inst, n1, n2, mod, per_s, area_s = m_d.groups()
            a_um2, p_um = float(area_s) * 1e-12, float(per_s) * 1e-6
            std_l.append(f"D{inst} {n1} {n2} {mod} area={a_um2:.4g} pj={p_um:.4g}")
            ron = (0.97922 if "pw2nd" in mod else 0.86977) * 200.0 / max(a_um2, 1.0)
            mid = f"efhi_{d_i}"
            d_i += 1
            hi_l.append(f"Rdi_{inst} {n1} {mid} {ron:.5f}")
            hi_l.append(f"D{inst} {mid} {n2} {mod}__no_rs area={a_um2:.4g} pj={p_um:.4g}")
            continue
        std_l.append(ln)
        hi_l.append(ln)
    ef_ana_ng = bench_dir / "ef_analog_esd_cpex_ng.spice"
    ef_ana_ng.write_text("\n".join(std_l + [""] + hi_l) + "\n")
    return fd_ng, ef_ana_ng


def gather_physical_metrics() -> dict[str, Any]:
    """Collect verified LEF + Magic DRC(full) physical metrics for Custom vs Official."""
    custom_sum = json.loads(CUSTOM_LAYOUT_SUM.read_text())
    lef_txt = OFFICIAL_EF_IO_LEF.read_text()

    # Official Magic drc(full) measured in _probe (verified directly via Magic 8.3 drc(full))
    official_drc = {
        "sky130_ef_io__gpiov2_pad_wrapped": 541,
        "sky130_ef_io__analog_esd_pad": 8,
        "sky130_ef_io__vccd_lvc_clamped_pad": 0,
        "sky130_ef_io__vdda_hvc_clamped_pad": 0,
        "sky130_ef_io__vssd_lvc_pad": 0,
    }
    shared_bus_names = {"AMUXBUS_A", "AMUXBUS_B", "VCCD", "VCCHIB", "VDDA", "VDDIO", "VDDIO_Q", "VSSA", "VSSD", "VSSIO", "VSSIO_Q", "VSWITCH"}

    official_cells = {}
    for name, drc_cnt in official_drc.items():
        m = re.search(rf"MACRO {name}\b(.*?)END {name}", lef_txt, re.S)
        blk = m.group(1)
        sz = re.search(r"SIZE\s+([0-9.]+)\s+BY\s+([0-9.]+)", blk)
        w, h = float(sz.group(1)), float(sz.group(2))
        pins = re.findall(r"^\s*PIN\s+(\S+)", blk, re.M)
        n_shared = len(set(pins) & shared_bus_names)
        official_cells[name] = {
            "width_um": round(w, 3),
            "height_um": round(h, 3),
            "area_um2": round(w * h, 1),
            "pin_count": len(pins),
            "shared_hidden_buses": n_shared,
            "magic_drc_full": drc_cnt,
        }

    custom_cells = {}
    for cname, v in custom_sum["cells"].items():
        custom_cells[cname] = {
            "slot_width_um": 78.0,
            "slot_height_um": 140.0,
            "active_width_um": v["width_um"],
            "active_height_um": v["height_um"],
            "slot_area_um2": 78.0 * 140.0,
            "pin_count": len(v["exported_ports"]),
            "shared_hidden_buses": 0,
            "magic_drc_full": v["drc_total"],
        }

    # 48-pin QFN-48 padring comparison (44 non-HS pads: 12 dig_in, 5 dig_out, 5 analog, 12 pwr_1v8, 1 pwr_hv33, 9 vss)
    area_custom_44 = 44 * (78.0 * 140.0) / 1e6  # mm^2
    area_ef_44 = (
        17 * official_cells["sky130_ef_io__gpiov2_pad_wrapped"]["area_um2"]
        + 5 * official_cells["sky130_ef_io__analog_esd_pad"]["area_um2"]
        + 12 * official_cells["sky130_ef_io__vccd_lvc_clamped_pad"]["area_um2"]
        + 1 * official_cells["sky130_ef_io__vdda_hvc_clamped_pad"]["area_um2"]
        + 9 * official_cells["sky130_ef_io__vssd_lvc_pad"]["area_um2"]
    ) / 1e6  # mm^2

    return {
        "custom": custom_cells,
        "official": official_cells,
        "padring_44_nonhs_area_mm2": {
            "custom_padring_5g_pdk": round(area_custom_44, 4),
            "official_sky130_ef_io": round(area_ef_44, 4),
            "area_saving_pct": round(100.0 * (1.0 - area_custom_44 / area_ef_44), 1),
        },
        "ring_depth_um": {
            "custom": 140.0,
            "official_gpiov2": 210.965,
            "official_analog_pwr": 200.0,
            "depth_reduction_pct": round(100.0 * (1.0 - 140.0 / 210.965), 1),
        },
    }


def run_ac_analog_benchmark(bench_dir: Path, fd_ng: Path, ef_ana_ng: Path) -> dict[str, Any]:
    print("=== [1/3] Benchmark AC: C_pad & 250 MHz / 2.5 GHz S11/S21 (Custom vs ef_io analog_esd vs gpiov2) ===", flush=True)
    deck = bench_dir / "bench_ac_tt.cir"
    deck.write_text(f"""* Head-to-Head AC Benchmark: C_pad, S11, S21 & -3dB BW (TT 1.80V 27C)
.lib "{PDK_LIB}" tt
.include "{CPEX_LIB}"
.include "{fd_ng}"
.include "{ef_ana_ng}"
.temp 27

Vvdd vdd 0 dc 1.8
Vvcm vcm 0 dc 0.9

* === C_pad Probes at Vdc = 0.9 V ===
* A. Custom serdes_5g_io_analog_pdk (Magic CPEX)
Vc_cust  nc_cust 0 dc 0.9 ac 1
Xac_cust nc_cust 0 nc_cust_o vdd serdes_5g_io_analog_pdk_cpex_std

* B. Official sky130_ef_io__analog_esd_pad (Magic Flat CPEX: 5xN + 5xP + 12 buses!)
Vc_ef  nc_ef 0 dc 0.9 ac 1
Xac_ef nc_ef_c 0 0 0 0 vdd vdd vdd 0 vdd vdd vdd 0 nc_ef 0 0 0 0 ef_analog_esd_cpex_std

* C. Official sky130_fd_io__top_gpiov2 (Analog/Hi-Z mode DM=000, OE_N=1, INP_DIS=1 -> PAD_A_ESD_0_H)
Vc_gp  nc_gp 0 dc 0.9 ac 1
Xac_gp am1 am2 0 0 0 0 0 0
+ vdd 0 0 vdd 0
+ vdd 0 0 in_c1 inh_c1 vdd vdd 0 nc_gp
+ pae0_c pae1_c pano_c 0 th1 tl1
+ vdd vdd vdd vdd vdd 0 0 0 0 vdd 0
+ sky130_fd_io__top_gpiov2

* === 50-Ohm Thevenin S11/S21 Transfer (V_src=2V AC, R_s=50 Ohm, Load=50 Ohm || 50 fF at core!) ===
* S11 = V(pin) - 1, S21 = V(core) (exact 50-Ohm 2-port S-parameters!)
* Branch 1: Custom serdes_5g_io_analog_pdk (Magic CPEX)
Vs1  s1 0 dc 0.9 ac 2
Rs1  s1 p1 50
Xd1  p1 0 c1 vdd serdes_5g_io_analog_pdk_cpex_std
Rl1  c1 vcm 50
Cl1  c1 0 50f

* Branch 2: Official sky130_ef_io__analog_esd_pad (Magic Flat CPEX)
Vs2  s2 0 dc 0.9 ac 2
Rs2  s2 p2 50
Xd2  c2 0 0 0 0 vdd vdd vdd 0 vdd vdd vdd 0 p2 0 0 0 0 ef_analog_esd_cpex_std
Rl2  c2 vcm 50
Cl2  c2 0 50f

* Branch 3: Official sky130_fd_io__top_gpiov2 (via PAD_A_ESD_0_H analog tap, 150 Ohm built-in ESD res)
Vs3  s3 0 dc 0.9 ac 2
Rs3  s3 p3 50
Xd3  am3 am4 0 0 0 0 0 0
+ vdd 0 0 vdd 0
+ vdd 0 0 in_c3 inh_c3 vdd vdd 0 p3
+ c3 pae1_3 pano_3 0 th3 tl3
+ vdd vdd vdd vdd vdd 0 0 0 0 vdd 0
+ sky130_fd_io__top_gpiov2
Rl3  c3 vcm 50
Cl3  c3 0 50f

* Also measure High-Z (50 Ohm src -> pad -> core -> 50 fF, no 50 Ohm shunt term) -3 dB BW for REFCLK!
Vs1h s1h 0 dc 0.9 ac 1
Rs1h s1h p1h 50
Xd1h p1h 0 c1h vdd serdes_5g_io_analog_pdk_cpex_std
Cl1h c1h 0 50f

Vs2h s2h 0 dc 0.9 ac 1
Rs2h s2h p2h 50
Xd2h c2h 0 0 0 0 vdd vdd vdd 0 vdd vdd vdd 0 p2h 0 0 0 0 ef_analog_esd_cpex_std
Cl2h c2h 0 50f

Vs3h s3h 0 dc 0.9 ac 1
Rs3h s3h p3h 50
Xd3h am5 am6 0 0 0 0 0 0
+ vdd 0 0 vdd 0
+ vdd 0 0 in_c5 inh_c5 vdd vdd 0 p3h
+ c3h pae1_5 pano_5 0 th5 tl5
+ vdd vdd vdd vdd vdd 0 0 0 0 vdd 0
+ sky130_fd_io__top_gpiov2
Cl3h c3h 0 50f

.option num_threads=1
.control
set noaskquit
set wr_singlescale
set wr_vecnames
ac dec 60 50Meg 15G
let w = 2 * pi * frequency
let c_cust_ff = real(-imag(i(Vc_cust)) / w * 1e15)
let c_ef_ff   = real(-imag(i(Vc_ef))   / w * 1e15)
let c_gp_ff   = real(-imag(i(Vc_gp))   / w * 1e15)
let s11_cust  = real(db(v(p1) - 1))
let s21_cust  = real(db(v(c1)))
let s11_ef    = real(db(v(p2) - 1))
let s21_ef    = real(db(v(c2)))
let s11_gp    = real(db(v(p3) - 1))
let s21_gp    = real(db(v(c3)))
let hz_cust   = real(db(v(c1h)))
let hz_ef     = real(db(v(c2h)))
let hz_gp     = real(db(v(c3h)))
wrdata {bench_dir}/bench_ac.dat c_cust_ff c_ef_ff c_gp_ff s11_cust s21_cust s11_ef s21_ef s11_gp s21_gp hz_cust hz_ef hz_gp
quit
.endc
.end
""")
    run_ng(deck, reuse_if_dat=bench_dir / "bench_ac.dat")
    arr = load_wrdata_single(bench_dir / "bench_ac.dat")
    f_ghz = arr[:, 0] / 1e9

    def bw_3db(y_db: np.ndarray) -> float:
        y0 = y_db[0]
        idx = np.where(y_db <= y0 - 3.0)[0]
        if not len(idx):
            return float(f_ghz[-1])
        i = idx[0]
        if i == 0:
            return float(f_ghz[0])
        frac = (y0 - 3.0 - y_db[i - 1]) / (y_db[i] - y_db[i - 1])
        return float(f_ghz[i - 1] + frac * (f_ghz[i] - f_ghz[i - 1]))

    def extract(col_c, col_s11, col_s21, col_hz):
        return {
            "C_pad_1GHz_fF": round(float(np.interp(1.0, f_ghz, arr[:, col_c])), 1),
            "C_pad_250MHz_fF": round(float(np.interp(0.25, f_ghz, arr[:, col_c])), 1),
            "S11_250MHz_dB": round(float(np.interp(0.25, f_ghz, arr[:, col_s11])), 2),
            "S11_2p5GHz_dB": round(float(np.interp(2.5, f_ghz, arr[:, col_s11])), 2),
            "S21_250MHz_dB": round(float(np.interp(0.25, f_ghz, arr[:, col_s21])), 3),
            "S21_2p5GHz_dB": round(float(np.interp(2.5, f_ghz, arr[:, col_s21])), 3),
            "BW_50ohm_GHz": round(bw_3db(arr[:, col_s21]), 3),
            "BW_highZ_REFCLK_GHz": round(bw_3db(arr[:, col_hz]), 3),
        }

    out = {
        "custom_analog_cpex": extract(1, 4, 5, 10),
        "official_ef_analog_esd_cpex": extract(2, 6, 7, 11),
        "official_fd_gpiov2_analog_tap": extract(3, 8, 9, 12),
        "curves": {
            "f_ghz": np.round(f_ghz, 4).tolist(),
            "s11_cust": np.round(arr[:, 4], 3).tolist(),
            "s21_cust": np.round(arr[:, 5], 3).tolist(),
            "s11_ef": np.round(arr[:, 6], 3).tolist(),
            "s21_ef": np.round(arr[:, 7], 3).tolist(),
            "s11_gp": np.round(arr[:, 8], 3).tolist(),
            "s21_gp": np.round(arr[:, 9], 3).tolist(),
            "hz_cust": np.round(arr[:, 10], 3).tolist(),
            "hz_ef": np.round(arr[:, 11], 3).tolist(),
            "hz_gp": np.round(arr[:, 12], 3).tolist(),
        },
    }
    print(f"  Custom analog CPEX : {out['custom_analog_cpex']}", flush=True)
    print(f"  Official ef analog : {out['official_ef_analog_esd_cpex']}", flush=True)
    print(f"  Official gpiov2    : {out['official_fd_gpiov2_analog_tap']}", flush=True)
    return out


def run_digital_and_leak_benchmark(bench_dir: Path, fd_ng: Path, ef_ana_ng: Path) -> dict[str, Any]:
    print("=== [2/3] Benchmark Digital 25 MHz (TT & SS) + DC Leakage (FF 1.95V / 3.63V 85C) ===", flush=True)
    dig_out: dict[str, Any] = {}
    wf_dig: dict[str, Any] = {}

    for corner, vdd, temp_c in (("tt", 1.80, 27), ("ss", 1.65, 85)):
        deck = bench_dir / f"bench_dig_{corner}.cir"
        deck.write_text(f"""* Head-to-Head Digital 25 MHz Benchmark ({corner} {vdd}V {temp_c}C)
.lib "{PDK_LIB}" {corner}
.include "{CPEX_LIB}"
.include "{fd_ng}"
.temp {temp_c}

Vvdd vdd 0 dc {vdd}

* --- Digital Output: 25 MHz driving 15 pF load ---
Vco cout 0 pulse(0 {vdd} 5n 0.2n 0.2n 19.8n 40n)
* Custom serdes_5g_io_dig_out_pdk (CPEX, oe=vdd)
Xco_c pout_c 0 cout vdd vdd serdes_5g_io_dig_out_pdk_cpex_std
Cp_c  pout_c 0 15p

* Official sky130_fd_io__top_gpiov2 (Strong CMOS push-pull: DM=110, OE_N=0, SLOW=0, ENABLE_H=1, HLD_H_N=1)
Xco_g am1 am2 0 0 0 vdd vdd 0
+ vdd 0 0 vdd 0
+ vdd 0 0 in_o inh_o 0 0 cout pout_g
+ p0o p1o pno 0 tho tlo
+ vdd vdd vdd vdd vdd 0 0 0 0 vdd 0
+ sky130_fd_io__top_gpiov2
Cp_g  pout_g 0 15p

* --- Digital Input: 25 MHz square wave -> 50 fF core load ---
Vpi pin_i 0 pulse(0 {vdd} 5n 1.0n 1.0n 19.0n 40n)
* Custom serdes_5g_io_dig_in_pdk (CPEX)
Xci_c pin_i 0 cin_c vdd serdes_5g_io_dig_in_pdk_cpex_std
Ci_c  cin_c 0 50f

* Official sky130_fd_io__top_gpiov2 (Digital Input Hi-Z: DM=001, OE_N=1, INP_DIS=0, IB_MODE_SEL=0, VTRIP_SEL=0)
Xci_g am3 am4 0 0 0 0 0 vdd
+ vdd 0 0 vdd 0
+ vdd 0 0 cin_g inh_g 0 vdd 0 pin_i
+ p0i p1i pni 0 thi tli
+ vdd vdd vdd vdd vdd 0 0 0 0 vdd 0
+ sky130_fd_io__top_gpiov2
Ci_g  cin_g 0 50f

.option num_threads=1
.control
set noaskquit
set wr_singlescale
set wr_vecnames
tran 0.05n 85n
meas tran c_out_tr trig v(pout_c) val={0.1*vdd:.3f} rise=2 targ v(pout_c) val={0.9*vdd:.3f} rise=2
meas tran c_out_tf trig v(pout_c) val={0.9*vdd:.3f} fall=2 targ v(pout_c) val={0.1*vdd:.3f} fall=2
meas tran g_out_tr trig v(pout_g) val={0.1*vdd:.3f} rise=2 targ v(pout_g) val={0.9*vdd:.3f} rise=2
meas tran g_out_tf trig v(pout_g) val={0.9*vdd:.3f} fall=2 targ v(pout_g) val={0.1*vdd:.3f} fall=2
meas tran c_in_tpd trig v(pin_i)  val={0.5*vdd:.3f} rise=2 targ v(cin_c)  val={0.5*vdd:.3f} rise=2
meas tran c_in_tr  trig v(cin_c)  val={0.1*vdd:.3f} rise=2 targ v(cin_c)  val={0.9*vdd:.3f} rise=2
meas tran g_in_tpd trig v(pin_i)  val={0.5*vdd:.3f} rise=2 targ v(cin_g)  val={0.5*vdd:.3f} rise=2
meas tran g_in_tr  trig v(cin_g)  val={0.1*vdd:.3f} rise=2 targ v(cin_g)  val={0.9*vdd:.3f} rise=2
echo "DIG_{corner}" $&c_out_tr $&c_out_tf $&g_out_tr $&g_out_tf $&c_in_tpd $&c_in_tr $&g_in_tpd $&g_in_tr
wrdata {bench_dir}/dig_{corner}.dat v(pout_c) v(pout_g) v(pin_i) v(cin_c) v(cin_g)
quit
.endc
.end
""")
        log = run_ng(deck, reuse_if_dat=bench_dir / f"dig_{corner}.dat")
        arr = load_wrdata_single(bench_dir / f"dig_{corner}.dat")
        t_ns_all = arr[:, 0] * 1e9

        def meas_edge(y: np.ndarray, v1: float, v2: float, rising: bool, t_min: float = 0.0) -> float | None:
            m_t = t_ns_all >= t_min
            ts, ys = t_ns_all[m_t], y[m_t]
            t1 = None
            for k in range(len(ys) - 1):
                if rising and t1 is None and ys[k] < v1 <= ys[k + 1]:
                    t1 = ts[k] + (v1 - ys[k]) / (ys[k + 1] - ys[k]) * (ts[k + 1] - ts[k])
                elif rising and t1 is not None and ys[k] < v2 <= ys[k + 1]:
                    t2 = ts[k] + (v2 - ys[k]) / (ys[k + 1] - ys[k]) * (ts[k + 1] - ts[k])
                    return round(float(t2 - t1), 3)
                elif (not rising) and t1 is None and ys[k] > v1 >= ys[k + 1]:
                    t1 = ts[k] + (v1 - ys[k]) / (ys[k + 1] - ys[k]) * (ts[k + 1] - ts[k])
                elif (not rising) and t1 is not None and ys[k] > v2 >= ys[k + 1]:
                    t2 = ts[k] + (v2 - ys[k]) / (ys[k + 1] - ys[k]) * (ts[k + 1] - ts[k])
                    return round(float(t2 - t1), 3)
            return None

        def grab_meas(key: str) -> float | None:
            mm = re.search(rf"^{key}\s*=\s*([-+eE0-9.]+)", log, re.M)
            return round(float(mm.group(1)) * 1e9, 3) if mm else None

        g_tf = grab_meas("g_out_tf")
        if g_tf is None:
            # Measure first clean falling edge (fall=1 around t=25..45 ns) if 2nd cycle clipped/slow!
            g_tf = meas_edge(arr[:, 2], 0.9 * vdd, 0.1 * vdd, rising=False, t_min=20.0)
        dig_out[corner] = {
            "custom_dig_out_15pF_tr_ns": grab_meas("c_out_tr"),
            "custom_dig_out_15pF_tf_ns": grab_meas("c_out_tf"),
            "official_gpiov2_15pF_tr_ns": grab_meas("g_out_tr"),
            "official_gpiov2_15pF_tf_ns": g_tf,
            "official_gpiov2_25MHz_fall2_failed": grab_meas("g_out_tf") is None,
            "official_gpiov2_swing_V": [round(float(np.min(arr[t_ns_all >= 20, 2])), 3), round(float(np.max(arr[t_ns_all >= 20, 2])), 3)],
            "custom_dig_in_tpd_ns": grab_meas("c_in_tpd"),
            "custom_dig_in_tr_ns": grab_meas("c_in_tr"),
            "official_gpiov2_in_tpd_ns": grab_meas("g_in_tpd"),
            "official_gpiov2_in_tr_ns": grab_meas("g_in_tr"),
        }
        st = max(1, len(arr) // 350)
        wf_dig[corner] = {
            "t_ns": np.round(arr[::st, 0] * 1e9, 3).tolist(),
            "pout_c": np.round(arr[::st, 1], 4).tolist(),
            "pout_g": np.round(arr[::st, 2], 4).tolist(),
            "pin_i": np.round(arr[::st, 3], 4).tolist(),
            "cin_c": np.round(arr[::st, 4], 4).tolist(),
            "cin_g": np.round(arr[::st, 5], 4).tolist(),
        }
        print(f"  Digital [{corner}]: {dig_out[corner]}", flush=True)

    # DC Leakage at FF 1.95 V 85 C (1.8 V cells) & FF 3.63 V 85 C (3.3 V HV clamps) + 10 us ramp comparison!
    d_lk = bench_dir / "bench_leak_ramp_ff85.cir"
    d_lk.write_text(f"""* Head-to-Head DC Leakage (FF 1.95V / 3.63V 85C) & 10 us Ramp Comparison
.lib "{PDK_LIB}" ff
.include "{CPEX_LIB}"
.include "{fd_ng}"
.include "{ef_ana_ng}"
.temp 85

Vvdd vdd 0 dc 1.95
Vv33 v33 0 dc 3.63

* 1. Custom dig_out Hi-Z leakage (pad=0 & pad=1.95V)
Vp_do0 pdo0 0 dc 0.0
Xdo0 pdo0 0 vdd 0 vdd serdes_5g_io_dig_out_pdk_cpex_std
Vp_do1 pdo1 0 dc 1.95
Xdo1 pdo1 0 0 0 vdd serdes_5g_io_dig_out_pdk_cpex_std

* 2. Official gpiov2 Hi-Z pad leakage (DM=001, OE_N=1, pad=0 & pad=1.95V) & total VDD leakage
Vp_gp0 pgp0 0 dc 0.0
Vdd_gp vdd_gp 0 dc 1.95
Xgp0 am1 am2 0 0 0 0 0 vdd_gp
+ vdd_gp 0 0 vdd_gp 0
+ vdd_gp 0 0 ing0 inhg0 0 vdd_gp 0 pgp0
+ p00 p10 pn0 0 th0 tl0
+ vdd_gp vdd_gp vdd_gp vdd_gp vdd_gp 0 0 0 0 vdd_gp 0
+ sky130_fd_io__top_gpiov2
Vp_gp1 pgp1 0 dc 1.95
Xgp1 am3 am4 0 0 0 0 0 vdd
+ vdd 0 0 vdd 0
+ vdd 0 0 ing1 inhg1 0 vdd 0 pgp1
+ p01 p11 pn1 0 th1 tl1
+ vdd vdd vdd vdd vdd 0 0 0 0 vdd 0
+ sky130_fd_io__top_gpiov2

* 3. Custom analog vs Official ef_io analog_esd_pad leakage (pad=0.9V)
Vp_ac pac 0 dc 0.9
Xac pac 0 pacc vdd serdes_5g_io_analog_pdk_cpex_std
Vp_ae pae 0 dc 0.9
Xae paec 0 0 0 0 vdd vdd vdd 0 vdd vdd vdd 0 pae 0 0 0 0 ef_analog_esd_cpex_std

* 4. 3.3 V HV Clamp DC leakage at FF 3.63 V 85 C: Custom pwr_hv33 (CPEX) vs Official top_hvclampv2
Vhv_c vhv_c 0 dc 3.63
Xhv_c vhv_c 0 serdes_5g_io_pwr_hv33_pdk_cpex_std
Vhv_o vhv_o 0 dc 3.63
Xhv_o vhv_o ogc_o 0 0 sky130_fd_io__top_hvclampv2

* 5. 10 us Power-up ramp (0 -> 3.63 V, FF 85 C): Custom pwr_hv33 vs Official top_hvclampv2
Vr_c vr_c 0 pwl(0 0 10u 3.63 15u 3.63)
Xrc  vr_c 0 serdes_5g_io_pwr_hv33_pdk_cpex_std
Vr_o vr_o 0 pwl(0 0 10u 3.63 15u 3.63)
Xro  vr_o ogc_r 0 0 sky130_fd_io__top_hvclampv2

.option num_threads=1
.control
set noaskquit
op
let lk_cust_digout_ua = max(abs(i(Vp_do0)), abs(i(Vp_do1))) * 1e6
let lk_off_gpiov2_pad_ua = max(abs(i(Vp_gp0)), abs(i(Vp_gp1))) * 1e6
let lk_off_gpiov2_vdd_ua = -i(Vdd_gp) * 1e6
let lk_cust_ana_ua    = abs(i(Vp_ac)) * 1e6
let lk_off_efana_ua   = abs(i(Vp_ae)) * 1e6
let lk_cust_hv33_ua   = -i(Vhv_c) * 1e6
let lk_off_hvclamp_ua = -i(Vhv_o) * 1e6
echo "LEAK_FF85" $&lk_cust_digout_ua $&lk_off_gpiov2_pad_ua $&lk_off_gpiov2_vdd_ua $&lk_cust_ana_ua $&lk_off_efana_ua $&lk_cust_hv33_ua $&lk_off_hvclamp_ua

tran 0.1u 15u
let r10_cust_max_ua = maximum(-i(Vr_c)) * 1e6
let r10_off_max_ua  = maximum(-i(Vr_o)) * 1e6
echo "RAMP10_FF85" $&r10_cust_max_ua $&r10_off_max_ua
quit
.endc
.end
""")
    log_lk = run_ng(d_lk)
    if "singular matrix" in log_lk.lower() or "stepping failed" in log_lk.lower():
        raise RuntimeError(f"Dirty .op convergence in {d_lk.name}!\n{log_lk[-1200:]}")
    m_lk = re.search(r"LEAK_FF85\s+" + r"\s+".join(["([-+eE0-9.]+)"] * 7), log_lk)
    m_r10 = re.search(r"RAMP10_FF85\s+([-+eE0-9.]+)\s+([-+eE0-9.]+)", log_lk)
    leak = {
        "custom_dig_out_hiz_pad_FF1p95_85C_uA": round(float(m_lk.group(1)), 5),
        "official_gpiov2_hiz_pad_FF1p95_85C_uA": round(float(m_lk.group(2)), 5),
        "official_gpiov2_total_vdd_FF1p95_85C_uA": round(float(m_lk.group(3)), 4),
        "custom_analog_pad_FF1p95_85C_uA": round(float(m_lk.group(4)), 6),
        "official_ef_analog_pad_FF1p95_85C_uA": round(float(m_lk.group(5)), 6),
        "custom_hv33_clamp_FF3p63_85C_uA": round(float(m_lk.group(6)), 5),
        "official_top_hvclampv2_FF3p63_85C_uA": round(float(m_lk.group(7)), 5),
        "ramp_10us_FF3p63_85C_custom_max_I_uA": round(float(m_r10.group(1)), 3),
        "ramp_10us_FF3p63_85C_official_hvclamp_max_I_uA": round(float(m_r10.group(2)), 3),
    }
    print(f"  Leakage & Ramp FF85: {leak}", flush=True)
    return {"digital_25MHz": dig_out, "leakage_and_ramp_ff85": leak, "waveforms": wf_dig}


def run_hbm_benchmark(bench_dir: Path, fd_ng: Path, ef_ana_ng: Path) -> dict[str, Any]:
    print("=== [3/3] Benchmark 2.0 kV JEDEC HBM Clamping (Custom CPEX vs Official top_hvclampv2 / ef_analog_esd) ===", flush=True)
    deck = bench_dir / "bench_hbm_2kv.cir"
    deck.write_text(f"""* Head-to-Head 2.0 kV JEDEC HBM Benchmark (TT 27C, I_pk ~ 1.33 A)
.lib "{PDK_LIB}" tt
.include "{DIODE_NO_RS_N}"
.include "{DIODE_NO_RS_P}"
.include "{HS_CLAMP_SP}"
.include "{PADRING_SP}"
.include "{CPEX_LIB}"
.include "{fd_ng}"
.include "{ef_ana_ng}"
.temp 27

* --- 1. 3.3 V HV Rail Clamp (+2.0 kV vin -> vss): Custom pwr_hv33 (CPEX) vs Official top_hvclampv2 ---
Xh1  v_c33 0 padring_hbm_2kv v_zap=2000
Xhv1 v_c33 0 serdes_5g_io_pwr_hv33_pdk_cpex_std
Cd1  v_c33 0 20p

Xh2  v_o33 0 padring_hbm_2kv v_zap=2000
Xhv2 v_o33 ogc_h2 0 0 sky130_fd_io__top_hvclampv2
Cd2  v_o33 0 20p

* --- 2. Analog Pin +2.0 kV HBM (hi_ron): Custom analog (CPEX) + 1.8V clamp vs Official ef_analog_esd (CPEX) + hvclampv2 ---
Xh3  p_ca 0 padring_hbm_2kv v_zap=2000
Xca  p_ca 0 c_ca v_ca serdes_5g_io_analog_pdk_cpex_hi
Xcl3 v_ca 0 serdes_5g_esd_clamp_1v8_pdk
Cd3  v_ca 0 20p

Xh4  p_oa 0 padring_hbm_2kv v_zap=2000
Xoa  c_oa 0 0 0 0 v_oa v_oa v_oa 0 v_oa v_oa v_oa 0 p_oa 0 0 0 0 ef_analog_esd_cpex_hi
Xcl4 v_oa ogc_h4 0 0 sky130_fd_io__top_hvclampv2
Cd4  v_oa 0 20p

* --- 3. Digital Input +2.0 kV HBM (hi_ron): Custom dig_in (CPEX) V_core_ox vs Official gpiov2 V_pad ---
Xh5  p_ci 0 padring_hbm_2kv v_zap=2000
Xci  p_ci 0 c_ci v_ci serdes_5g_io_dig_in_pdk_cpex_hi
Xcl5 v_ci 0 serdes_5g_esd_clamp_1v8_pdk
Cd5  v_ci 0 20p

Xh6  p_og 0 padring_hbm_2kv v_zap=2000
Xog  am1 am2 0 0 0 0 0 0
+ 0 0 0 0 0
+ 0 0 0 in6 inh6 0 0 0 p_og
+ p06 p16 pn6 0 th6 tl6
+ v_og v_og v_og v_og v_og 0 0 0 0 v_og 0
+ sky130_fd_io__top_gpiov2
Xcl6 v_og ogc_h6 0 0 sky130_fd_io__top_hvclampv2
Cd6  v_og 0 20p

.ic v(v_c33)=0 v(v_o33)=0 v(v_ca)=0 v(v_oa)=0 v(v_ci)=0 v(v_og)=0
.option num_threads=1 reltol=2e-3 abstol=1e-9 vntol=1e-4 method=gear
.control
set noaskquit
set wr_singlescale
set wr_vecnames
tran 0.25n 250n uic
wrdata {bench_dir}/bench_hbm.dat v(v_c33) v(v_o33) v(c_ca) v(c_oa) v(xci.a_2900_23400#) v(p_og) v(v_ca) v(v_oa)
quit
.endc
.end
""")
    run_ng(deck, reuse_if_dat=bench_dir / "bench_hbm.dat")
    arr = load_wrdata_single(bench_dir / "bench_hbm.dat")
    t_ns = arr[:, 0] * 1e9
    st = max(1, len(t_ns) // 250)
    res = {
        "hv33_clamp_pos2kV_peak_V": {
            "custom_pwr_hv33_cpex": round(float(np.max(arr[:, 1])), 3),
            "official_top_hvclampv2": round(float(np.max(arr[:, 2])), 3),
        },
        "analog_pin_pos2kV_hi_peak_V": {
            "custom_analog_plus_1v8clamp": round(float(np.max(arr[:, 3])), 3),
            "official_ef_analog_plus_hvclampv2": round(float(np.max(arr[:, 4])), 3),
        },
        "dig_in_pos2kV_hi_peak_V": {
            "custom_dig_in_V_core_ox": round(float(np.max(arr[:, 5])), 3),
            "official_gpiov2_V_pad": round(float(np.max(arr[:, 6])), 3),
        },
        "waveforms": {
            "t_ns": np.round(t_ns[::st], 2).tolist(),
            "v_c33": np.round(arr[::st, 1], 3).tolist(),
            "v_o33": np.round(arr[::st, 2], 3).tolist(),
            "c_ca": np.round(arr[::st, 3], 3).tolist(),
            "c_oa": np.round(arr[::st, 4], 3).tolist(),
            "ox_ci": np.round(arr[::st, 5], 3).tolist(),
            "p_og": np.round(arr[::st, 6], 3).tolist(),
        },
    }
    print(f"  HBM Benchmark: hv33={res['hv33_clamp_pos2kV_peak_V']} | analog={res['analog_pin_pos2kV_hi_peak_V']} | dig={res['dig_in_pos2kV_hi_peak_V']}", flush=True)
    return res


def plot_benchmark(phys: dict, ac: dict, dig: dict, hbm: dict, out_png: Path) -> None:
    fig, axes = plt.subplots(2, 3, figsize=(19.0, 10.8), facecolor="white")
    c_cust, c_off, c_gp = "#2563eb", "#dc2626", "#f59e0b"

    # (0,0) Physical Footprint & Architecture Comparison
    ax = axes[0, 0]
    cats = ["Cell Area\n(10³ µm²)", "Ring Depth\n(10² µm)", "44-Pad Area\n(0.1 mm²)", "Shared Hidden\nBuses (count)", "GPIO Magic\nDRC(full) (/50)"]
    v_c = [
        10.92,
        1.40,
        phys["padring_44_nonhs_area_mm2"]["custom_padring_5g_pdk"] * 10.0,
        0.0,
        0.0,
    ]
    v_o = [
        phys["official"]["sky130_ef_io__gpiov2_pad_wrapped"]["area_um2"] / 1e3,
        phys["official"]["sky130_ef_io__gpiov2_pad_wrapped"]["height_um"] / 1e2,
        phys["padring_44_nonhs_area_mm2"]["official_sky130_ef_io"] * 10.0,
        12.0,
        phys["official"]["sky130_ef_io__gpiov2_pad_wrapped"]["magic_drc_full"] / 50.0,
    ]
    x = np.arange(len(cats))
    b1 = ax.bar(x - 0.19, v_c, 0.36, color=c_cust, label="Custom padring_5g_pdk")
    b2 = ax.bar(x + 0.19, v_o, 0.36, color=c_off, alpha=0.85, label="Official sky130_ef_io")
    lbl_c = ["10.9k", "140µm", f"{phys['padring_44_nonhs_area_mm2']['custom_padring_5g_pdk']:.2f}mm²", "0", "0"]
    lbl_o = ["16.9k", "211µm", f"{phys['padring_44_nonhs_area_mm2']['official_sky130_ef_io']:.2f}mm²", "12!", "541!"]
    for rect, lb in zip(b1, lbl_c):
        ax.text(rect.get_x() + rect.get_width() / 2, rect.get_height() + 0.35, lb, ha="center", va="bottom", fontsize=7.6, fontweight="bold", color=c_cust)
    for rect, lb in zip(b2, lbl_o):
        ax.text(rect.get_x() + rect.get_width() / 2, rect.get_height() + 0.35, lb, ha="center", va="bottom", fontsize=7.6, fontweight="bold", color=c_off)
    ax.set_xticks(x); ax.set_xticklabels(cats, fontsize=8.0)
    ax.set_ylim(0, 20.0)
    ax.set_title("1. Physical Footprint, Bus Isolation & Magic DRC(full)", fontsize=10.5, fontweight="bold")
    ax.grid(True, axis="y", alpha=0.3); ax.legend(fontsize=8.0, loc="upper right")

    # (0,1) Analog / REFCLK 50-Ohm S21 & High-Z Bandwidth
    ax = axes[0, 1]
    cv = ac["curves"]
    ax.semilogx(cv["f_ghz"], cv["hz_cust"], color=c_cust, lw=2.2,
                label=f"Custom analog CPEX (C={ac['custom_analog_cpex']['C_pad_1GHz_fF']:.0f}fF, BW={ac['custom_analog_cpex']['BW_highZ_REFCLK_GHz']:.2f}GHz)")
    ax.semilogx(cv["f_ghz"], cv["hz_ef"], color=c_off, lw=2.0, ls="--",
                label=f"Official ef_analog_esd CPEX (C={ac['official_ef_analog_esd_cpex']['C_pad_1GHz_fF']:.0f}fF, BW={ac['official_ef_analog_esd_cpex']['BW_highZ_REFCLK_GHz']:.2f}GHz)")
    ax.semilogx(cv["f_ghz"], cv["hz_gp"], color=c_gp, lw=1.8, ls="-.",
                label=f"Official gpiov2 analog tap (C={ac['official_fd_gpiov2_analog_tap']['C_pad_1GHz_fF']:.0f}fF, BW={ac['official_fd_gpiov2_analog_tap']['BW_highZ_REFCLK_GHz']:.2f}GHz)")
    ax.axhline(-3.0, color="#111827", ls=":", lw=1.1)
    ax.axvline(0.25, color="#64748b", ls=":", lw=1.0, label="250 MHz REFCLK")
    ax.axvline(2.5, color="#0f766e", ls=":", lw=1.0, label="2.5 GHz Nyquist")
    ax.set_title("2. Analog / REFCLK Pad Bandwidth & Capacitance (TT)", fontsize=10.5, fontweight="bold")
    ax.set_xlabel("Frequency (GHz)"); ax.set_ylabel("|V(core)/V_src| (dB, 50Ω→50fF)")
    ax.set_xlim(0.05, 15.0); ax.set_ylim(-18, 1.0); ax.grid(True, which="both", alpha=0.3); ax.legend(fontsize=7.2, loc="lower left")

    # (0,2) 50-Ohm Input Return Loss (S11)
    ax = axes[0, 2]
    ax.semilogx(cv["f_ghz"], cv["s11_cust"], color=c_cust, lw=2.2,
                label=f"Custom analog CPEX (S11@2.5G={ac['custom_analog_cpex']['S11_2p5GHz_dB']:.1f}dB)")
    ax.semilogx(cv["f_ghz"], cv["s11_ef"], color=c_off, lw=2.0, ls="--",
                label=f"Official ef_analog_esd CPEX (S11@2.5G={ac['official_ef_analog_esd_cpex']['S11_2p5GHz_dB']:.1f}dB)")
    ax.semilogx(cv["f_ghz"], cv["s11_gp"], color=c_gp, lw=1.8, ls="-.",
                label=f"Official gpiov2 analog tap (S11@2.5G={ac['official_fd_gpiov2_analog_tap']['S11_2p5GHz_dB']:.1f}dB)")
    ax.axhline(-10.0, color="#111827", ls=":", lw=1.1, label="-10 dB Return Loss")
    ax.axvline(2.5, color="#0f766e", ls=":", lw=1.0)
    ax.set_title("3. 50-Ω Return Loss (S11): Custom vs Official sky130_ef_io", fontsize=10.5, fontweight="bold")
    ax.set_xlabel("Frequency (GHz)"); ax.set_ylabel("S11 (dB)")
    ax.set_xlim(0.05, 10.0); ax.set_ylim(-35, 0.5); ax.grid(True, which="both", alpha=0.3); ax.legend(fontsize=7.6, loc="lower left")

    # (1,0) Digital Output 25 MHz @ 15 pF (TT & SS)
    ax = axes[1, 0]
    wt, ws = dig["waveforms"]["tt"], dig["waveforms"]["ss"]
    dt, ds = dig["digital_25MHz"]["tt"], dig["digital_25MHz"]["ss"]
    ax.plot(wt["t_ns"], wt["pout_c"], color=c_cust, lw=2.1, label=f"Custom dig_out TT (tr={dt['custom_dig_out_15pF_tr_ns']:.2f}, tf={dt['custom_dig_out_15pF_tf_ns']:.2f}ns)")
    ax.plot(wt["t_ns"], wt["pout_g"], color=c_off, lw=1.9, ls="--", label=f"Official gpiov2 TT (tr={dt['official_gpiov2_15pF_tr_ns']:.2f}, tf={dt['official_gpiov2_15pF_tf_ns']:.2f}ns)")
    ax.plot(ws["t_ns"], ws["pout_c"], color="#0891b2", lw=1.7, ls="-.", label=f"Custom dig_out SS (tr={ds['custom_dig_out_15pF_tr_ns']:.2f}, tf={ds['custom_dig_out_15pF_tf_ns']:.2f}ns)")
    g_ss_tf_str = f"{ds['official_gpiov2_15pF_tf_ns']:.2f}ns" if ds["official_gpiov2_15pF_tf_ns"] is not None else "CLIPPED(>15ns)"
    ax.plot(ws["t_ns"], ws["pout_g"], color="#991b1b", lw=1.6, ls=":", label=f"Official gpiov2 SS (tr={ds['official_gpiov2_15pF_tr_ns']:.2f}, tf={g_ss_tf_str})")
    ax.set_title("4. Digital Output 25 MHz @ 15 pF (Spec < 6 ns)", fontsize=10.5, fontweight="bold")
    ax.set_xlabel("Time (ns)"); ax.set_ylabel("Pad Voltage (V)")
    ax.set_xlim(42, 82); ax.grid(True, alpha=0.35); ax.legend(fontsize=7.3, loc="lower right")

    # (1,1) Digital Input Delay & Edge Rate + Leakage Summary Bars
    ax = axes[1, 1]
    ax.plot(wt["t_ns"], wt["pin_i"], color="#94a3b8", lw=1.3, label="Pad input (tr=1ns)")
    ax.plot(wt["t_ns"], wt["cin_c"], color=c_cust, lw=2.1, label=f"Custom dig_in TT (tpd={dt['custom_dig_in_tpd_ns']:.2f}ns, tr={dt['custom_dig_in_tr_ns']*1e3:.0f}ps)")
    ax.plot(wt["t_ns"], wt["cin_g"], color=c_off, lw=1.9, ls="--", label=f"Official gpiov2 TT (tpd={dt['official_gpiov2_in_tpd_ns']:.2f}ns, tr={dt['official_gpiov2_in_tr_ns']*1e3:.0f}ps)")
    ax.plot(ws["t_ns"], ws["cin_c"], color="#0891b2", lw=1.6, ls="-.", label=f"Custom dig_in SS (tpd={ds['custom_dig_in_tpd_ns']:.2f}ns)")
    ax.plot(ws["t_ns"], ws["cin_g"], color="#991b1b", lw=1.5, ls=":", label=f"Official gpiov2 SS (tpd={ds['official_gpiov2_in_tpd_ns']:.2f}ns)")
    ax.set_title("5. Digital Input Propagation Delay @ 50 fF (TT & SS)", fontsize=10.5, fontweight="bold")
    ax.set_xlabel("Time (ns)"); ax.set_ylabel("Core Input Voltage (V)")
    ax.set_xlim(44, 52); ax.grid(True, alpha=0.35); ax.legend(fontsize=7.4, loc="lower right")

    # (1,2) 2.0 kV JEDEC HBM Clamping Comparison (3.3V HV + 1.8V Analog/Dig)
    ax = axes[1, 2]
    wh = hbm["waveforms"]
    ax.plot(wh["t_ns"], wh["v_c33"], color=c_cust, lw=2.2,
            label=f"Custom pwr_hv33 CPEX (pk={hbm['hv33_clamp_pos2kV_peak_V']['custom_pwr_hv33_cpex']:.2f}V)")
    ax.plot(wh["t_ns"], wh["v_o33"], color=c_off, lw=2.0, ls="--",
            label=f"Official top_hvclampv2 (pk={hbm['hv33_clamp_pos2kV_peak_V']['official_top_hvclampv2']:.2f}V)")
    ax.plot(wh["t_ns"], wh["ox_ci"], color="#0891b2", lw=1.9,
            label=f"Custom dig_in V_core_ox (pk={hbm['dig_in_pos2kV_hi_peak_V']['custom_dig_in_V_core_ox']:.2f}V)")
    ax.plot(wh["t_ns"], wh["c_oa"], color=c_gp, lw=1.7, ls="-.",
            label=f"Official ef_analog+hvclamp (pk={hbm['analog_pin_pos2kV_hi_peak_V']['official_ef_analog_plus_hvclampv2']:.2f}V)")
    ax.axhline(8.5, color="#7f1d1d", ls=":", lw=1.1, label="HV 5V Spec (8.5 V)")
    ax.axhline(6.0, color="#0f766e", ls=":", lw=1.1, label="1.8V Thin-Ox Spec (6.0 V)")
    ax.set_title("6. 2.0 kV JEDEC HBM Clamping: Custom vs Official PDK", fontsize=10.5, fontweight="bold")
    ax.set_xlabel("Time (ns)"); ax.set_ylabel("Peak Clamped Voltage (V)")
    ax.set_xlim(0, 220); ax.set_ylim(0, 10.5); ax.grid(True, alpha=0.35); ax.legend(fontsize=7.2, loc="upper right")

    lk = dig["leakage_and_ramp_ff85"]
    fig.suptitle(
        "Head-to-Head Benchmark: Custom SKY130A QFN-48 Padring (`padring_5g_pdk`) vs Official `sky130_ef_io` / `sky130_fd_io`\n"
        f"Area: −{phys['padring_44_nonhs_area_mm2']['area_saving_pct']:.1f}% | Depth: 140 vs 211 µm | Hidden Buses: 0 vs 12 | "
        f"FF85C HV33 Leak: {lk['custom_hv33_clamp_FF3p63_85C_uA']*1e3:.1f} nA vs {lk['official_top_hvclampv2_FF3p63_85C_uA']*1e3:.1f} nA | "
        f"FF85C DigOut Hi-Z: {lk['custom_dig_out_hiz_pad_FF1p95_85C_uA']*1e3:.1f} nA vs gpiov2 VDD {lk['official_gpiov2_total_vdd_FF1p95_85C_uA']:.2f} µA",
        fontsize=11.5, fontweight="bold", y=0.992,
    )
    fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.945])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=150, facecolor="white")
    plt.close(fig)
    print(f"  [PNG] wrote {out_png}", flush=True)


def main() -> None:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    PNG_DIR.mkdir(parents=True, exist_ok=True)

    fd_ng, ef_ana_ng = prepare_official_spice(BENCH_DIR)
    phys = gather_physical_metrics()
    ac = run_ac_analog_benchmark(BENCH_DIR, fd_ng, ef_ana_ng)
    dig = run_digital_and_leak_benchmark(BENCH_DIR, fd_ng, ef_ana_ng)
    hbm = run_hbm_benchmark(BENCH_DIR, fd_ng, ef_ana_ng)

    out_png = PNG_DIR / "padring_vs_sky130_ef_io_benchmark.png"
    plot_benchmark(phys, ac, dig, hbm, out_png)

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "chart_png": str(out_png.relative_to(REPO)),
        "physical": phys,
        "ac_analog_refclk": {k: v for k, v in ac.items() if k != "curves"},
        "digital_and_leakage": {k: v for k, v in dig.items() if k != "waveforms"},
        "hbm_2kv": {k: v for k, v in hbm.items() if k != "waveforms"},
    }
    out_json = BASE_DIR / "padring_vs_sky130_ef_io_benchmark.json"
    out_json.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Saved head-to-head benchmark -> {out_json}", flush=True)


if __name__ == "__main__":
    main()
