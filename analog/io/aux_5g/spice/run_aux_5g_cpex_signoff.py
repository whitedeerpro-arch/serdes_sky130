#!/usr/bin/env python3
"""Multi-corner Real Magic CPEX Signoff Suite for `refclk_rx_250m_pdk` & `atest_mux_5g_pdk`.

Runs ngspice (`load_layout_tools().ngspice`) with `num_threads=1` (`OMP_NUM_THREADS=1`) and
AT MOST 2 concurrent processes directly on the signed-off Magic CPEX netlists:
  `analog/io/aux_5g/layout/variants/aux_5g_pdk/{refclk_rx_250m_pdk,atest_mux_5g_pdk}_pex.spice`

Produces:
  - `results/analog/io/aux_5g_20261129/cpex_signoff/cpex_results.json`
  - `results/analog/io/aux_5g_20261129/aux_5g_signoff_summary.json`
  - `results/analog/io/aux_5g_20261129/refclk_rx_250m_cpex_verify.png`
  - `results/analog/io/aux_5g_20261129/atest_mux_5g_cpex_verify.png`
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import numpy as np

from serdes_flow.layout.pdk import load_layout_tools, load_pdk_config

REPO = Path(__file__).resolve().parents[4]
NGSPICE = load_layout_tools().ngspice
PDK_LIB = str(load_pdk_config().model_library)
VARIANT_DIR = REPO / "analog/io/aux_5g/layout/variants/aux_5g_pdk"
OUT_DIR = REPO / "results/analog/io/aux_5g_20261129"
CPEX_DIR = OUT_DIR / "cpex_signoff"

REFCLK_CORNERS = [
    ("TT_1p80V_27C",  "tt", 1.80,  27.0),
    ("SS_1p65V_m40C", "ss", 1.65, -40.0),
    ("FF_1p95V_85C",  "ff", 1.95,  85.0),
    ("SF_1p65V_m40C", "sf", 1.65, -40.0),
    ("FS_1p95V_85C",  "fs", 1.95,  85.0),
]

ATEST_CORNERS = [
    ("TT_1p80V_27C",  "tt", 1.80,  27.0),
    ("SS_1p65V_m40C", "ss", 1.65, -40.0),
    ("FF_1p95V_85C",  "ff", 1.95,  85.0),
]


def run_ngspice(cir_path: Path, timeout_s: int = 240) -> str:
    sp_init = cir_path.parent / ".spiceinit"
    if sp_init.exists():
        sp_init.unlink()
    env = dict(os.environ)
    env["OMP_NUM_THREADS"] = "1"
    cmd = [NGSPICE, "-b", str(cir_path)]
    proc = subprocess.run(cmd, cwd=cir_path.parent, env=env, capture_output=True, text=True, timeout=timeout_s)
    log = proc.stdout + "\n" + proc.stderr
    (cir_path.with_suffix(".log")).write_text(log)
    if proc.returncode != 0:
        raise RuntimeError(f"ngspice failed ({proc.returncode}) on {cir_path}:\n{log[-1200:]}")
    return log


def parse_kv_lines(log: str, prefix: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for ln in log.splitlines():
        if ln.startswith(prefix):
            for tok in ln[len(prefix):].split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    try:
                        out[k] = float(v)
                    except ValueError:
                        pass
    return out


# =============================================================================
# 1. Macro 1: refclk_rx_250m_pdk Single-DUT Real Magic CPEX 5-Corner Bench
# =============================================================================
def _find_refclk_inv1_node(pex_path: Path) -> str:
    """Find the extracted internal `v_inv1` node (connected to the 4.5x4.5 um MIM cap)."""
    for ln in pex_path.read_text().splitlines():
        if "cap_mim_m3_1" in ln and "w=4.5" in ln:
            toks = ln.split()
            return toks[1] if toks[1] != "vss" else toks[2]
    raise RuntimeError(f"Could not find v_inv1 MIM cap node in {pex_path}")


def sim_refclk_corner(tag: str, lib: str, vdd: float, temp: float, pex_path: Path) -> dict[str, Any]:
    w = CPEX_DIR / "refclk" / tag
    w.mkdir(parents=True, exist_ok=True)
    vcm = 0.5 * vdd
    vp300 = 0.150
    vp800 = 0.400
    v_inv1_node = _find_refclk_inv1_node(pex_path)

    cir = w / f"tb_{tag}.cir"
    wav300 = w / "wav300.txt"
    wav800 = w / "wav800.txt"

    extra_tt = ""
    if tag.startswith("TT"):
        extra_tt = f"""
* TT extra checks: Vcm = 0.6 V, Vcm = 1.2 V (300 mVppd), and Single-Ended (600 mVpp on ref_p, ref_n=Vcm)
alter @vvcm[dc] = 0.60
alter @vin_diff[sin] = [ 0 {vp300} 250e6 0 0 0 ]
tran 15p 20n 0 15p
wrdata {w / 'wav_cm06.txt'} v(out)

alter @vvcm[dc] = 1.20
tran 15p 20n 0 15p
wrdata {w / 'wav_cm12.txt'} v(out)

