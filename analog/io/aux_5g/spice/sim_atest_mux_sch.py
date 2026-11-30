#!/usr/bin/env python3
"""Schematic 3-corner verification of atest_mux_5g_pdk (direct pass, Vctrl buffer, Cin, stability, leakage)."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from serdes_flow.layout.pdk import load_layout_tools, load_pdk_config

REPO = Path(__file__).resolve().parents[4]
NGSPICE = load_layout_tools().ngspice
PDK_LIB = load_pdk_config().model_library
DUT_SPICE = Path(__file__).resolve().parent / "atest_mux_5g_pdk.spice"
OUT_DIR = REPO / "results/analog/io/aux_5g_20261129/sch_atest"

CORNERS = [
    ("tt", "tt", 1.80, 27),
    ("ss", "ss", 1.65, -40),
    ("ff", "ff", 1.95, 85),
]

DIRECT_CH = [
    (1, "in_vbg",    1.20),
    (2, "in_vcm",    0.90),
    (3, "in_vddq",   1.80),  # capped at min(1.80, vdd) or exact 1.80? test both 1.80 (at TT/FF) and vdd at SS!
    (4, "in_vdrv",   1.00),
    (6, "in_vssk",   0.00),
    (7, "in_vnbias", 0.65),
]


def run_ng(deck: Path, timeout_s: int = 180) -> str:
    (deck.parent / ".spiceinit").write_text("set ngbehavior=hsa\nset num_threads=1\n")
    p = subprocess.run(
        [NGSPICE, "-b", str(deck)],
        cwd=deck.parent,
        env={**os.environ, "OMP_NUM_THREADS": "1"},
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    log = p.stdout + "\n" + p.stderr
    deck.with_suffix(".log").write_text(log)
    if p.returncode != 0 or "aborted" in log.lower():
        raise RuntimeError(f"ngspice failed on {deck.name}:\n{log[-1500:]}")
    return log


def sim_corner(args: tuple[str, str, float, int]) -> tuple[str, dict]:
    cname, lib_c, vdd, temp = args
    w = OUT_DIR / cname
    w.mkdir(parents=True, exist_ok=True)
    deck = w / f"tb_{cname}.cir"
    v_vddq = min(1.80, vdd)  # at SS 1.65V supply, internal vdd_q cannot exceed supply vdd=1.65V!

    # Merged single deck per corner using alter to test:
    # 1) Disabled (en=0): static Idd, aout leakage at V_aout = 0.0 V, 0.9 V, VDD!
    # 2) Code 0 (en=1, sel=000): static Idd, aout leakage
    # 3) All 6 direct pass channels (sel=1,2,3,4,6,7) into 10 MOhm scope load
    # 4) Channel 5 (in_vctrl): DC sweep 0.40..1.40 V (step 50 mV) measuring |V_err|, |I_in_vctrl|, I_dd!
    # 5) Channel 5 AC input capacitance C_in at Vctrl=0.9V (1 MHz) + AC step settling (stability check into 15 pF!)
    cir = f"""* Schematic verification of atest_mux_5g_pdk ({cname}: {lib_c}, {vdd}V, {temp}C)
.lib "{PDK_LIB}" {lib_c}
.include "{DUT_SPICE}"
.temp {temp}
.option reltol=1e-5 abstol=1e-13 vntol=1e-6

Vdd vdd 0 {vdd}
Vs0 sel0 0 0
Vs1 sel1 0 0
Vs2 sel2 0 0
Ven en   0 0

Vbg   in_vbg    0 1.20
Vcm   in_vcm    0 0.90
Vvddq in_vddq   0 {v_vddq}
Vdrv  in_vdrv   0 1.00
Vctrl in_vctrl  0 DC 0.90 AC 1
Vssk  in_vssk   0 0.00
Vnb   in_vnbias 0 0.65

Xdut sel0 sel1 sel2 en in_vbg in_vcm in_vddq in_vdrv in_vctrl in_vssk in_vnbias aout vdd 0 atest_mux_5g_pdk
Rscope aout 0 10Meg

