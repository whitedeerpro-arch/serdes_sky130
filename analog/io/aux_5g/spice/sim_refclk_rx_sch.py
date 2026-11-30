#!/usr/bin/env python3
"""Schematic 5-corner transient + AC noise/jitter + Vcm sweep for refclk_rx_250m_pdk."""
from __future__ import annotations

import json
import math
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from serdes_flow.layout.pdk import load_layout_tools, load_pdk_config

REPO = Path(__file__).resolve().parents[4]
NGSPICE = load_layout_tools().ngspice
PDK_LIB = load_pdk_config().model_library
DUT_SPICE = Path(__file__).resolve().parent / "refclk_rx_250m_pdk.spice"
OUT_DIR = REPO / "results/analog/io/aux_5g_20261129/sch_refclk"

CORNERS = [
    ("tt", "tt", 1.80, 27),
    ("ss", "ss", 1.65, -40),
    ("ff", "ff", 1.95, 85),
    ("sf", "sf", 1.65, -40),
    ("fs", "fs", 1.95, 85),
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


def load_tbl(path: Path) -> np.ndarray:
    rows = []
    for ln in path.read_text().splitlines():
        s = ln.strip()
        if s:
            rows.append([float(x) for x in s.split()])
    return np.asarray(rows, dtype=float)


def measure_clk(t: np.ndarray, v: np.ndarray, vdd: float, t_start: float = 12e-9) -> dict:
    m = t >= t_start
    tm, vm = t[m], v[m]
    v_min, v_max = float(vm.min()), float(vm.max())
    vmid = 0.5 * vdd
    v10, v90 = 0.1 * vdd, 0.9 * vdd

    rises, falls, trs, tfs = [], [], [], []
    for i in range(len(tm) - 1):
        v0, v1 = vm[i], vm[i + 1]
        t0, t1 = tm[i], tm[i + 1]
        if v0 < vmid <= v1:
            rises.append(t0 + (vmid - v0) / (v1 - v0) * (t1 - t0))
        elif v0 > vmid >= v1:
            falls.append(t0 + (vmid - v0) / (v1 - v0) * (t1 - t0))

    # Measure rise (10->90) and fall (90->10) times
    def cross_times(level: float, rising: bool) -> list[float]:
        out = []
        for i in range(len(tm) - 1):
            v0, v1 = vm[i], vm[i + 1]
            if rising and v0 < level <= v1:
                out.append(tm[i] + (level - v0) / (v1 - v0) * (tm[i + 1] - tm[i]))
            elif (not rising) and v0 > level >= v1:
                out.append(tm[i] + (level - v0) / (v1 - v0) * (tm[i + 1] - tm[i]))
        return out

    r10, r90 = cross_times(v10, True), cross_times(v90, True)
    f90, f10 = cross_times(v90, False), cross_times(v10, False)
    for ta in r10:
        cands = [tb for tb in r90 if 0 < tb - ta < 1e-9]
        if cands:
            trs.append((cands[0] - ta) * 1e12)
    for ta in f90:
        cands = [tb for tb in f10 if 0 < tb - ta < 1e-9]
        if cands:
            tfs.append((cands[0] - ta) * 1e12)

    duties = []
    for i in range(len(rises) - 1):
        t_r0, t_r1 = rises[i], rises[i + 1]
        f_mid = [tf for tf in falls if t_r0 < tf < t_r1]
        if f_mid:
            duties.append(100.0 * (f_mid[0] - t_r0) / (t_r1 - t_r0))

    return {
        "v_min_mv": round(v_min * 1e3, 2),
        "v_max_mv": round(v_max * 1e3, 2),
        "v_oh_drop_mv": round((vdd - v_max) * 1e3, 2),
        "duty_pct": round(float(np.mean(duties)) if duties else -1.0, 2),
        "tr_ps": round(float(np.mean(trs)) if trs else -1.0, 1),
        "tf_ps": round(float(np.mean(tfs)) if tfs else -1.0, 1),
        "n_cycles": len(duties),
    }


def sim_corner(args: tuple[str, str, float, int]) -> tuple[str, dict]:
    cname, lib_c, vdd, temp = args
    w = OUT_DIR / cname
    w.mkdir(parents=True, exist_ok=True)
    deck = w / f"tb_{cname}.cir"
    # Cases:
    # 1) 300 mVppd AC-coupled (C_ac=10 pF, 50 Ohm per side source -> driven Vsrc=600mVppd so loaded=300mVppd!)
    #    Wait: let's drive exact 300 mVppd at the pins via 50 Ohm source with 2x open-circuit amplitude,
    #    AND also measure exact R_diff!
    # 2) 800 mVppd AC-coupled
    # 3) 300 mVppd DC-biased Vcm=0.6 V, 1.2 V (and 0.5 V, 1.3 V)
    # 4) Noise analysis at DC operating point (self-biased vcm_int) for both v_d2s and v_inv1!
    cir = f"""* Schematic verification of refclk_rx_250m_pdk ({cname}: {lib_c}, {vdd}V, {temp}C)
.lib "{PDK_LIB}" {lib_c}
.include "{DUT_SPICE}"
.temp {temp}
.option reltol=1e-4 abstol=1e-12 vntol=1e-6 method=gear

* --- DUT 1: 300 mVppd AC-coupled (exact 300 mVppd diff at pins -> +-75 mV each side) ---
* Use ideal AC-coupled 50-Ohm differential source with V_oc = 2 * 75mV = 150mV per side
Vdd1 vdd1 0 {vdd}
Vsrc1p s1p 0 SIN(0 0.150 250Meg 0 0 0)
Vsrc1n s1n 0 SIN(0 0.150 250Meg 0 0 180)
Rs1p s1p c1p 50
Rs1n s1n c1n 50
Cac1p c1p p1 100p
Cac1n c1n n1 100p
Xdut1 p1 n1 out1 vdd1 0 refclk_rx_250m_pdk
Cl1 out1 0 150f

* --- DUT 2: 800 mVppd AC-coupled (+-200 mV each side -> V_oc = 400mV per side) ---
Vdd2 vdd2 0 {vdd}
Vsrc2p s2p 0 SIN(0 0.400 250Meg 0 0 0)
Vsrc2n s2n 0 SIN(0 0.400 250Meg 0 0 180)
Rs2p s2p c2p 50
Rs2n s2n c2n 50
Cac2p c2p p2 100p
Cac2n c2n n2 100p
Xdut2 p2 n2 out2 vdd2 0 refclk_rx_250m_pdk
Cl2 out2 0 150f

* --- DUT 3: 300 mVppd DC-biased Vcm = 0.6 V (direct voltage source at pins) ---
Vdd3 vdd3 0 {vdd}
Vp3 p3 0 SIN(0.60 0.075 250Meg 0 0 0)
Vn3 n3 0 SIN(0.60 0.075 250Meg 0 0 180)
Xdut3 p3 n3 out3 vdd3 0 refclk_rx_250m_pdk
Cl3 out3 0 150f

* --- DUT 4: 300 mVppd DC-biased Vcm = 1.2 V ---
Vdd4 vdd4 0 {vdd}
Vp4 p4 0 SIN(1.20 0.075 250Meg 0 0 0)
Vn4 n4 0 SIN(1.20 0.075 250Meg 0 0 180)
Xdut4 p4 n4 out4 vdd4 0 refclk_rx_250m_pdk
Cl4 out4 0 150f

* --- DUT 5: 300 mVppd DC-biased Vcm = 0.5 V ---
Vdd5 vdd5 0 {vdd}
Vp5 p5 0 SIN(0.50 0.075 250Meg 0 0 0)
Vn5 n5 0 SIN(0.50 0.075 250Meg 0 0 180)
Xdut5 p5 n5 out5 vdd5 0 refclk_rx_250m_pdk
Cl5 out5 0 150f

* --- DUT 6: 300 mVppd DC-biased Vcm = 1.3 V ---
Vdd6 vdd6 0 {vdd}
Vp6 p6 0 SIN(1.30 0.075 250Meg 0 0 0)
Vn6 n6 0 SIN(1.30 0.075 250Meg 0 0 180)
Xdut6 p6 n6 out6 vdd6 0 refclk_rx_250m_pdk
Cl6 out6 0 150f

* --- DUT 7: Single-ended ref_p (400 mVpp around 0.9 V), ref_n AC-coupled to GND ---
Vdd7 vdd7 0 {vdd}
Vp7 p7 0 SIN(0.90 0.200 250Meg 0 0 0)
Cac7n n7 0 100p
Xdut7 p7 n7 out7 vdd7 0 refclk_rx_250m_pdk
Cl7 out7 0 150f

* --- DUT N: Noise & R_diff AC testbench (DC-matched Vdd/2 balanced 50+50 Ohm source) ---
VddN vddN 0 {vdd}
VcmN vcmN 0 {vdd/2.0:.4f}
VinN snp 0 DC 0 AC 1
Enp np_s vcmN snp 0 0.5
Enn nn_s vcmN snp 0 -0.5
Rsrc_np np_s pn 50 noisy=0
Rsrc_nn nn_s nn 50 noisy=0
XdutN pn nn outN vddN 0 refclk_rx_250m_pdk
ClN outN 0 150f

.control
set filetype=ascii
set wr_vecnames
set wr_singlescale

* 1) DC op & R_diff check on DUT N
op
let vcm_self = v(xdutn.vcm_int)
let vd2s_dc = v(xdutn.v_d2s)
let vinv1_dc = v(xdutn.v_inv1)
let idd_dc_ma = -i(VddN) * 1e3
echo "DC_OP vcm_self=$&vcm_self vd2s_dc=$&vd2s_dc vinv1_dc=$&vinv1_dc idd_dc_ma=$&idd_dc_ma"

* 2) AC transfer & input impedance at 250 MHz (input at pins vs source!)
ac dec 40 1Meg 20G
let vpin_diff = v(pn) - v(nn)
let z_in = 100 * vpin_diff / (1 - vpin_diff)
let av_d2s_pin = v(xdutn.v_d2s) / vpin_diff
let av_inv1_pin = v(xdutn.v_inv1) / vpin_diff
wrdata ac_data.txt mag(z_in) mag(av_d2s_pin) mag(av_inv1_pin) mag(vpin_diff)

* 3) Noise at v_inv1 (after Stage 1 + INV1) AND at v_d2s!
noise v(xdutn.v_inv1) VinN dec 40 100k 20G
setplot noise1
wrdata noise_inv1.txt onoise_spectrum inoise_spectrum
setplot noise2
let inoise_int = inoise_total
let onoise_int = onoise_total
echo "NOISE_INV1 inoise_rms=$&inoise_int onoise_rms=$&onoise_int"

noise v(xdutn.v_d2s) VinN dec 40 100k 20G
setplot noise3
wrdata noise_d2s.txt onoise_spectrum inoise_spectrum
setplot noise4
let inoise_d2s = inoise_total
let onoise_d2s = onoise_total
echo "NOISE_D2S inoise_rms=$&inoise_d2s onoise_rms=$&onoise_d2s"

* 4) Transient 24 ns (6 cycles of 250 MHz, measure last 3 cycles 12..24 ns)
tran 10p 24n 0 10p
let i1_avg = mean(-i(Vdd1)) * 1e3
let i2_avg = mean(-i(Vdd2)) * 1e3
let vp1_pp = (vecmax(v(p1)-v(n1)) - vecmin(v(p1)-v(n1))) * 1e3
let vp2_pp = (vecmax(v(p2)-v(n2)) - vecmin(v(p2)-v(n2))) * 1e3
echo "TRAN_CURR i1_ma=$&i1_avg i2_ma=$&i2_avg vp1_pp_mv=$&vp1_pp vp2_pp_mv=$&vp2_pp"
wrdata tran_out.txt v(out1) v(out2) v(out3) v(out4) v(out5) v(out6) v(out7) v(p1) v(n1) v(xdut1.v_d2s) v(xdut1.v_inv1)
quit
.endc
.end
"""
    deck.write_text(cir)
    log = run_ng(deck)

    # Parse AC data (skip header row)
    def read_wr(p: Path) -> np.ndarray:
        rows = []
        for ln in p.read_text().splitlines()[1:]:
            toks = ln.strip().split()
            if toks:
                rows.append([float(x) for x in toks])
        return np.asarray(rows, dtype=float)

    ac = read_wr(w / "ac_data.txt")
    f_ac = ac[:, 0]
    i250 = int(np.argmin(np.abs(f_ac - 250e6)))
    r_diff_250 = float(ac[i250, 1])
    av_d2s_250 = float(ac[i250, 2])
    av_inv1_250 = float(ac[i250, 3])
    vpin_gain_250 = float(ac[i250, 4])

    # Noise calculation:
    # NOTE: VinN is the OPEN-CIRCUIT source before 50+50=100 Ohm Rsrc!
    # At the pins, v_pin_diff = vpin_gain * VinN (~0.5 * VinN).
    # Therefore, input-referred RMS noise AT THE PINS is:
    #   v_n_pin_rms = v_n_src_rms * |vpin_gain_250|
    # Wait: even better, compute exact output noise at v_inv1 divided by exact linear gain at 250 MHz:
    #   v_n_pin_rms = onoise_inv1_rms / av_inv1_250  (exact!)
    n_inv1 = read_wr(w / "noise_inv1.txt")
    fn = n_inv1[:, 0]
    onoise_psd = n_inv1[:, 1] ** 2  # ngspice wrdata outputs V/sqrt(Hz) (check sq!)
    # Verify via ngspice's own onoise_total printed in log!
    import re
    m_n1 = re.search(r"NOISE_INV1 inoise_rms=(\S+) onoise_rms=(\S+)", log)
    m_nd = re.search(r"NOISE_D2S inoise_rms=(\S+) onoise_rms=(\S+)", log)
    m_dc = re.search(r"DC_OP vcm_self=(\S+) vd2s_dc=(\S+) vinv1_dc=(\S+) idd_dc_ma=(\S+)", log)
    m_tc = re.search(r"TRAN_CURR i1_ma=(\S+) i2_ma=(\S+) vp1_pp_mv=(\S+) vp2_pp_mv=(\S+)", log)

    onoise_inv1_rms = float(m_n1.group(2))
    onoise_d2s_rms = float(m_nd.group(2))
    # Input-referred RMS noise at the differential input pins (V_rms):
    vn_in_pin_inv1 = onoise_inv1_rms / max(av_inv1_250, 1e-6)
    vn_in_pin_d2s = onoise_d2s_rms / max(av_d2s_250, 1e-6)
    # Slew rate at pins for 300 mVppd (V_pk_diff = 150 mV) and 800 mVppd (V_pk_diff = 400 mV) at 250 MHz:
    sr_300 = 2.0 * math.pi * 250e6 * 0.150
    sr_800 = 2.0 * math.pi * 250e6 * 0.400
    jitter_300_fs = (vn_in_pin_inv1 / sr_300) * 1e15
    jitter_800_fs = (vn_in_pin_inv1 / sr_800) * 1e15

    # Also compute actual transient slew rate at v_inv1 zero crossing for 300 mVppd!
    tr = read_wr(w / "tran_out.txt")
    t = tr[:, 0]
    res = {
        "vdd": vdd,
        "temp": temp,
        "vcm_self_v": round(float(m_dc.group(1)), 4),
        "vd2s_dc_v": round(float(m_dc.group(2)), 4),
        "vinv1_dc_v": round(float(m_dc.group(3)), 4),
        "idd_dc_ma": round(float(m_dc.group(4)), 3),
        "idd_300_ma": round(float(m_tc.group(1)), 3),
        "idd_800_ma": round(float(m_tc.group(2)), 3),
        "vpin_300_mvppd": round(float(m_tc.group(3)), 1),
        "vpin_800_mvppd": round(float(m_tc.group(4)), 1),
        "r_diff_250m_ohm": round(r_diff_250, 2),
        "av_d2s_250m": round(av_d2s_250, 2),
        "av_inv1_250m": round(av_inv1_250, 2),
        "vn_in_pin_uvrms_inv1": round(vn_in_pin_inv1 * 1e6, 2),
        "vn_in_pin_uvrms_d2s": round(vn_in_pin_d2s * 1e6, 2),
        "jitter_300mv_fs": round(jitter_300_fs, 1),
        "jitter_800mv_fs": round(jitter_800_fs, 1),
        "ac_300mv": measure_clk(t, tr[:, 1], vdd),
        "ac_800mv": measure_clk(t, tr[:, 2], vdd),
        "vcm_0p6v": measure_clk(t, tr[:, 3], vdd),
        "vcm_1p2v": measure_clk(t, tr[:, 4], vdd),
        "vcm_0p5v": measure_clk(t, tr[:, 5], vdd),
        "vcm_1p3v": measure_clk(t, tr[:, 6], vdd),
        "se_400mv": measure_clk(t, tr[:, 7], vdd),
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
                f"[{cname:2s}] Idd={res['idd_300_ma']:.2f}/{res['idd_800_ma']:.2f}mA | "
                f"Rdiff={res['r_diff_250m_ohm']:.1f}Ohm | Av_d2s={res['av_d2s_250m']:.1f} Av_inv1={res['av_inv1_250m']:.1f} | "
                f"jit300={res['jitter_300mv_fs']:.1f}fs jit800={res['jitter_800mv_fs']:.1f}fs | "
                f"300mV: duty={res['ac_300mv']['duty_pct']}% tr/tf={res['ac_300mv']['tr_ps']}/{res['ac_300mv']['tf_ps']}ps | "
                f"800mV: duty={res['ac_800mv']['duty_pct']}% | "
                f"Vcm(0.5/0.6/1.2/1.3)={res['vcm_0p5v']['duty_pct']}/{res['vcm_0p6v']['duty_pct']}/{res['vcm_1p2v']['duty_pct']}/{res['vcm_1p3v']['duty_pct']}% | "
                f"SE={res['se_400mv']['duty_pct']}%",
                flush=True,
            )
    (OUT_DIR / "summary.json").write_text(json.dumps(out, indent=2) + "\n")
    print(f"Done in {time.time() - t0:.1f}s -> {OUT_DIR / 'summary.json'}")


if __name__ == "__main__":
    main()