* Single-ended ref_p (600 mVpp sine around Vcm=0.9V), ref_n biased at Vcm
alter @vvcm[dc] = {vcm}
alter rsw_p = 1e12
alter rsw_n = 1e12
alter rse_p = 1e-3
alter rse_n = 1e-3
tran 15p 20n 0 15p
wrdata {w / 'wav_se.txt'} v(out)
"""

    deck = f"""* Single-DUT Real Magic CPEX Signoff for refclk_rx_250m_pdk ({tag})
.option num_threads=1 temp={temp} reltol=1e-3 abstol=1e-12 vntol=1e-6 method=gear
.lib "{PDK_LIB}" {lib}
.include "{pex_path}"

Vdd  vdd     0 dc {vdd}
Vvcm vcm_src 0 dc {vcm}

* Linear VCVS balanced differential excitation (propagates AC & .noise cleanly!)
Vin_diff sn_in 0 dc 0 ac 1 sin(0 {vp300} 250e6 0 0 0)
Ep_drv rp_drv vcm_src sn_in 0  0.5
En_drv rn_drv vcm_src sn_in 0 -0.5

* Single-ended excitation for TT SE check
Vse_p rp_se 0 sin({vcm} 0.300 250e6 0 0 0)
Vse_n rn_se 0 dc {vcm}

* Noiseless ideal switches
Rsw_p rp_drv rp 1e12 noisy=0
Rsw_n rn_drv rn 1e12 noisy=0
Rse_p rp_se  rp 1e12 noisy=0
Rse_n rn_se  rn 1e12 noisy=0

* Differential DC probe for 100 Ohm input termination measurement
Vprobe rp_prb rn 0.010
Rdp    rp     rp_prb 1e12 noisy=0

Xdut rp rn out vdd 0 refclk_rx_250m_pdk
Cload out 0 150f

.control
set num_threads=1
set filetype=ascii
set wr_singlescale

* 1) Open-circuit autonomous self-bias DC op
op
let vcm_p = v(rp)
let vcm_n = v(rn)
let idd_dc = -i(vdd)
echo "DC_SELF vcm_p=$&vcm_p vcm_n=$&vcm_n idd_dc=$&idd_dc"

* 2) Differential input termination resistance (10 mV across rp-rn around self-bias)
alter rdp = 1e-3
op
let rdiff = 0.010 / abs(i(vprobe))
echo "DC_RDIFF rdiff=$&rdiff"

* 3) Balanced AC & Noise (100 kHz .. 20 GHz) at v_inv1 (post-filter comparator stage, auto-centered by Xrfb!)
alter rdp = 1e12
alter rsw_p = 1e-3
alter rsw_n = 1e-3

ac dec 30 1e6 5e9
wrdata {w / 'ac_inv1.txt'} mag(v(xdut.{v_inv1_node})) mag(v(out))

noise v(xdut.{v_inv1_node}) vin_diff dec 30 1e5 20e9
let vn_out_rms = onoise_total
let vn_in_rms  = inoise_total
echo "NOISE_INV1 vn_out_rms=$&vn_out_rms vn_in_rms=$&vn_in_rms"

* 4) Transient 300 mVppd 250 MHz diff sine (20 ns = 5 UIs, measure UI 2..5)
tran 15p 20n 0 15p
wrdata {wav300} v(rp) v(rn) v(out) i(vdd)