* Separate leakage test instance (identical DUT, aout driven by Vprobe)
VddL vddL 0 {vdd}
Vprobe aoutL 0 0.90
XdutL sel0 sel1 sel2 en in_vbg in_vcm in_vddq in_vdrv in_vctrl in_vssk in_vnbias aoutL vddL 0 atest_mux_5g_pdk

* Separate stability / transient step test instance (Ch5 ON, 15 pF scope probe || 10 MOhm)
VddT vddT 0 {vdd}
VctrlT in_vctrlT 0 PULSE(0.45 1.35 1u 50n 50n 5u 12u)
VenT enT 0 {vdd}
Vs0T s0T 0 {vdd}
Vs1T s1T 0 0
Vs2T s2T 0 {vdd}
XdutT s0T s1T s2T enT in_vbg in_vcm in_vddq in_vdrv in_vctrlT in_vssk in_vnbias aoutT vddT 0 atest_mux_5g_pdk
RscopeT aoutT 0 10Meg
CprobeT aoutT 0 15p

.control
set filetype=ascii
set wr_vecnames
set wr_singlescale

* --- 1) Disabled (en=0) leakage & static current ---
alter Ven dc = 0
alter Vs0 dc = 0
alter Vs1 dc = 0
alter Vs2 dc = 0
alter Vprobe dc = 0.0
op
let idd_dis_na = -i(Vdd) * 1e9
let ileak_0_na = abs(i(Vprobe)) * 1e9
echo "DIS_0 idd_na=$&idd_dis_na leak0_na=$&ileak_0_na"
alter Vprobe dc = 0.9
op
let ileak_mid_na = abs(i(Vprobe)) * 1e9
echo "DIS_MID leakmid_na=$&ileak_mid_na"
alter Vprobe dc = {vdd}
op
let ileak_vdd_na = abs(i(Vprobe)) * 1e9
echo "DIS_VDD leakvdd_na=$&ileak_vdd_na"

* --- 2) Code 0 (en=1, sel=000) ---
alter Ven dc = {vdd}
alter Vs0 dc = 0
alter Vs1 dc = 0
alter Vs2 dc = 0
alter Vprobe dc = 0.9
op
let idd_c0_na = -i(Vdd) * 1e9
let ileak_c0_na = abs(i(Vprobe)) * 1e9
echo "CODE0_CHECK idd_na=$&idd_c0_na leak_na=$&ileak_c0_na"

* --- 3) Direct pass channels (1, 2, 3, 4, 6, 7) ---
* Ch1: 001 (in_vbg = 1.20)
alter Vs0 dc = {vdd}
alter Vs1 dc = 0
alter Vs2 dc = 0
op
let v1 = v(aout)
let e1_mv = (v1 - 1.20) * 1e3
let i1_ua = -i(Vdd) * 1e6
echo "CH1 vout=$&v1 err_mv=$&e1_mv idd_ua=$&i1_ua"

* Ch2: 010 (in_vcm = 0.90)
alter Vs0 dc = 0
alter Vs1 dc = {vdd}
alter Vs2 dc = 0
op
let v2 = v(aout)
let e2_mv = (v2 - 0.90) * 1e3
echo "CH2 vout=$&v2 err_mv=$&e2_mv"

* Ch3: 011 (in_vddq = {v_vddq})
alter Vs0 dc = {vdd}
alter Vs1 dc = {vdd}
alter Vs2 dc = 0
op
let v3 = v(aout)
let e3_mv = (v3 - {v_vddq}) * 1e3
echo "CH3 vout=$&v3 err_mv=$&e3_mv"

* Ch4: 100 (in_vdrv = 1.00)
alter Vs0 dc = 0
alter Vs1 dc = 0
alter Vs2 dc = {vdd}
op
let v4 = v(aout)
let e4_mv = (v4 - 1.00) * 1e3
echo "CH4 vout=$&v4 err_mv=$&e4_mv"

