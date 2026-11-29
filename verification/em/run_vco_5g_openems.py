#!/usr/bin/env python3
"""Full-Wave 3D FDTD openEMS Electromagnetic Study for SKY130A 5.0 GHz Octagonal LC-VCO Inductor
(`vco5g_ind_oct_2n5_pdk`) and Real Plan-C Chip-Top Metal Environment.

Drives `/usr/bin/octave --quiet` (using verified `openems-0.0.35` & `csxcad-0.0.35` packages) and
`/usr/bin/openEMS sim.xml --numThreads=2` sequentially, keeping host RAM < 250 MB and disk footprint
minimal (no 3D HDF5 field dumps; retains only port voltage/current time-series, Octave builder scripts,
and extracted S/Z/L/Q/R/M JSON data).

Includes an automatic 0.5-second pre-flight Yee-grid topology verifier (decodes `--debug-PEC` VTP
and runs Dijkstra from port `p` to port `n`) to guarantee ZERO staircased turn-to-turn shorts on
45-degree octagonal diagonals before launching full FDTD time-stepping.

Exact SKY130A BEOL stackup from `libs.tech/magic/sky130A.tech`:
  - p-sub (10 Ohm-cm): z in [-125, 0] um (strictly inset from PML-8 so all 6 PML faces see lossless
    background -> unconditional late-time stability to <= -40 dB!), eps_r = 11.9, sigma = 10.0 S/m
  - BEOL SiO2/IMD:     z in [0, 7.9] um, eps_r = 4.1
  - metal3 (underpass / victim traces / MIM lower): z = 2.80 um (SKY130 M3 bot 2.786 um; t=0.845 um, Rsh=0.047 Ohm/sq, sigma=2.518e7 S/m)
  - metal4||metal5 (stitched 1957-via4 inductor turns): z = 5.37 um (M4/M5 interface; t_eff=2.105 um, Rsh=0.01793 Ohm/sq, sigma=2.649e7 S/m)
  - metal5 (chip-top power rings / VDD_Q / MIM upper): z = 5.37 um (SKY130 M5 bot 5.371 um; t=1.260 um, Rsh=0.029 Ohm/sq, sigma=2.737e7 S/m)
  - Air above passivation: z in [7.9, +155] um, eps_r = 1.0

Exact inductor geometry (`vco5g_ind_oct_2n5_pdk`, placed R90 at chip `(0, 210)` -> coil center `(133, 343)`):
  - 45-deg Octagonal Symmetric 3-Turn `met4 || met5` coil with `M3` underpasses
  - D_out = 228.0 um, W = 12.0 um, S = 4.0 um, P = 16.0 um (R0=108, R1=92, R2=76 um)
  - Local coordinates `(X, Y)` = chip `(x_chip - 133, y_chip - 343)`:
      West = -X, East = +X, South = -Y, North = +Y; ports `p/n` exit East at X = +126, Y = -/+16.
"""
from __future__ import annotations

import argparse
import base64
from collections import defaultdict
import heapq
import json
import math
import re
import shutil
import struct
import subprocess
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any

import numpy as np

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO / "results" / "em" / "vco_5g_openems_20261127"

# SKY130A official BEOL elevations (microns) and conductivities (S/m)
Z_SI_BOT = -125.0     # Si substrate bottom (lossless cushion before bottom PML-8 at Z_DOM_BOT!)
Z_DOM_BOT = -155.0    # Inner Z bottom before PML-8
Z_SI_TOP = 0.0
Z_M3 = 2.800          # SKY130 M3 bottom = 2.786 um
Z_M5 = 5.370          # SKY130 M5 bottom = 5.371 um (M4||M5 centroid ~5.38 um)
Z_OX_TOP = 7.900      # Passivation top (~7.5 um)
Z_AIR_TOP = 155.0     # Inner Z top before PML-8

SIGMA_SI = 10.0       # 10 Ohm-cm p-sub (10-15 Ohm-cm SKY130A spec)
EPS_SI = 11.9
EPS_OX = 4.10
SIGMA_M3, T_M3 = 2.518e7, 0.845e-6     # Rsh = 0.047 Ohm/sq
SIGMA_M5, T_M5 = 2.737e7, 1.260e-6     # Rsh = 0.029 Ohm/sq
SIGMA_M45, T_M45 = 2.649e7, 2.105e-6   # Parallel M4||M5: Rsh = 0.01793 Ohm/sq

# Exact octagonal inductor constants (`vco5g_ind_oct_2n5_pdk`)
D_OUT = 228.0
W_TRACE = 12.0
S_SPACE = 4.0
HW = W_TRACE / 2.0
RADII = (108.0, 92.0, 76.0)
Y_BR = 16.0
X_PORT_END = 126.0


def oct_bevel(r: float) -> float:
    return round(r * (math.sqrt(2.0) - 1.0), 3)


def half_oct_polygon_xy(R: float, W: float, y_sign: float, y_gap_east: float, y_gap_west: float) -> list[tuple[float, float]]:
    """Return 12-vertex closed polygon in chip-oriented (X, Y) for one half-octagon turn."""
    hw = W / 2.0
    ro = R + hw
    ri = R - hw
    ao = oct_bevel(ro)
    ai = oct_bevel(ri)
    s = y_sign
    outer = [
        (+ro, s * y_gap_east),
        (+ro, s * ao),
        (+ao, s * ro),
        (-ao, s * ro),
        (-ro, s * ao),
        (-ro, s * y_gap_west),
    ]
    inner = [
        (-ri, s * y_gap_west),
        (-ri, s * ai),
        (-ai, s * ri),
        (+ai, s * ri),
        (+ri, s * ai),
        (+ri, s * y_gap_east),
    ]
    return outer + inner


def fmt_pts_octave(pts: list[tuple[float, float]]) -> str:
    xs = " ".join(f"{p[0]:.3f}" for p in pts)
    ys = " ".join(f"{p[1]:.3f}" for p in pts)
    return f"[{xs}; {ys}]"