* 5) Transient 800 mVppd 250 MHz diff sine (20 ns = 5 UIs)
alter @vin_diff[sin] = [ 0 {vp800} 250e6 0 0 0 ]
tran 15p 20n 0 15p
wrdata {wav800} v(rp) v(rn) v(out) i(vdd)
{extra_tt}
quit
.endc
.end
"""
    cir.write_text(deck)
    t0 = time.time()
    log = run_ngspice(cir, timeout_s=240)
    elapsed = round(time.time() - t0, 1)

    dc_s = parse_kv_lines(log, "DC_SELF ")
    dc_r = parse_kv_lines(log, "DC_RDIFF ")
    ns_m = parse_kv_lines(log, "NOISE_INV1 ")

    ac_arr = np.loadtxt(w / "ac_inv1.txt")
    f_ac, av_inv1_arr, av_out_arr = ac_arr[:, 0], ac_arr[:, 1], ac_arr[:, 2]
    idx_250m = int(np.argmin(np.abs(f_ac - 250e6)))
    av_inv1_dc = float(av_inv1_arr[0])
    av_inv1_250m = float(av_inv1_arr[idx_250m])
    av_out_250m = float(av_out_arr[idx_250m])

    def analyze_wave(path: Path, has_idd: bool = True) -> dict[str, Any]:
        arr = np.loadtxt(path)
        t = arr[:, 0]
        if has_idd:
            vo, ivdd = arr[:, 3], -arr[:, 4]
        else:
            vo, ivdd = arr[:, 1], None
        # Steady-state window 8 ns .. 20 ns (3 full 4 ns UIs)
        mask = t >= 8e-9
        tm, vm = t[mask], vo[mask]
        v_min, v_max = float(np.min(vm)), float(np.max(vm))
        v10, v50, v90 = 0.1 * vdd, 0.5 * vdd, 0.9 * vdd

        def crossings(y_arr: np.ndarray, thr: float, rising: bool) -> list[float]:
            pts = []
            for i in range(len(y_arr) - 1):
                y0, y1 = y_arr[i], y_arr[i + 1]
                if rising and y0 < thr <= y1 and y1 > y0:
                    pts.append(float(tm[i] + (thr - y0) / (y1 - y0) * (tm[i + 1] - tm[i])))
                elif (not rising) and y0 > thr >= y1 and y0 > y1:
                    pts.append(float(tm[i] + (thr - y0) / (y1 - y0) * (tm[i + 1] - tm[i])))
            return pts

        r50 = crossings(vm, v50, True)
        f50 = crossings(vm, v50, False)
        r10 = crossings(vm, v10, True)
        r90 = crossings(vm, v90, True)
        f90 = crossings(vm, v90, False)
        f10 = crossings(vm, v10, False)

        duties, periods = [], []
        for k in range(len(r50) - 1):
            t_r0, t_r1 = r50[k], r50[k + 1]
            fb = [tf for tf in f50 if t_r0 < tf < t_r1]
            if fb:
                periods.append(t_r1 - t_r0)
                duties.append(100.0 * (fb[0] - t_r0) / (t_r1 - t_r0))

        trs = [min(c) for t10 in r10 if (c := [t90 - t10 for t90 in r90 if 0 < t90 - t10 < 1.5e-9])]
        tfs = [min(c) for t90 in f90 if (c := [t10 - t90 for t10 in f10 if 0 < t10 - t90 < 1.5e-9])]
        idd_avg_ma = float(np.mean(ivdd[mask]) * 1e3) if ivdd is not None else None
        return {
            "v_min_mV": round(v_min * 1e3, 3),
            "v_max_mV": round(v_max * 1e3, 3),
            "vdd_minus_vmax_mV": round((vdd - v_max) * 1e3, 3),
            "duty_pct": round(float(np.mean(duties)), 3) if duties else None,
            "period_ns": round(float(np.mean(periods)) * 1e9, 5) if periods else None,
            "tr_ps": round(float(np.mean(trs)) * 1e12, 2) if trs else None,
            "tf_ps": round(float(np.mean(tfs)) * 1e12, 2) if tfs else None,
            "idd_avg_mA": round(idd_avg_ma, 4) if idd_avg_ma is not None else None,
        }

    m300 = analyze_wave(wav300, True)
    m800 = analyze_wave(wav800, True)

    vn_out = ns_m.get("vn_out_rms", float("nan"))
    # Exact 250 MHz input-referred RMS voltage noise (onoise_rms / |Av_inv1(250 MHz)|):
    vn_in_250m = vn_out / max(av_inv1_250m, 1e-6)
    sr_in_300 = math.pi * 250e6 * 0.300
    sr_in_800 = math.pi * 250e6 * 0.800
    jit300_fs = round(vn_in_250m / sr_in_300 * 1e15, 2)
    jit800_fs = round(vn_in_250m / sr_in_800 * 1e15, 2)
    m300["jitter_rms_fs"] = jit300_fs
    m800["jitter_rms_fs"] = jit800_fs

    extras: dict[str, Any] = {}
    if tag.startswith("TT"):
        for nm, fn in (("vcm_0p6V", "wav_cm06.txt"), ("vcm_1p2V", "wav_cm12.txt"), ("single_ended_600mVpp", "wav_se.txt")):
            p = w / fn
            if p.exists():
                extras[nm] = analyze_wave(p, False)

    def check_case(m: dict[str, Any]) -> bool:
        return (
            m["v_min_mV"] < 50.0
            and m["vdd_minus_vmax_mV"] < 50.0
            and m["duty_pct"] is not None and 45.0 <= m["duty_pct"] <= 55.0
            and m["tr_ps"] is not None and m["tr_ps"] < 150.0
            and m["tf_ps"] is not None and m["tf_ps"] < 150.0
            and m["idd_avg_mA"] is not None and m["idd_avg_mA"] < 2.0
            and m["jitter_rms_fs"] < 250.0
        )

    passed = check_case(m300) and check_case(m800)
    print(
        f"[refclk CPEX {tag:14}] pass={passed} ({elapsed}s) | Rdiff={dc_r.get('rdiff',0):.1f}Ohm "
        f"Vcm={dc_s.get('vcm_p',0):.3f}V | Av250M={av_inv1_250m:.1f} vn_in={vn_in_250m*1e6:.1f}uV | "
        f"300mV: duty={m300['duty_pct']}% tr/tf={m300['tr_ps']}/{m300['tf_ps']}ps Idd={m300['idd_avg_mA']}mA jit={jit300_fs}fs | "
        f"800mV: duty={m800['duty_pct']}% tr/tf={m800['tr_ps']}/{m800['tf_ps']}ps Idd={m800['idd_avg_mA']}mA jit={jit800_fs}fs",
        flush=True,
    )
    return {
        "corner": tag, "lib": lib, "vdd_V": vdd, "temp_C": temp, "elapsed_s": elapsed,
        "passed": passed,
        "vcm_self_p_V": round(dc_s.get("vcm_p", 0.0), 4),
        "vcm_self_n_V": round(dc_s.get("vcm_n", 0.0), 4),
        "rdiff_in_Ohm": round(dc_r.get("rdiff", 0.0), 2),
        "idd_dc_mA": round(dc_s.get("idd_dc", 0.0) * 1e3, 4),
        "av_inv1_dc": round(av_inv1_dc, 2),
        "av_inv1_250m": round(av_inv1_250m, 2),
        "av_out_250m": round(av_out_250m, 2),
        "vn_in_rms_uV": round(vn_in_250m * 1e6, 2),
        "vn_out_rms_mV": round(vn_out * 1e3, 3),
        "swing_300mVppd": m300,
        "swing_800mVppd": m800,
        "extras": extras,
        "wav300": str(wav300),
        "wav800": str(wav800),
    }


# =============================================================================
# 2. Macro 2: atest_mux_5g_pdk Single-DUT Real Magic CPEX 3-Corner Bench
# =============================================================================
def sim_atest_corner(tag: str, lib: str, vdd: float, temp: float, pex_path: Path) -> dict[str, Any]:
    w = CPEX_DIR / "atest" / tag
    w.mkdir(parents=True, exist_ok=True)
    cir = w / f"tb_{tag}.cir"
    vctrl_sweep_file = w / "vctrl_dc.txt"
    step_wav_file = w / "vctrl_step.txt"

    v_vddq = min(1.80, vdd)
    direct_stim = [
        ("in_vbg",    1, 1.20,   1, 0, 0),
        ("in_vcm",    2, 0.90,   0, 1, 0),
        ("in_vddq",   3, v_vddq, 1, 1, 0),
        ("in_vdrv",   4, 1.00,   0, 0, 1),
        ("in_vssk",   6, 0.00,   0, 1, 1),
        ("in_vnbias", 7, 0.65,   1, 1, 1),
    ]

    direct_cmds = []
    for nm, ch_id, vin, s0, s1, s2 in direct_stim:
        direct_cmds.append(f"""