* Ch6: 110 (in_vssk = 0.00)
alter Vs0 dc = 0
alter Vs1 dc = {vdd}
alter Vs2 dc = {vdd}
op
let v6 = v(aout)
let e6_mv = (v6 - 0.00) * 1e3
echo "CH6 vout=$&v6 err_mv=$&e6_mv"

* Ch7: 111 (in_vnbias = 0.65)
alter Vs0 dc = {vdd}
alter Vs1 dc = {vdd}
alter Vs2 dc = {vdd}
op
let v7 = v(aout)
let e7_mv = (v7 - 0.65) * 1e3
echo "CH7 vout=$&v7 err_mv=$&e7_mv"

* --- 4) Channel 5 (101: in_vctrl buffered tap) DC sweep 0.30..1.50 V ---
alter Vs0 dc = {vdd}
alter Vs1 dc = 0
alter Vs2 dc = {vdd}
dc Vctrl 0.30 1.50 0.025
wrdata vctrl_dc.txt v(aout) v(in_vctrl) i(Vctrl) i(Vdd)

* --- 5) Channel 5 AC input capacitance at Vctrl = 0.90 V (Ch5 ON and Ch5 OFF!) ---
alter Vctrl dc = 0.90
ac dec 20 100k 100Meg
wrdata cin_on.txt imag(-i(Vctrl)) real(-i(Vctrl)) mag(v(aout))

alter Ven dc = 0
ac dec 20 100k 100Meg
wrdata cin_off.txt imag(-i(Vctrl))