def build_smooth_1d(anchors: list[float], lo: float, hi: float, d_min: float, d_max: float = 32.0, ratio: float = 1.48) -> list[float]:
    """Smoothly fill every gap between sorted anchor points & outer bounds with step >= d_min and max ratio <= ratio."""
    pts = sorted(set(round(float(v), 3) for v in anchors))
    # First prune anchors closer than 0.92 * d_min
    pruned = [pts[0]]
    for p in pts[1:]:
        if p - pruned[-1] >= 0.92 * d_min:
            pruned.append(p)
    # Build complete list including lo and hi
    all_pts = list(pruned)
    if lo < all_pts[0] - 0.92 * d_min:
        all_pts = [round(lo, 3)] + all_pts
    else:
        all_pts[0] = round(lo, 3)
    if hi > all_pts[-1] + 0.92 * d_min:
        all_pts = all_pts + [round(hi, 3)]
    else:
        all_pts[-1] = round(hi, 3)

    # Fill any interior gap [a, b] smoothly so adjacent cell step ratio never exceeds ~1.8x!
    filled = [all_pts[0]]
    for i in range(len(all_pts) - 1):
        a, b = all_pts[i], all_pts[i + 1]
        span = b - a
        prev_d = (all_pts[i] - all_pts[i - 1]) if i > 0 else d_max
        next_d = (all_pts[i + 2] - all_pts[i + 1]) if i + 2 < len(all_pts) else d_max
        if span <= max(d_min * 1.8, min(d_max, min(prev_d, next_d) * ratio)):
            filled.append(b)
            continue
        left_s = [a]
        right_s = [b]
        dl = max(d_min, min(d_max, prev_d * ratio))
        dr = max(d_min, min(d_max, next_d * ratio))
        while right_s[-1] - left_s[-1] > max(dl, dr) * 1.45:
            if dl <= dr:
                nxt = left_s[-1] + dl
                if right_s[-1] - nxt < max(d_min, 0.7 * dr):
                    break
                left_s.append(round(nxt, 3))
                dl = min(d_max, dl * ratio)
            else:
                nxt = right_s[-1] - dr
                if nxt - left_s[-1] < max(d_min, 0.7 * dl):
                    break
                right_s.append(round(nxt, 3))
                dr = min(d_max, dr * ratio)
        mid_gap = right_s[-1] - left_s[-1]
        max_allow = min(d_max, max(dl, dr) * 1.35)
        mid_pts = []
        if mid_gap > max_allow:
            n_mid = int(math.ceil(mid_gap / max_allow))
            for k in range(1, n_mid):
                mid_pts.append(round(left_s[-1] + k * mid_gap / n_mid, 3))
        filled.extend(left_s[1:] + mid_pts + list(reversed(right_s)))
    return sorted(set(filled))