alter @ven[dc] = {vdd}
alter @vs0[dc] = {s0 * vdd}
alter @vs1[dc] = {s1 * vdd}
alter @vs2[dc] = {s2 * vdd}
op
let va = v(aout)
let verr_mV = (v(aout) - {vin}) * 1e3
let idd_uA = -i(vdd_m) * 1e6
echo "DIRECT_CH ch={ch_id} name={nm} vin={vin} va=$&va verr_mV=$&verr_mV idd_uA=$&idd_uA"
""")

    deck = f"""* Single-DUT Real Magic CPEX Signoff for atest_mux_5g_pdk ({tag})
.option num_threads=1 temp={temp} reltol=1e-3 abstol=1e-13 vntol=1e-6 method=gear
.lib "{PDK_LIB}" {lib}
.include "{pex_path}"

Vdd_m vdd 0 dc {vdd}
Ven   en   0 dc 0
Vs0   sel0 0 dc 0
Vs1   sel1 0 dc 0
Vs2   sel2 0 dc 0

V_vbg    in_vbg    0 dc 1.20
V_vcm    in_vcm    0 dc 0.90
V_vddq   in_vddq   0 dc {v_vddq}
V_vdrv   in_vdrv   0 dc 1.00
V_vctrl  in_vctrl  0 dc 0.90 ac 1 pulse(0.50 1.30 2u 100n 100n 8u 20u)
V_vssk   in_vssk   0 dc 0.00
V_vnbias in_vnbias 0 dc 0.65

Xdut sel0 sel1 sel2 en in_vbg in_vcm in_vddq in_vdrv in_vctrl in_vssk in_vnbias aout vdd 0 atest_mux_5g_pdk

* Switchable output termination: either 10 MOhm scope load OR direct leakage voltage probe
Rscope aout 0 10Meg
Cscope aout 0 15p
Va_prb aout_p 0 dc 0
Rprb   aout   aout_p 1e12

.control
set num_threads=1
set filetype=ascii
set wr_singlescale

* 1) Disabled (en=0) static Idd, Cin_off, and aout leakage at Va = 0, VDD/2, VDD
op
let dis_idd_nA = -i(vdd_m) * 1e9
echo "DIS_IDD dis_idd_nA=$&dis_idd_nA"

ac lin 3 1e6 1e6
let cin_off_fF = abs(imag(-i(v_vctrl)[0])) / (2 * 3.141592653589793 * 1e6) * 1e15
echo "CIN_OFF cin_off_fF=$&cin_off_fF"

alter rscope = 1e15
alter rprb   = 1e-3
alter @va_prb[dc] = 0
op
let leak_0_nA = abs(i(va_prb)) * 1e9
echo "DIS_0 leak_0_nA=$&leak_0_nA"

alter @va_prb[dc] = {0.5 * vdd}
op
let leak_mid_nA = abs(i(va_prb)) * 1e9
echo "DIS_MID leak_mid_nA=$&leak_mid_nA"

alter @va_prb[dc] = {vdd}
op
let leak_vdd_nA = abs(i(va_prb)) * 1e9
echo "DIS_VDD leak_vdd_nA=$&leak_vdd_nA"

* Restore 10 MOhm scope load
alter rprb   = 1e12
alter rscope = 10Meg

* Also verify en=1, sel=000 strictly OFF (Hi-Z, < 1 uA)
alter @ven[dc] = {vdd}
alter @vs0[dc] = 0
alter @vs1[dc] = 0
alter @vs2[dc] = 0
op
let sel000_idd_nA = -i(vdd_m) * 1e9
echo "SEL000 sel000_idd_nA=$&sel000_idd_nA"