* --- 6) Transient large-step stability test into 15 pF scope probe ---
tran 20n 10u 0 20n
wrdata step_15p.txt v(in_vctrlT) v(aoutT)
quit
.endc
.end
"""
    deck.write_text(cir)
    log = run_ng(deck)

    def read_wr(p: Path) -> np.ndarray:
        rows = []
        for ln in p.read_text().splitlines()[1:]:
            toks = ln.strip().split()
            if toks:
                rows.append([float(x) for x in toks])
        return np.asarray(rows, dtype=float)

    m_d0 = re.search(r"DIS_0 idd_na=(\S+) leak0_na=(\S+)", log)
    m_dm = re.search(r"DIS_MID leakmid_na=(\S+)", log)
    m_dv = re.search(r"DIS_VDD leakvdd_na=(\S+)", log)
    m_c0 = re.search(r"CODE0_CHECK idd_na=(\S+) leak_na=(\S+)", log)

    direct = {}
    for ch, nm, vin in [(1, "in_vbg", 1.20), (2, "in_vcm", 0.90), (3, "in_vddq", v_vddq),
                        (4, "in_vdrv", 1.00), (6, "in_vssk", 0.00), (7, "in_vnbias", 0.65)]:
        m = re.search(rf"CH{ch} vout=(\S+) err_mv=(\S+)", log)
        direct[nm] = {"vin_v": vin, "vout_v": round(float(m.group(1)), 5), "err_mv": round(float(m.group(2)), 3)}

    dc = read_wr(w / "vctrl_dc.txt")
    vin_arr = dc[:, 0]
    vout_arr = dc[:, 1]
    iin_arr = np.abs(dc[:, 3])
    idd_arr = -dc[:, 4] * 1e6  # uA
    m40_140 = (vin_arr >= 0.399) & (vin_arr <= 1.401)
    err_mv_arr = (vout_arr - vin_arr) * 1e3
    max_err_04_14 = float(np.max(np.abs(err_mv_arr[m40_140])))
    max_iin_na = float(np.max(iin_arr[m40_140]) * 1e9)
    idd_ch5_ua = float(np.mean(idd_arr[m40_140]))

    # AC Cin at 1 MHz
    ac_on = read_wr(w / "cin_on.txt")
    ac_off = read_wr(w / "cin_off.txt")
    i1m = int(np.argmin(np.abs(ac_on[:, 0] - 1e6)))
    f1m = ac_on[i1m, 0]
    cin_on_ff = float(ac_on[i1m, 1] / (2.0 * math.pi * f1m) * 1e15)
    cin_off_ff = float(ac_off[i1m, 1] / (2.0 * math.pi * f1m) * 1e15)
    # 3dB bandwidth of buffer
    mag_buf = ac_on[:, 3]
    idx_3db = np.where(mag_buf < 0.707 * mag_buf[0])[0]
    bw_mhz = float(ac_on[idx_3db[0], 0] / 1e6) if len(idx_3db) else float(ac_on[-1, 0] / 1e6)

    # Step response overshoot check (15 pF probe)
    st = read_wr(w / "step_15p.txt")
    ts, v_out_st = st[:, 0], st[:, 2]
    m_hi = (ts > 1.0e-6) & (ts < 5.5e-6)
    m_lo = (ts > 6.1e-6) & (ts < 9.8e-6)
    ov_hi_mv = float((np.max(v_out_st[m_hi]) - 1.35) * 1e3)
    und_lo_mv = float((0.45 - np.min(v_out_st[m_lo])) * 1e3)

    res = {
        "vdd": vdd,
        "temp": temp,
        "dis_idd_na": round(float(m_d0.group(1)), 2),
        "dis_max_leak_na": round(max(float(m_d0.group(2)), float(m_dm.group(1)), float(m_dv.group(1))), 3),
        "code0_idd_na": round(float(m_c0.group(1)), 2),
        "code0_leak_na": round(float(m_c0.group(2)), 3),
        "direct_max_err_mv": round(max(abs(d["err_mv"]) for d in direct.values()), 3),
        "direct_channels": direct,
        "vctrl_max_err_0p4_1p4_mv": round(max_err_04_14, 3),
        "vctrl_err_at_0p4_mv": round(float(err_mv_arr[np.argmin(np.abs(vin_arr - 0.40))]), 3),
        "vctrl_err_at_0p9_mv": round(float(err_mv_arr[np.argmin(np.abs(vin_arr - 0.90))]), 3),
        "vctrl_err_at_1p4_mv": round(float(err_mv_arr[np.argmin(np.abs(vin_arr - 1.40))]), 3),
        "vctrl_max_idc_na": round(max_iin_na, 5),
        "vctrl_cin_on_ff": round(cin_on_ff, 2),
        "vctrl_cin_off_ff": round(cin_off_ff, 2),
        "vctrl_idd_ua": round(idd_ch5_ua, 1),
        "vctrl_bw_mhz": round(bw_mhz, 2),
        "step_15p_overshoot_mv": round(ov_hi_mv, 2),
        "step_15p_undershoot_mv": round(und_lo_mv, 2),
    }
    return cname, res


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    out = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        for cname, res in ex.map(sim_corner, CORNERS):
            out[cname] = res
            print(
                f"[{cname:2s}] dis_Idd={res['dis_idd_na']:.1f}nA dis_leak={res['dis_max_leak_na']:.3f}nA | "
                f"direct_max_err={res['direct_max_err_mv']:.3f}mV | "
                f"vctrl(0.4..1.4) max_err={res['vctrl_max_err_0p4_1p4_mv']:.3f}mV "
                f"(0.4/0.9/1.4={res['vctrl_err_at_0p4_mv']}/{res['vctrl_err_at_0p9_mv']}/{res['vctrl_err_at_1p4_mv']}mV) | "
                f"Cin(on/off)={res['vctrl_cin_on_ff']}/{res['vctrl_cin_off_ff']}fF | "
                f"Idc={res['vctrl_max_idc_na']:.5f}nA | Idd_ch5={res['vctrl_idd_ua']}uA | "
                f"ov/und(15pF)={res['step_15p_overshoot_mv']}/{res['step_15p_undershoot_mv']}mV",
                flush=True,
            )
    (OUT_DIR / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
    print(f"Done in {time.time() - t0:.1f}s -> {OUT_DIR / 'summary.json'}")


if __name__ == "__main__":
    main()