def verify_coil_yee_topology(sim_dir: Path) -> dict[str, Any]:
    """0.5-second pre-flight Yee-grid topology check via `--debug-PEC` VTP decoding + Dijkstra.
    Verifies ZERO staircased turn-to-turn shorts (true 3-turn coil path ~2180 um traversing both M3 underpasses).
    """
    tree = ET.parse(sim_dir / "sim.xml")
    root = tree.getroot()
    for prop in root.findall(".//ConductingSheet"):
        prop.tag = "Metal"
        for k in list(prop.attrib):
            if k != "Name":
                del prop.attrib[k]
    pec_xml = sim_dir / "_topo_pec.xml"
    tree.write(pec_xml)
    subprocess.run(
        ["/usr/bin/openEMS", pec_xml.name, "--no-simulation", "--debug-PEC"],
        cwd=sim_dir, capture_output=True, text=True,
    )
    vtp_path = sim_dir / "PEC_dump.vtp"
    if not vtp_path.exists():
        raise RuntimeError(f"PEC_dump.vtp not generated in {sim_dir}")
    raw = vtp_path.read_bytes()
    m_app = re.search(rb'<AppendedData\s+encoding="([^"]+)">\s*_', raw)
    hdr = raw[:m_app.start()].decode("ascii")
    app = raw[m_app.end():raw.rfind(b"</AppendedData>")]

    def read_arr(offset: int, dtype: str) -> np.ndarray:
        sub = app[offset:]
        h0 = base64.b64decode(sub[:16])
        nb, _, _ = struct.unpack_from("<III", h0, 0)
        h_b64_len = (((3 + nb) * 4 + 2) // 3) * 4
        h_raw = base64.b64decode(sub[:h_b64_len])
        cszs = struct.unpack_from(f"<{nb}I", h_raw, 12)
        d_b64_len = ((sum(cszs) + 2) // 3) * 4
        d_raw = base64.b64decode(sub[h_b64_len:h_b64_len + d_b64_len])
        pos, out = 0, bytearray()
        for csz in cszs:
            out.extend(zlib.decompress(d_raw[pos:pos + csz]))
            pos += csz
        return np.frombuffer(out, dtype=dtype)

    pts_off = int(re.search(r'Name="Points"[^>]*offset="(\d+)"', hdr).group(1))
    conn_offs = [int(m.group(1)) for m in re.finditer(r'Name="connectivity"[^>]*offset="(\d+)"', hdr)]
    pts = read_arr(pts_off, "<f4").reshape(-1, 3) * 1e6
    conn = read_arr(conn_offs[1], "<i8").reshape(-1, 2)

    adj: dict[tuple[float, float, float], set[tuple[float, float, float]]] = defaultdict(set)
    for a, b in conn:
        ka = (round(float(pts[a, 0]), 2), round(float(pts[a, 1]), 2), round(float(pts[a, 2]), 2))
        kb = (round(float(pts[b, 0]), 2), round(float(pts[b, 1]), 2), round(float(pts[b, 2]), 2))
        adj[ka].add(kb)
        adj[kb].add(ka)

    s_cand = min(adj.keys(), key=lambda p: (p[0] - 120.0) ** 2 + (p[1] + 15.0) ** 2 + (p[2] - Z_M5) ** 2)
    g_cand = min(adj.keys(), key=lambda p: (p[0] - 120.0) ** 2 + (p[1] - 15.0) ** 2 + (p[2] - Z_M5) ** 2)
    pq: list[tuple[float, tuple[float, float, float], list[tuple[float, float, float]]]] = [(0.0, s_cand, [s_cand])]
    best = {s_cand: 0.0}
    res_dist, res_path = -1.0, []
    while pq:
        dist, u, path = heapq.heappop(pq)
        if dist > best.get(u, 1e18):
            continue
        if u == g_cand:
            res_dist, res_path = dist, path
            break
        for w in adj[u]:
            nd = dist + math.sqrt((u[0] - w[0]) ** 2 + (u[1] - w[1]) ** 2 + (u[2] - w[2]) ** 2)
            if nd < best.get(w, 1e18):
                best[w] = nd
                heapq.heappush(pq, (nd, w, path + [w]))

    n_m3 = sum(1 for p in res_path if p[2] < 4.0)
    # Clean temporary PEC debug files immediately
    for p in (pec_xml, vtp_path):
        if p.exists():
            p.unlink()

    ok = (res_dist >= 1950.0) and (n_m3 >= 16)
    return {
        "ok": ok,
        "shortest_path_um": round(res_dist, 1),
        "n_edges": len(res_path),
        "m3_underpass_nodes": n_m3,
    }


def build_octave_script(scenario: str, sim_dir: Path, cfg: dict[str, Any]) -> str:
    """Generate a self-contained Octave script driving CSXCAD + openEMS for the given scenario."""
    dxy = float(cfg["dxy_um"])
    # Modulated wideband Gaussian pulse (f0=35 GHz, fc=31 GHz -> 4..66 GHz 20dB band, DC @ -25.5 dB):
    # - Suppresses DC electrostatic charge trapping in PML-8 while keeping strong SNR from 0.5..20 GHz!
    # - Finite pulse (~92 ps) enables openEMS built-in EndCriteria=1e-4 (-40 dB) automatic stop!
    f0 = float(cfg.get("f0_ghz", 35.0)) * 1e9
    fc = float(cfg.get("fc_ghz", 31.0)) * 1e9
    end_criteria = float(cfg.get("end_criteria", 1e-4))
    max_ts = int(cfg.get("max_timesteps", 34000))
    r_port1 = float(cfg.get("r_port1", 150.0))
    env_mode = cfg["env_mode"]
    keepout_um = float(cfg.get("keepout_um", 26.0))
    domain_xy = cfg.get("domain_xy", (-195.0, 195.0, -195.0, 195.0))
    x_min, x_max, y_min, y_max = domain_xy

    # Inset ONLY the lossy Si substrate (Kappa=10) from PML-8; lossless SiO2 (Kappa=0, eps_r=4.1)
    # spans the full XY domain so the thin BEOL z-layers [0..7.9 um] always sit in eps_r=4.1 (large CFL dt!).
    si_x0, si_x1 = x_min + 22.0, x_max - 22.0
    si_y0, si_y1 = y_min + 22.0, y_max - 22.0

    lines: list[str] = [
        "clear; close all;",
        "addpath('/usr/share/octave/packages/openems-0.0.35');",
        "addpath('/usr/share/octave/packages/csxcad-0.0.35');",
        f"Sim_Path = '{sim_dir.resolve()}';",
        "unit = 1e-6;",
        f"f0 = {f0:.6e}; fc = {fc:.6e};",
        f"FDTD = InitFDTD('NrTS', {max_ts}, 'EndCriteria', {end_criteria:.2e});",
        "FDTD = SetGaussExcite(FDTD, f0, fc);",
        "FDTD = SetBoundaryCond(FDTD, {'PML_8','PML_8','PML_8','PML_8','PML_8','PML_8'});",
        "CSX = InitCSX();",
        "",
        "% --- SKY130A Materials ---",
        "CSX = AddMaterial(CSX, 'si_sub');",
        f"CSX = SetMaterialProperty(CSX, 'si_sub', 'Epsilon', {EPS_SI}, 'Kappa', {SIGMA_SI});",
        "CSX = AddMaterial(CSX, 'sio2');",
        f"CSX = SetMaterialProperty(CSX, 'sio2', 'Epsilon', {EPS_OX});",
        f"CSX = AddConductingSheet(CSX, 'm3',  {SIGMA_M3:.4e},  {T_M3:.4e});",
        f"CSX = AddConductingSheet(CSX, 'm5',  {SIGMA_M5:.4e},  {T_M5:.4e});",
        f"CSX = AddConductingSheet(CSX, 'm45', {SIGMA_M45:.4e}, {T_M45:.4e});",
        "CSX = AddMetal(CSX, 'via_metal');",
        "",
        "% --- Substrate (inset from PML-8 for unconditional stability) & Full-Span Lossless BEOL Oxide ---",
        f"CSX = AddBox(CSX, 'si_sub', 1, [{si_x0:.1f} {si_y0:.1f} {Z_SI_BOT:.1f}], [{si_x1:.1f} {si_y1:.1f} {Z_SI_TOP:.3f}]);",
        f"CSX = AddBox(CSX, 'sio2',   2, [{x_min-150.0:.1f} {y_min-150.0:.1f} {Z_SI_TOP:.3f}], [{x_max+150.0:.1f} {y_max+150.0:.1f} {Z_OX_TOP:.3f}]);",
        "",
        "% --- Octagonal 3-Turn `vco5g_ind_oct_2n5_pdk` Coil (stitched M4||M5 + M3 underpasses) ---",
    ]

    for k, R in enumerate(RADII):
        y_gap_w = 0.0 if k == 2 else (Y_BR - HW)
        y_gap_e = Y_BR - HW
        for sgn in (-1.0, 1.0):
            pts = half_oct_polygon_xy(R, W_TRACE, sgn, y_gap_east=y_gap_e, y_gap_west=y_gap_w)
            lines.append(f"CSX = AddPolygon(CSX, 'm45', 10, 'z', {Z_M5:.3f}, {fmt_pts_octave(pts)});")

    R0, R1, R2 = RADII
    # Port 1 spans 2 cells in X (X in [120..126] = 6 um wide -> voltage probe sits strictly interior at X=123!)
    lines += [
        "% West Crossover (Turn 0 <-> Turn 1): M5 overpass + M3 underpass",
        f"CSX = AddBox(CSX, 'm5', 11, [{-R0-HW:.1f} -10.0 {Z_M5:.3f}], [{-R0+HW:.1f} +6.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm5', 11, [{-R0-HW:.1f} -6.0 {Z_M5:.3f}], [{-R1+HW:.1f} +6.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm5', 11, [{-R1-HW:.1f} -6.0 {Z_M5:.3f}], [{-R1+HW:.1f} +10.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm3', 11, [{-R0-HW:.1f} -22.0 {Z_M3:.3f}], [{-R0+HW:.1f} +22.0 {Z_M3:.3f}]);",
        f"CSX = AddBox(CSX, 'm3', 11, [{-R0-HW:.1f} -22.0 {Z_M3:.3f}], [{-R1+HW:.1f} -10.0 {Z_M3:.3f}]);",
        f"CSX = AddBox(CSX, 'via_metal', 12, [{-R0-3.0:.1f} +12.0 {Z_M3:.3f}], [{-R0+3.0:.1f} +18.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'via_metal', 12, [{-R1-3.0:.1f} -18.0 {Z_M3:.3f}], [{-R1+3.0:.1f} -12.0 {Z_M5:.3f}]);",
        "% East Crossover (Turn 1 <-> Turn 2): M5 overpass + M3 underpass",
        f"CSX = AddBox(CSX, 'm5', 11, [{R1-HW:.1f} -10.0 {Z_M5:.3f}], [{R1+HW:.1f} +6.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm5', 11, [{R2-HW:.1f} -6.0 {Z_M5:.3f}], [{R1+HW:.1f} +6.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm5', 11, [{R2-HW:.1f} -6.0 {Z_M5:.3f}], [{R2+HW:.1f} +10.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm3', 11, [{R1-HW:.1f} -22.0 {Z_M3:.3f}], [{R1+HW:.1f} +22.0 {Z_M3:.3f}]);",
        f"CSX = AddBox(CSX, 'm3', 11, [{R2-HW:.1f} -22.0 {Z_M3:.3f}], [{R1+HW:.1f} -10.0 {Z_M3:.3f}]);",
        f"CSX = AddBox(CSX, 'via_metal', 12, [{R1-3.0:.1f} +12.0 {Z_M3:.3f}], [{R1+3.0:.1f} +18.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'via_metal', 12, [{R2-3.0:.1f} -18.0 {Z_M3:.3f}], [{R2+3.0:.1f} -12.0 {Z_M5:.3f}]);",
        "% Symmetric East Differential Feed Arms `p` (Y=-16) & `n` (Y=+16) + 2-cell-wide Port 1 (X=[120..126], Y=[-6..+6])",
        f"CSX = AddBox(CSX, 'm45', 10, [114.0 -22.0 {Z_M5:.3f}], [{X_PORT_END:.1f} -10.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm45', 10, [114.0 +10.0 {Z_M5:.3f}], [{X_PORT_END:.1f} +22.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm45', 10, [{X_PORT_END-6.0:.1f} -10.0 {Z_M5:.3f}], [{X_PORT_END:.1f} -6.0 {Z_M5:.3f}]);",
        f"CSX = AddBox(CSX, 'm45', 10, [{X_PORT_END-6.0:.1f} +6.0 {Z_M5:.3f}], [{X_PORT_END:.1f} +10.0 {Z_M5:.3f}]);",
        f"[CSX, port{{1}}] = AddLumpedPort(CSX, 20, 1, {r_port1:.2f}, [{X_PORT_END-6.0:.1f} -6.0 {Z_M5:.3f}], [{X_PORT_END:.1f} +6.0 {Z_M5:.3f}], [0 1 0], true);",
    ]

    extra_x: list[float] = []
    extra_y: list[float] = []

    if env_mode == "plan_c":
        lines += [
            "",
            "% === SCENARIO: Plan-C Current Chip-Top Environment ===",
            "% 1. Closed M5 VSS Ring (West 26 um, North 27 um, East VCO riser 39 um + Central spine 126 um, South closure)",
            f"CSX = AddBox(CSX, 'm5', 9, [-154.0 -234.0 {Z_M5:.3f}], [-140.0 +163.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [-154.0 +141.0 {Z_M5:.3f}], [+264.0 +163.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+153.0 -116.0 {Z_M5:.3f}], [+178.5 +163.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+240.0 -234.0 {Z_M5:.3f}], [+264.0 +163.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [-154.0 -234.0 {Z_M5:.3f}], [+264.0 -220.0 {Z_M5:.3f}]);",
            "% 2. M5 VDD_Q Kelvin Highway (East 67 um) + South M5 VDD_Q Branch (26 um South)",
            f"CSX = AddBox(CSX, 'm5', 9, [+181.0 -131.0 {Z_M5:.3f}], [+205.0 +135.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+51.0  -144.0 {Z_M5:.3f}], [+191.0 -140.0 {Z_M5:.3f}]);",
            "% 3. lf_k4 Dual-MIM Capacitor Block (32 um South, X=[114..213], Y=[-210..-146])",
            f"CSX = AddBox(CSX, 'm3', 9, [+114.0 -210.0 {Z_M3:.3f}], [+213.0 -146.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+114.0 -210.0 {Z_M5:.3f}], [+213.0 -146.0 {Z_M5:.3f}]);",
            "% 4. DEC_BIAS Decap Bank (45 um South, X=[-132..+9], Y=[-183..-159])",
            f"CSX = AddBox(CSX, 'm3', 9, [-132.0 -183.0 {Z_M3:.3f}], [+9.0 -159.0 {Z_M3:.3f}]);",
            "% 5. Victim Port 2: fb250 M3 trace 22 um South (Y=-136, X=[+21..+243]) + VSS return loop",
            f"CSX = AddBox(CSX, 'm3', 10, [+21.0 -138.0 {Z_M3:.3f}], [+243.0 -135.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+240.0 -138.0 {Z_M3:.3f}], [+246.0 -135.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm3', 10, [+21.0 -220.0 {Z_M3:.3f}], [+27.0 -150.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+21.0 -226.0 {Z_M3:.3f}], [+27.0 -220.0 {Z_M5:.3f}]);",
            f"[CSX, port{{2}}] = AddLumpedPort(CSX, 20, 2, 50.0, [+21.0 -150.0 {Z_M3:.3f}], [+27.0 -138.0 {Z_M3:.3f}], [0 1 0], false);",
            "% 6. Victim Port 3: vctrl / lf_k4 loop (Y=-142, 26 um South, X=[+105..+156], return via South VSS)",
            f"CSX = AddBox(CSX, 'm3', 10, [+105.0 -144.0 {Z_M3:.3f}], [+156.0 -141.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm3', 10, [+150.0 -146.0 {Z_M3:.3f}], [+156.0 -141.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm3', 10, [+105.0 -220.0 {Z_M3:.3f}], [+111.0 -156.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+105.0 -226.0 {Z_M3:.3f}], [+111.0 -220.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+150.0 -226.0 {Z_M3:.3f}], [+156.0 -210.0 {Z_M5:.3f}]);",
            f"[CSX, port{{3}}] = AddLumpedPort(CSX, 20, 3, 50.0, [+105.0 -156.0 {Z_M3:.3f}], [+111.0 -144.0 {Z_M3:.3f}], [0 1 0], false);",
        ]
        extra_x = [-154, -140, 21, 27, 105, 111, 153, 178.5, 205, 240, 264]
        extra_y = [-234, -220, -210, -183, -156, -150, -144, -138, -135, 141, 163]

    elif env_mode == "hardened":
        k = keepout_um
        x_w_in = round(-(114.0 + k) / 3.0) * 3.0   # -180
        x_w_out = x_w_in - 15.0                    # -195
        y_n_in = round((114.0 + k) / 3.0) * 3.0    # +180
        y_n_out = y_n_in + 21.0                    # +201
        x_e_in = round((114.0 + k) / 3.0) * 3.0    # +180
        x_e_out = x_e_in + 24.0                    # +204
        y_s_in = -y_n_in                           # -180
        lines += [
            "",
            f"% === SCENARIO: EM-Hardened Open-Slit Ring & {k:.0f} um Expanded Keepout ===",
            "% 1. Open-Slit M5 VSS Bars (24 um slit at NW corner breaking eddy loop! All bars >= 66 um from coil)",
            f"CSX = AddBox(CSX, 'm5', 9, [{x_w_out:.1f} -255.0 {Z_M5:.3f}], [{x_w_in:.1f} {y_n_in-24.0:.1f} {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [{x_w_in+24.0:.1f} {y_n_in:.1f} {Z_M5:.3f}], [{x_e_out:.1f} {y_n_out:.1f} {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [{x_e_in:.1f} -117.0 {Z_M5:.3f}], [{x_e_out:.1f} {y_n_out:.1f} {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+240.0 -255.0 {Z_M5:.3f}], [+264.0 {y_n_out:.1f} {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [{x_w_out:.1f} -255.0 {Z_M5:.3f}], [+264.0 -240.0 {Z_M5:.3f}]);",
            "% 2. M5 VDD_Q Highway pushed East (>=96 um) & South branch pushed to keepout >= 66 um",
            f"CSX = AddBox(CSX, 'm5', 9, [+210.0 -183.0 {Z_M5:.3f}], [+234.0 +165.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+51.0 {y_s_in-3.0:.1f} {Z_M5:.3f}], [+222.0 {y_s_in:.1f} {Z_M5:.3f}]);",
            "% 3. lf_k4 Dual-MIM Block pushed South to >= 66 um keepout",
            f"CSX = AddBox(CSX, 'm3', 9, [+114.0 {y_s_in-63.0:.1f} {Z_M3:.3f}], [+213.0 {y_s_in:.1f} {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [+114.0 {y_s_in-63.0:.1f} {Z_M5:.3f}], [+213.0 {y_s_in:.1f} {Z_M5:.3f}]);",
            "% 4. DEC_BIAS pushed South to >= 66 um keepout",
            f"CSX = AddBox(CSX, 'm3', 9, [-132.0 {y_s_in-24.0:.1f} {Z_M3:.3f}], [+9.0 {y_s_in:.1f} {Z_M3:.3f}]);",
            "% 5. Relocated Victim Port 2 (fb250 moved outside quiet zone to Y=-196.5, 82.5 um South)",
            f"CSX = AddBox(CSX, 'm3', 10, [+21.0 -198.0 {Z_M3:.3f}], [+243.0 -195.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+240.0 -198.0 {Z_M3:.3f}], [+246.0 -195.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'm3', 10, [+21.0 -240.0 {Z_M3:.3f}], [+27.0 -210.0 {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+21.0 -246.0 {Z_M3:.3f}], [+27.0 -240.0 {Z_M5:.3f}]);",
            f"[CSX, port{{2}}] = AddLumpedPort(CSX, 20, 2, 50.0, [+21.0 -210.0 {Z_M3:.3f}], [+27.0 -198.0 {Z_M3:.3f}], [0 1 0], false);",
            "% 6. Relocated Victim Port 3 (vctrl/lf_k4 pushed to 66 um South)",
            f"CSX = AddBox(CSX, 'm3', 10, [+105.0 {y_s_in+3.0:.1f} {Z_M3:.3f}], [+156.0 {y_s_in+6.0:.1f} {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm3', 10, [+150.0 {y_s_in:.1f} {Z_M3:.3f}], [+156.0 {y_s_in+6.0:.1f} {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm3', 10, [+105.0 -240.0 {Z_M3:.3f}], [+111.0 {y_s_in-9.0:.1f} {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+105.0 -246.0 {Z_M3:.3f}], [+111.0 -240.0 {Z_M5:.3f}]);",
            f"CSX = AddBox(CSX, 'via_metal', 12, [+150.0 -246.0 {Z_M3:.3f}], [+156.0 {y_s_in-63.0:.1f} {Z_M5:.3f}]);",
            f"[CSX, port{{3}}] = AddLumpedPort(CSX, 20, 3, 50.0, [+105.0 {y_s_in-9.0:.1f} {Z_M3:.3f}], [+111.0 {y_s_in+3.0:.1f} {Z_M3:.3f}], [0 1 0], false);",
        ]
        extra_x = [x_w_out, x_w_in, 21, 27, 105, 111, x_e_in, x_e_out, 240, 264]
        extra_y = [-255, -240, -210, -198, -195, y_s_in - 9, y_s_in + 3, y_s_in + 6, y_n_in, y_n_out]

    elif env_mode in ("sweep_closed", "sweep_slit"):
        k = keepout_um
        r_in = round((114.0 + k) / 3.0) * 3.0
        r_out = r_in + 15.0
        x_e_in = max(r_in, 153.0)
        x_e_out = x_e_in + 15.0
        lines.append(f"% === SCENARIO: Keepout Sweep ({env_mode}, keepout = {k:.0f} um) ===")
        if env_mode == "sweep_closed":
            lines += [
                f"CSX = AddBox(CSX, 'm5', 9, [{-r_out:.1f} {-r_out:.1f} {Z_M5:.3f}], [{-r_in:.1f} {r_out:.1f} {Z_M5:.3f}]);",
                f"CSX = AddBox(CSX, 'm5', 9, [{x_e_in:.1f} {-r_out:.1f} {Z_M5:.3f}], [{x_e_out:.1f} {r_out:.1f} {Z_M5:.3f}]);",
                f"CSX = AddBox(CSX, 'm5', 9, [{-r_out:.1f} {r_in:.1f} {Z_M5:.3f}], [{x_e_out:.1f} {r_out:.1f} {Z_M5:.3f}]);",
                f"CSX = AddBox(CSX, 'm5', 9, [{-r_out:.1f} {-r_out:.1f} {Z_M5:.3f}], [{x_e_out:.1f} {-r_in:.1f} {Z_M5:.3f}]);",
            ]
        else:
            lines += [
                f"CSX = AddBox(CSX, 'm5', 9, [{-r_out:.1f} {-r_out:.1f} {Z_M5:.3f}], [{-r_in:.1f} {r_in-24.0:.1f} {Z_M5:.3f}]);",
                f"CSX = AddBox(CSX, 'm5', 9, [{x_e_in:.1f} {-r_in+24.0:.1f} {Z_M5:.3f}], [{x_e_out:.1f} {r_out:.1f} {Z_M5:.3f}]);",
                f"CSX = AddBox(CSX, 'm5', 9, [{-r_in+24.0:.1f} {r_in:.1f} {Z_M5:.3f}], [{x_e_out:.1f} {r_out:.1f} {Z_M5:.3f}]);",
                f"CSX = AddBox(CSX, 'm5', 9, [{-r_out:.1f} {-r_out:.1f} {Z_M5:.3f}], [{x_e_in-24.0:.1f} {-r_in:.1f} {Z_M5:.3f}]);",
            ]
        lines += [
            f"CSX = AddBox(CSX, 'm3', 9, [-48.0 {-r_in-63.0:.1f} {Z_M3:.3f}], [+48.0 {-r_in:.1f} {Z_M3:.3f}]);",
            f"CSX = AddBox(CSX, 'm5', 9, [-48.0 {-r_in-63.0:.1f} {Z_M5:.3f}], [+48.0 {-r_in:.1f} {Z_M5:.3f}]);",
        ]
        extra_x = [-r_out, -r_in, x_e_in, x_e_out]
        extra_y = [-r_in - 63.0, -r_out, -r_in, r_in, r_out]

    # Exact sliver-free grid (dxy = 3.0 um standard -> ALL coil lines exact multiples of 3.0 um; dxy = 2.5 um refined)
    if abs(dxy - 3.0) < 0.05:
        x_core = list(range(-114, -39, 3)) + list(range(-36, 42, 6)) + list(range(42, 129, 3))
        y_core = list(range(-114, -39, 3)) + [-36, -30, -24] + list(range(-21, 24, 3)) + [24, 30, 36] + list(range(42, 117, 3))
    else:
        # Refined dxy = 2.5 um
        x_core = (
            [round(v, 3) for v in np.arange(-115.0, -40.0, dxy)]
            + [round(v, 3) for v in np.arange(-37.5, 40.0, 2.0 * dxy)]
            + [round(v, 3) for v in np.arange(42.5, 126.5, dxy)]
        )
        y_core = (
            [round(v, 3) for v in np.arange(-115.0, -40.0, dxy)]
            + [-35.0, -30.0, -25.0]
            + [round(v, 3) for v in np.arange(-22.5, 23.0, dxy)]
            + [25.0, 30.0, 35.0]
            + [round(v, 3) for v in np.arange(42.5, 115.5, dxy)]
        )

    mx = build_smooth_1d(x_core + extra_x, x_min, x_max, d_min=dxy, d_max=32.0, ratio=1.48)
    my = build_smooth_1d(y_core + extra_y, y_min, y_max, d_min=dxy, d_max=32.0, ratio=1.48)

    # Compact, sliver-free Z axis: 13 interior lines + 16 PML = Nz = 29!
    z_si = [Z_DOM_BOT, Z_SI_BOT, -82.0, -48.0, -24.0, -10.0, 0.0]
    z_core = [0.0, Z_M3, Z_M5, Z_OX_TOP]
    z_air = [Z_OX_TOP, 15.0, 28.0, 50.0, 88.0, Z_AIR_TOP]
    mz = sorted(set(z_si + z_core + z_air))

    mx_str = " ".join(f"{v:.3f}" for v in mx)
    my_str = " ".join(f"{v:.3f}" for v in my)
    mz_str = " ".join(f"{v:.3f}" for v in mz)

    lines += [
        "",
        "% --- Sliver-Free Graded 3D Mesh (PML_8 on all 6 faces) ---",
        f"mesh.x = [{mx_str}];",
        f"mesh.y = [{my_str}];",
        f"mesh.z = [{mz_str}];",
        "mesh = AddPML(mesh, [8 8 8 8 8 8]);",
        "CSX = DefineRectGrid(CSX, unit, mesh);",
        "fprintf('MESH_INFO Nx=%d Ny=%d Nz=%d Cells=%d min_dx=%.2f min_dy=%.2f min_dz=%.2f\\n', ...",
        "  numel(mesh.x), numel(mesh.y), numel(mesh.z), numel(mesh.x)*numel(mesh.y)*numel(mesh.z), ...",
        "  min(diff(mesh.x)), min(diff(mesh.y)), min(diff(mesh.z)));",
        "xml_file = fullfile(Sim_Path, 'sim.xml');",
        "WriteOpenEMS(xml_file, FDTD, CSX);",
        "fprintf('XML_WRITTEN %s\\n', xml_file);",
    ]
    return "\n".join(lines) + "\n"


def load_openems_ui_file(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Read openEMS ASCII time-domain probe file (`port_ut*` / `port_it*`)."""
    ts = []
    vs = []
    with path.open("r", encoding="utf-8", errors="ignore") as f:
        for ln in f:
            s = ln.strip()
            if not s or s.startswith("%") or s.startswith("#"):
                continue
            toks = s.split()
            if len(toks) >= 2:
                ts.append(float(toks[0]))
                vs.append(float(toks[1]))
    return np.asarray(ts, dtype=float), np.asarray(vs, dtype=float)


def dft_time2freq(t: np.ndarray, val: np.ndarray, freqs_hz: np.ndarray) -> np.ndarray:
    """Exact trapezoidal Fourier integral (matching openEMS `DFT_time2freq.m`)."""
    dt = np.diff(t)
    w = np.empty_like(t)
    w[0] = 0.5 * dt[0]
    w[-1] = 0.5 * dt[-1]
    w[1:-1] = 0.5 * (dt[:-1] + dt[1:])
    phase = -2.0 * math.pi * np.outer(freqs_hz, t)
    return (np.cos(phase) + 1j * np.sin(phase)) @ (val * w)


def extract_metrics(sim_dir: Path, r_port1: float, has_victim_ports: bool) -> dict[str, Any]:
    """Post-process openEMS port_ut*/port_it* waveforms into wideband Z, L, R, Q, SRF, S21, M."""
    freqs_ghz = np.round(np.linspace(0.5, 10.0, 191), 4)
    freqs_srf_ghz = np.round(np.linspace(0.5, 22.0, 431), 4)
    freqs_hz = freqs_ghz * 1e9
    freqs_srf_hz = freqs_srf_ghz * 1e9
    w_rad = 2.0 * math.pi * freqs_hz

    tu1, u1t = load_openems_ui_file(sim_dir / "port_ut1")
    ti1, i1t = load_openems_ui_file(sim_dir / "port_it1")

    U1 = dft_time2freq(tu1, u1t, freqs_hz)
    I1 = dft_time2freq(ti1, i1t, freqs_hz)
    Z11 = U1 / I1
    sign_i = 1.0
    if np.imag(Z11[10]) < 0:
        sign_i = -1.0
        I1 = -I1
        Z11 = U1 / I1

    R_ser = np.real(Z11)
    X_ser = np.imag(Z11)
    L_eff_nh = (X_ser / w_rad) * 1e9
    Q_eff = X_ser / np.where(np.abs(R_ser) > 1e-9, R_ser, 1e-9)

    U1_wide = dft_time2freq(tu1, u1t, freqs_srf_hz)
    I1_wide = sign_i * dft_time2freq(ti1, i1t, freqs_srf_hz)
    X_wide = np.imag(U1_wide / I1_wide)
    srf_ghz = None
    mask_hi = freqs_srf_ghz >= 1.5
    xs_hi = X_wide[mask_hi]
    fs_hi = freqs_srf_ghz[mask_hi]
    cross = np.where((xs_hi[:-1] > 0) & (xs_hi[1:] <= 0))[0]
    if len(cross) > 0:
        i0 = cross[0]
        frac = xs_hi[i0] / (xs_hi[i0] - xs_hi[i0 + 1])
        srf_ghz = float(fs_hi[i0] + frac * (fs_hi[i0 + 1] - fs_hi[i0]))

    Z0 = 50.0
    a1_50 = 0.5 * (U1 + Z0 * I1) / math.sqrt(Z0)
    b1_50 = 0.5 * (U1 - Z0 * I1) / math.sqrt(Z0)
    S11_50 = b1_50 / a1_50

    def at_f(arr: np.ndarray, f_target: float) -> float:
        return float(np.interp(f_target, freqs_ghz, arr))

    out: dict[str, Any] = {
        "n_samples_td": int(len(tu1)),
        "t_end_ns": round(float(tu1[-1] * 1e9), 4),
        "r_port1_ohm": r_port1,
        "freqs_ghz": freqs_ghz.tolist(),
        "L_eff_nh": np.round(L_eff_nh, 5).tolist(),
        "R_ser_ohm": np.round(R_ser, 5).tolist(),
        "Q_eff": np.round(Q_eff, 4).tolist(),
        "S11_db": np.round(20.0 * np.log10(np.maximum(np.abs(S11_50), 1e-12)), 3).tolist(),
        "at_freq": {
            f"{ft:.1f}GHz": {
                "L_eff_nh": round(at_f(L_eff_nh, ft), 4),
                "R_ser_ohm": round(at_f(R_ser, ft), 4),
                "Q_eff": round(at_f(Q_eff, ft), 3),
                "Rp_ohm": round(at_f(R_ser * (1.0 + Q_eff ** 2), ft), 2),
            }
            for ft in (0.5, 4.0, 5.0, 6.0)
        },
        "Q_peak": round(float(np.max(Q_eff[(freqs_ghz >= 1.0) & (freqs_ghz <= 10.0)])), 3),
        "f_Qpeak_ghz": round(float(freqs_ghz[(freqs_ghz >= 1.0) & (freqs_ghz <= 10.0)][np.argmax(Q_eff[(freqs_ghz >= 1.0) & (freqs_ghz <= 10.0)])]), 3),
        "srf_ghz": None if srf_ghz is None else round(srf_ghz, 2),
    }

    if has_victim_ports:
        victims: dict[str, Any] = {}
        for pnr, pname in ((2, "fb250"), (3, "vctrl_lf")):
            uf = sim_dir / f"port_ut{pnr}"
            if_ = sim_dir / f"port_it{pnr}"
            if not uf.exists() or not if_.exists():
                continue
            tup, upt = load_openems_ui_file(uf)
            tip, ipt = load_openems_ui_file(if_)
            Up = dft_time2freq(tup, upt, freqs_hz)
            Ip = dft_time2freq(tip, ipt, freqs_hz)
            bp_minus = 0.5 * (Up - Z0 * Ip) / math.sqrt(Z0)
            bp_plus = 0.5 * (Up + Z0 * Ip) / math.sqrt(Z0)
            bp = bp_minus if np.linalg.norm(bp_minus) >= np.linalg.norm(bp_plus) else bp_plus
            Sp1 = bp / a1_50
            Sp1_db = 20.0 * np.log10(np.maximum(np.abs(Sp1), 1e-12))
            Zp1 = Up / I1
            M_eff_ph = (np.abs(np.imag(Zp1)) / w_rad) * 1e12
            M_mag_ph = (np.abs(Zp1) / w_rad) * 1e12
            victims[pname] = {
                "S_p1_db": np.round(Sp1_db, 3).tolist(),
                "M_imag_ph": np.round(M_eff_ph, 4).tolist(),
                "M_mag_ph": np.round(M_mag_ph, 4).tolist(),
                "at_freq": {
                    f"{ft:.1f}GHz": {
                        "S_p1_db": round(at_f(Sp1_db, ft), 2),
                        "M_imag_ph": round(at_f(M_eff_ph, ft), 3),
                        "M_mag_ph": round(at_f(M_mag_ph, ft), 3),
                        "Z_p1_mag_ohm": round(at_f(np.abs(Zp1), ft), 4),
                    }
                    for ft in (4.0, 5.0, 6.0)
                },
            }
        out["victims"] = victims

    return out


SCENARIOS: dict[str, dict[str, Any]] = {
    "iso_oct_coarse": {
        "env_mode": "iso",
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 32000,
        "domain_xy": (-195.0, 195.0, -195.0, 195.0),
    },
    "iso_oct_refined": {
        "env_mode": "iso",
        "dxy_um": 2.5,
        "end_criteria": 1e-4,
        "max_timesteps": 36000,
        "domain_xy": (-195.0, 195.0, -195.0, 195.0),
    },
    "plan_c_current": {
        "env_mode": "plan_c",
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 34000,
        "domain_xy": (-205.0, 305.0, -275.0, 205.0),
    },
    "em_hardened_slit": {
        "env_mode": "hardened",
        "keepout_um": 65.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 34000,
        "domain_xy": (-235.0, 305.0, -295.0, 240.0),
    },
    "sweep_closed_26": {
        "env_mode": "sweep_closed",
        "keepout_um": 26.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 36000,
        "domain_xy": (-205.0, 215.0, -250.0, 195.0),
    },
    "sweep_closed_45": {
        "env_mode": "sweep_closed",
        "keepout_um": 45.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 34000,
        "domain_xy": (-225.0, 225.0, -270.0, 215.0),
    },
    "sweep_closed_65": {
        "env_mode": "sweep_closed",
        "keepout_um": 65.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 32000,
        "domain_xy": (-245.0, 245.0, -290.0, 235.0),
    },
    "sweep_slit_26": {
        "env_mode": "sweep_slit",
        "keepout_um": 26.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 36000,
        "domain_xy": (-205.0, 215.0, -250.0, 195.0),
    },
    "sweep_slit_45": {
        "env_mode": "sweep_slit",
        "keepout_um": 45.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 34000,
        "domain_xy": (-225.0, 225.0, -270.0, 215.0),
    },
    "sweep_slit_65": {
        "env_mode": "sweep_slit",
        "keepout_um": 65.0,
        "dxy_um": 3.0,
        "end_criteria": 1e-4,
        "max_timesteps": 32000,
        "domain_xy": (-245.0, 245.0, -290.0, 235.0),
    },
}


def run_one_scenario(name: str, cfg: dict[str, Any], out_root: Path, force: bool = False, dry_run: bool = False) -> dict[str, Any]:
    sim_dir = out_root / "runs" / name
    metrics_json = sim_dir / "metrics.json"
    if metrics_json.exists() and not force and not dry_run:
        print(f"[SKIP] {name}: already completed ({metrics_json})", flush=True)
        return json.loads(metrics_json.read_text())

    if sim_dir.exists():
        shutil.rmtree(sim_dir)
    sim_dir.mkdir(parents=True, exist_ok=True)

    m_file = sim_dir / "build_sim.m"
    m_file.write_text(build_octave_script(name, sim_dir, cfg))

    print(f"=== [{name}] Building CSXCAD XML via Octave (dxy={cfg['dxy_um']} um) ===", flush=True)
    t0 = time.time()
    p_oct = subprocess.run(
        ["/usr/bin/octave", "--quiet", str(m_file)],
        cwd=sim_dir, capture_output=True, text=True, timeout=120,
    )
    (sim_dir / "octave.log").write_text(p_oct.stdout + "\n" + p_oct.stderr)
    if p_oct.returncode != 0 or not (sim_dir / "sim.xml").exists():
        raise RuntimeError(f"Octave failed for {name} (rc={p_oct.returncode}):\n{p_oct.stderr[-600:]}")

    mesh_line = next((ln for ln in p_oct.stdout.splitlines() if ln.startswith("MESH_INFO")), "")
    topo = verify_coil_yee_topology(sim_dir)
    print(f"  {mesh_line} | PREFLIGHT_TOPO={topo}", flush=True)
    if not topo["ok"]:
        raise RuntimeError(f"Pre-flight Yee topology check FAILED for {name}: {topo} (turn-to-turn short detected!)")
    if dry_run:
        p_ck = subprocess.run(["/usr/bin/openEMS", "sim.xml", "--no-simulation"], cwd=sim_dir, capture_output=True, text=True)
        dt_line = next((ln.strip() for ln in p_ck.stdout.splitlines() if "Excitation" in ln or "Timestep" in ln or "Max. number" in ln), "")
        print(f"  [DRY-RUN OK] {dt_line}", flush=True)
        return {"scenario": name, "mesh_info": mesh_line, "preflight_topology": topo}

    num_threads = int(cfg.get("num_threads", 2))
    print(f"=== [{name}] Running /usr/bin/openEMS sim.xml --numThreads={num_threads} ===", flush=True)
    t1 = time.time()
    p_em = subprocess.run(
        ["/usr/bin/openEMS", "sim.xml", f"--numThreads={num_threads}"],
        cwd=sim_dir, capture_output=True, text=True, timeout=2700,
    )
    dt_em = time.time() - t1
    (sim_dir / "openems.log").write_text(p_em.stdout + "\n" + p_em.stderr)
    if p_em.returncode != 0 or not (sim_dir / "port_ut1").exists():
        raise RuntimeError(f"openEMS failed for {name} (rc={p_em.returncode}):\n{p_em.stdout[-800:]}\n{p_em.stderr[-400:]}")

    for scratch_nm in ("et", "ht"):
        sp = sim_dir / scratch_nm
        if sp.exists():
            sp.unlink()

    energy_db = None
    timesteps_run = None
    speed_mcs = None
    for ln in reversed(p_em.stdout.splitlines()):
        if "Energy" in ln and "dB" in ln and energy_db is None:
            m_db = re.search(r"\(\s*([-+]?\d+\.\d+)\s*dB\)", ln)
            if m_db:
                energy_db = float(m_db.group(1))
        if "Time for" in ln and "iterations" in ln and timesteps_run is None:
            m_ts = re.search(r"Time for\s+(\d+)\s+iterations", ln)
            if m_ts:
                timesteps_run = int(m_ts.group(1))
        if "MCells/s" in ln and speed_mcs is None:
            m_sp = re.search(r"Speed:\s*([\d.]+)\s*MCells/s", ln)
            if m_sp:
                speed_mcs = float(m_sp.group(1))

    has_victims = cfg["env_mode"] in ("plan_c", "hardened")
    metrics = extract_metrics(sim_dir, float(cfg.get("r_port1", 150.0)), has_victims)
    metrics["scenario"] = name
    metrics["config"] = cfg
    metrics["mesh_info"] = mesh_line
    metrics["preflight_topology"] = topo
    metrics["elapsed_openems_s"] = round(dt_em, 2)
    metrics["elapsed_total_s"] = round(time.time() - t0, 2)
    metrics["timesteps_run"] = timesteps_run
    metrics["final_energy_db"] = energy_db
    metrics["speed_mcs"] = speed_mcs

    metrics_json.write_text(json.dumps(metrics, indent=2) + "\n")

    m5 = metrics["at_freq"]["5.0GHz"]
    m05 = metrics["at_freq"]["0.5GHz"]
    msg = (
        f"  DONE [{name}] ({dt_em:.1f}s, ts={timesteps_run}, E={energy_db} dB, speed={speed_mcs} MC/s): "
        f"L(0.5G)={m05['L_eff_nh']:.3f} nH R(0.5G)={m05['R_ser_ohm']:.2f} Ohm | "
        f"L(5G)={m5['L_eff_nh']:.3f} nH Q(5G)={m5['Q_eff']:.2f} R(5G)={m5['R_ser_ohm']:.2f} Ohm SRF={metrics['srf_ghz']} GHz"
    )
    if has_victims and "victims" in metrics:
        for vn, vd in metrics["victims"].items():
            v5 = vd["at_freq"]["5.0GHz"]
            msg += f" | {vn}: |S21|={v5['S_p1_db']:.1f} dB, M={v5['M_mag_ph']:.2f} pH"
    print(msg, flush=True)
    return metrics


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--scenarios", nargs="+", default=list(SCENARIOS.keys()))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    out_root = args.out_dir.resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    results = {}
    for name in args.scenarios:
        if name not in SCENARIOS:
            raise ValueError(f"Unknown scenario {name!r}; valid: {list(SCENARIOS.keys())}")
        results[name] = run_one_scenario(name, SCENARIOS[name], out_root, force=args.force, dry_run=args.dry_run)

    print(f"Completed {len(results)} scenario(s) in {out_root}", flush=True)


if __name__ == "__main__":
    main()