* 2) All 6 Direct Guarded Pass Channels (Ch 1, 2, 3, 4, 6, 7) into 10 MOhm scope load
{''.join(direct_cmds)}

* 3) Channel 5 (in_vctrl = 101): DC sweep 0.40 V .. 1.40 V (50 mV steps), Idc, Idd_on, AC Cin_on, and 15 pF step!
alter @ven[dc] = {vdd}
alter @vs0[dc] = {vdd}
alter @vs1[dc] = 0
alter @vs2[dc] = {vdd}
alter @v_vctrl[dc] = 0.90
op
let ch5_idd_uA = -i(vdd_m) * 1e6
echo "CH5_OP ch5_idd_uA=$&ch5_idd_uA"

ac lin 3 1e6 1e6
let cin_on_fF = abs(imag(-i(v_vctrl)[0])) / (2 * 3.141592653589793 * 1e6) * 1e15
echo "CIN_ON cin_on_fF=$&cin_on_fF"

dc v_vctrl 0.40 1.40 0.05
wrdata {vctrl_sweep_file} v(in_vctrl) v(aout) i(v_vctrl)

* 4) 0.5V -> 1.3V step response driving 15 pF || 10 MOhm scope probe (fast 12 us tran!)
tran 100n 12u 0 100n
wrdata {step_wav_file} v(in_vctrl) v(aout)

quit
.endc
.end
"""
    cir.write_text(deck)
    t0 = time.time()
    log = run_ngspice(cir, timeout_s=240)
    elapsed = round(time.time() - t0, 1)

    di = parse_kv_lines(log, "DIS_IDD ")
    d0 = parse_kv_lines(log, "DIS_0 ")
    dm = parse_kv_lines(log, "DIS_MID ")
    dv = parse_kv_lines(log, "DIS_VDD ")
    coff = parse_kv_lines(log, "CIN_OFF ")
    con = parse_kv_lines(log, "CIN_ON ")
    s000 = parse_kv_lines(log, "SEL000 ")
    ch5op = parse_kv_lines(log, "CH5_OP ")

    direct_res: dict[str, dict[str, float]] = {}
    for ln in log.splitlines():
        if ln.startswith("DIRECT_CH "):
            kv = {}
            for tok in ln[len("DIRECT_CH "):].split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    kv[k] = v
            direct_res[kv["name"]] = {
                "ch": int(float(kv["ch"])),
                "vin_V": float(kv["vin"]),
                "vaout_V": round(float(kv["va"]), 6),
                "verr_mV": round(float(kv["verr_mV"]), 4),
                "idd_uA": round(float(kv["idd_uA"]), 4),
            }

    arr = np.loadtxt(vctrl_sweep_file)
    vin_v, va_v, iin_a = arr[:, 1], arr[:, 2], arr[:, 3]
    verr_mv = (va_v - vin_v) * 1e3
    max_vctrl_err_mv = float(np.max(np.abs(verr_mv)))
    max_idc_na = float(np.max(np.abs(iin_a)) * 1e9)

    st = np.loadtxt(step_wav_file)
    ts, v_out_s = st[:, 0], st[:, 2]
    m_hi = ts >= 2e-6
    v_peak = float(np.max(v_out_s[m_hi]))
    v_fin = float(v_out_s[-1])
    overshoot_pct = max(0.0, 100.0 * (v_peak - 1.30) / 0.80)

    max_direct_err_mv = max(abs(v["verr_mV"]) for v in direct_res.values())
    max_leak_na = max(d0["leak_0_nA"], dm["leak_mid_nA"], dv["leak_vdd_nA"])
    dis_idd_na = di["dis_idd_nA"]
    sel000_idd_na = s000["sel000_idd_nA"]
    cin_on = con["cin_on_fF"]
    cin_off = coff["cin_off_fF"]

    passed = (
        max_direct_err_mv < 2.0
        and max_vctrl_err_mv < 5.0
        and max_idc_na < 5.0
        and cin_on < 25.0
        and cin_off < 25.0
        and dis_idd_na < 1000.0
        and sel000_idd_na < 1000.0
        and max_leak_na < 20.0
    )
    print(
        f"[atest  CPEX {tag:14}] pass={passed} ({elapsed}s) | "
        f"dis_Idd={dis_idd_na:.2f}nA sel000={sel000_idd_na:.2f}nA max_leak={max_leak_na:.3f}nA | "
        f"direct_max_err={max_direct_err_mv:.3f}mV | "
        f"vctrl_max_err={max_vctrl_err_mv:.3f}mV Idc={max_idc_na:.5f}nA Cin={cin_on:.2f}/{cin_off:.2f}fF "
        f"Ch5_Idd={ch5op['ch5_idd_uA']:.1f}uA step_OS={overshoot_pct:.2f}%",
        flush=True,
    )
    return {
        "corner": tag, "lib": lib, "vdd_V": vdd, "temp_C": temp, "elapsed_s": elapsed,
        "passed": passed,
        "dis_idd_nA": round(dis_idd_na, 3),
        "sel000_idd_nA": round(sel000_idd_na, 3),
        "leak_aout_0V_nA": round(d0["leak_0_nA"], 4),
        "leak_aout_mid_nA": round(dm["leak_mid_nA"], 4),
        "leak_aout_vdd_nA": round(dv["leak_vdd_nA"], 4),
        "max_leak_aout_nA": round(max_leak_na, 4),
        "direct_channels": direct_res,
        "direct_max_err_mV": round(max_direct_err_mv, 4),
        "vctrl_max_err_mV": round(max_vctrl_err_mv, 4),
        "vctrl_max_idc_nA": round(max_idc_na, 6),
        "vctrl_cin_on_fF": round(cin_on, 2),
        "vctrl_cin_off_fF": round(cin_off, 2),
        "ch5_active_idd_uA": round(ch5op["ch5_idd_uA"], 2),
        "vctrl_15pF_step_overshoot_pct": round(overshoot_pct, 2),
        "vctrl_15pF_step_final_V": round(v_fin, 5),
        "vctrl_dc_file": str(vctrl_sweep_file),
        "vctrl_step_file": str(step_wav_file),
    }


# =============================================================================
# 3. Clean Publication-Grade Verification Plots
# =============================================================================
def generate_plots(refclk_res: list[dict[str, Any]], atest_res: list[dict[str, Any]]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # --- Plot 1: refclk_rx_250m_pdk 5-Corner CPEX Verification ---
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 8.6), dpi=160)
    fig.patch.set_facecolor("white")
    colors = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e"]

    ax = axes[0, 0]
    for c_idx, r in enumerate(refclk_res):
        arr = np.loadtxt(r["wav300"])
        m = (arr[:, 0] >= 8e-9) & (arr[:, 0] <= 16e-9)
        ax.plot((arr[m, 0] - 8e-9) * 1e9, arr[m, 3], lw=1.6, color=colors[c_idx], label=r["corner"])
    ax.set_title("300 mVppd 250 MHz Sine -> CPEX Output (150 fF Load)", fontsize=11, fontweight="bold")
    ax.set_xlabel("Time (ns)")
    ax.set_ylabel("V(ref_clk_out) [V]")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8.5, loc="upper right", framealpha=0.9)

    ax = axes[0, 1]
    for c_idx, r in enumerate(refclk_res):
        arr = np.loadtxt(r["wav800"])
        m = (arr[:, 0] >= 8e-9) & (arr[:, 0] <= 16e-9)
        ax.plot((arr[m, 0] - 8e-9) * 1e9, arr[m, 3], lw=1.6, color=colors[c_idx], label=r["corner"])
    ax.set_title("800 mVppd 250 MHz Sine -> CPEX Output (150 fF Load)", fontsize=11, fontweight="bold")
    ax.set_xlabel("Time (ns)")
    ax.set_ylabel("V(ref_clk_out) [V]")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8.5, loc="upper right", framealpha=0.9)

    ax = axes[1, 0]
    labels = [r["corner"].replace("_", "\n") for r in refclk_res]
    x = np.arange(len(labels))
    w = 0.28
    tr300 = [r["swing_300mVppd"]["tr_ps"] for r in refclk_res]
    tf300 = [r["swing_300mVppd"]["tf_ps"] for r in refclk_res]
    duty300 = [r["swing_300mVppd"]["duty_pct"] for r in refclk_res]
    ax.bar(x - w / 2, tr300, width=w, color="#1f77b4", label="t_r (300 mVppd)")
    ax.bar(x + w / 2, tf300, width=w, color="#ff7f0e", label="t_f (300 mVppd)")
    ax.axhline(150.0, color="crimson", ls="--", lw=1.3, label="Spec < 150 ps")
    ax.set_xticks(x); ax.set_xticklabels(labels, fontsize=8.5)
    ax.set_ylabel("Transition Time (ps)")
    ax.set_ylim(0, 175)
    ax.set_title("5-Corner Edge Rates (10%-90%, 150 fF Load)", fontsize=11, fontweight="bold")
    ax.grid(True, axis="y", alpha=0.3)
    for xi, d in zip(x, duty300):
        ax.text(xi, max(tr300[xi], tf300[xi]) + 5, f"D={d:.1f}%", ha="center", fontsize=8, color="#222")
    ax.legend(fontsize=8.5, loc="upper left")

    ax = axes[1, 1]
    j300 = [r["swing_300mVppd"]["jitter_rms_fs"] for r in refclk_res]
    j800 = [r["swing_800mVppd"]["jitter_rms_fs"] for r in refclk_res]
    idds = [r["swing_300mVppd"]["idd_avg_mA"] for r in refclk_res]
    ax.bar(x - w / 2, j300, width=w, color="#2ca02c", label="Jitter @ 300 mVppd (fs)")
    ax.bar(x + w / 2, j800, width=w, color="#17becf", label="Jitter @ 800 mVppd (fs)")
    ax.axhline(250.0, color="crimson", ls="--", lw=1.3, label="Spec < 250 fs RMS")
    ax.set_xticks(x); ax.set_xticklabels(labels, fontsize=8.5)
    ax.set_ylabel("Input-Referred RMS Jitter (fs)")
    ax.set_ylim(0, 330)
    ax.set_title("5-Corner Thermal Clock Jitter & Supply Current (CPEX)", fontsize=11, fontweight="bold")
    ax.grid(True, axis="y", alpha=0.3)
    for xi, (jv, im) in enumerate(zip(j300, idds)):
        ax.text(xi - w / 2, jv + 5, f"{jv:.0f}fs", ha="center", fontsize=8, fontweight="bold")
        ax.text(xi + w / 2, j800[xi] + 5, f"{im:.2f}mA", ha="center", fontsize=7.5, color="#444")
    ax.legend(fontsize=8.2, loc="upper center", ncol=2, framealpha=0.92)

    fig.suptitle("refclk_rx_250m_pdk — Real Magic CPEX 5-Corner Signoff (66 x 49 um, DRC=0, LVS=MATCH, M5=0%)",
                 fontsize=12.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(OUT_DIR / "refclk_rx_250m_cpex_verify.png", dpi=160)
    plt.close(fig)

    # --- Plot 2: atest_mux_5g_pdk 3-Corner CPEX Verification ---
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 8.6), dpi=160)
    fig.patch.set_facecolor("white")
    c_cols = ["#1f77b4", "#d62728", "#2ca02c"]

    ax = axes[0, 0]
    chs = ["in_vbg", "in_vcm", "in_vddq", "in_vdrv", "in_vssk", "in_vnbias"]
    x = np.arange(len(chs))
    w = 0.25
    for idx, r in enumerate(atest_res):
        errs = [abs(r["direct_channels"][ch]["verr_mV"]) for ch in chs]
        ax.bar(x + (idx - 1) * w, errs, width=w, color=c_cols[idx], label=r["corner"])
    ax.axhline(2.0, color="crimson", ls="--", lw=1.3, label="Spec < 2.0 mV")
    ax.set_xticks(x); ax.set_xticklabels(chs, fontsize=8.5)
    ax.set_ylabel("|V(aout) - V_in| (mV)")
    ax.set_ylim(0, 2.4)
    ax.set_title("6 Direct Guarded Pass Channels (10 MOhm Load, CPEX)", fontsize=11, fontweight="bold")
    ax.grid(True, axis="y", alpha=0.3)
    ax.legend(fontsize=8.5, loc="upper right")

    ax = axes[0, 1]
    for idx, r in enumerate(atest_res):
        arr = np.loadtxt(r["vctrl_dc_file"])
        ax.plot(arr[:, 1], (arr[:, 2] - arr[:, 1]) * 1e3, lw=1.8, marker="o", ms=3.5,
                color=c_cols[idx], label=f"{r['corner']} (max {r['vctrl_max_err_mV']:.2f} mV)")
    ax.axhline(5.0, color="crimson", ls="--", lw=1.2, label="Spec +/-5.0 mV")
    ax.axhline(-5.0, color="crimson", ls="--", lw=1.2)
    ax.axhline(0.0, color="#555", lw=0.7)
    ax.set_xlabel("V(in_vctrl) [V]")
    ax.set_ylabel("Tracking Error V(aout) - V(in_vctrl) [mV]")
    ax.set_ylim(-6.0, 6.0)
    ax.set_title("Ch5 High-Z Unity-Gain Vctrl Buffer DC Accuracy (0.4..1.4 V)", fontsize=11, fontweight="bold")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8.5, loc="lower right")

    ax = axes[1, 0]
    for idx, r in enumerate(atest_res):
        st = np.loadtxt(r["vctrl_step_file"])
        ax.plot(st[:, 0] * 1e6, st[:, 2], lw=1.7, color=c_cols[idx],
                label=f"{r['corner']} (OS={r['vctrl_15pF_step_overshoot_pct']:.1f}%)")
    st0 = np.loadtxt(atest_res[0]["vctrl_step_file"])
    ax.plot(st0[:, 0] * 1e6, st0[:, 1], "k--", lw=1.1, alpha=0.75, label="in_vctrl step (0.5 -> 1.3 V)")
    ax.set_xlabel("Time (us)")
    ax.set_ylabel("Voltage (V)")
    ax.set_title("Ch5 Step Response Driving 15 pF || 10 MOhm Scope Probe", fontsize=11, fontweight="bold")
    ax.grid(True, alpha=0.3)
    ax.legend(fontsize=8.5, loc="center", framealpha=0.92)

    ax = axes[1, 1]
    lbls = [r["corner"].replace("_", "\n") for r in atest_res]
    x3 = np.arange(len(lbls))
    leaks = [r["max_leak_aout_nA"] for r in atest_res]
    cins = [r["vctrl_cin_on_fF"] for r in atest_res]
    ax2 = ax.twinx()
    ax.bar(x3 - 0.16, leaks, width=0.30, color="#d62728", alpha=0.85, label="Disabled aout Leak (nA, <20)")
    ax2.bar(x3 + 0.16, cins, width=0.30, color="#1f77b4", alpha=0.85, label="Vctrl C_in (fF, <25)")
    ax.axhline(20.0, color="#d62728", ls="--", lw=1.1)
    ax2.axhline(25.0, color="#1f77b4", ls=":", lw=1.1)
    ax.set_xticks(x3); ax.set_xticklabels(lbls, fontsize=9)
    ax.set_ylabel("Max Disabled aout Leakage (nA)", color="#d62728")
    ax2.set_ylabel("Vctrl Input Capacitance (fF)", color="#1f77b4")
    ax.set_ylim(0, 24); ax2.set_ylim(0, 30)
    for xi, (lk, ci, dis_i) in enumerate(zip(leaks, cins, [r["dis_idd_nA"] for r in atest_res])):
        ax.text(xi - 0.16, lk + 0.6, f"{lk:.2f}nA", ha="center", fontsize=8, color="#a00")
        ax2.text(xi + 0.16, ci + 0.8, f"{ci:.1f}fF", ha="center", fontsize=8, color="#048")
        ax.text(xi, 21.5, f"Off Idd={dis_i:.1f}nA", ha="center", fontsize=8, color="#333")
    ax.set_title("Disabled Leakage (<20 nA), Off Idd (<1 uA), & Vctrl C_in (<25 fF)", fontsize=10.5, fontweight="bold")
    ax.grid(True, axis="y", alpha=0.25)

    fig.suptitle("atest_mux_5g_pdk — Real Magic CPEX 3-Corner Signoff (78 x 51.6 um, DRC=0, LVS=MATCH, M5=0%)",
                 fontsize=12.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(OUT_DIR / "atest_mux_5g_cpex_verify.png", dpi=160)
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", choices=("all", "refclk", "atest"), default="all")
    args = ap.parse_args()

    CPEX_DIR.mkdir(parents=True, exist_ok=True)
    ref_pex = VARIANT_DIR / "refclk_rx_250m_pdk_pex.spice"
    ate_pex = VARIANT_DIR / "atest_mux_5g_pdk_pex.spice"
    assert ref_pex.exists() and ate_pex.exists(), "Build & install PDK layouts first!"

    refclk_results: list[dict[str, Any]] = []
    atest_results: list[dict[str, Any]] = []

    if args.only in ("all", "refclk"):
        print("=== Running refclk_rx_250m_pdk 5-Corner Real Magic CPEX (max 2 concurrent) ===", flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = {
                pool.submit(sim_refclk_corner, tag, lib, vdd, temp, ref_pex): idx
                for idx, (tag, lib, vdd, temp) in enumerate(REFCLK_CORNERS)
            }
            ordered = [None] * len(REFCLK_CORNERS)
            for f in as_completed(futs):
                ordered[futs[f]] = f.result()
            refclk_results = [x for x in ordered if x is not None]

    if args.only in ("all", "atest"):
        print("=== Running atest_mux_5g_pdk 3-Corner Real Magic CPEX (max 2 concurrent) ===", flush=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = {
                pool.submit(sim_atest_corner, tag, lib, vdd, temp, ate_pex): idx
                for idx, (tag, lib, vdd, temp) in enumerate(ATEST_CORNERS)
            }
            ordered = [None] * len(ATEST_CORNERS)
            for f in as_completed(futs):
                ordered[futs[f]] = f.result()
            atest_results = [x for x in ordered if x is not None]

    cpex_json = CPEX_DIR / "cpex_results.json"
    prev = json.loads(cpex_json.read_text()) if cpex_json.exists() else {}
    if not refclk_results and "refclk_rx_250m_pdk" in prev:
        refclk_results = prev["refclk_rx_250m_pdk"]
    if not atest_results and "atest_mux_5g_pdk" in prev:
        atest_results = prev["atest_mux_5g_pdk"]

    out_obj = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "refclk_rx_250m_pdk": refclk_results,
        "atest_mux_5g_pdk": atest_results,
        "refclk_all_passed": all(r["passed"] for r in refclk_results) if refclk_results else False,
        "atest_all_passed": all(r["passed"] for r in atest_results) if atest_results else False,
    }
    cpex_json.write_text(json.dumps(out_obj, indent=2) + "\n")

    if refclk_results and atest_results:
        generate_plots(refclk_results, atest_results)
        layout_sum = json.loads((VARIANT_DIR / "summary.json").read_text())
        combined = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "all_signoff_passed": (
                out_obj["refclk_all_passed"]
                and out_obj["atest_all_passed"]
                and all(m["all_gates_passed"] for m in layout_sum["macros"].values())
            ),
            "physical_signoff": layout_sum["macros"],
            "cpex_signoff": {
                "refclk_rx_250m_pdk": {
                    "all_passed": out_obj["refclk_all_passed"],
                    "corners": refclk_results,
                },
                "atest_mux_5g_pdk": {
                    "all_passed": out_obj["atest_all_passed"],
                    "corners": atest_results,
                },
            },
            "artifacts": {
                "variant_dir": str(VARIANT_DIR),
                "refclk_layout_png": str(VARIANT_DIR / "refclk_rx_250m_pdk.png"),
                "atest_layout_png": str(VARIANT_DIR / "atest_mux_5g_pdk.png"),
                "refclk_verify_png": str(OUT_DIR / "refclk_rx_250m_cpex_verify.png"),
                "atest_verify_png": str(OUT_DIR / "atest_mux_5g_cpex_verify.png"),
            },
        }
        (OUT_DIR / "aux_5g_signoff_summary.json").write_text(json.dumps(combined, indent=2) + "\n")
        print(f"Wrote consolidated summary -> {OUT_DIR / 'aux_5g_signoff_summary.json'}", flush=True)

    ok = out_obj["refclk_all_passed"] and out_obj["atest_all_passed"]
    print(f"FINAL CPEX SIGNOFF: refclk={out_obj['refclk_all_passed']}, atest={out_obj['atest_all_passed']}", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
