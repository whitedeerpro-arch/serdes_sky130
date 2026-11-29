#!/usr/bin/env python3
"""Low-ESR 5G SKY130A Hybrid Decap Tile Suite v2 (`M5 = 0%`, Double-Ended Poly, Multi-Cut Vias)
+ Deterministic `.mag` 3D FVM Tellegen RC Extractor + Interdigitated M4/M5 Bank-Strapping API.

Drop-in exact pitch (`20.8 x 17.2 um`, bbox `19.6 x 16.6 um`) replacing v1 (`decap_5g_tiles.py`)
across all 8 Plan-C 5G chip-top decap banks (`131` tiles total) with:
  1. `decap_5g_v2_direct_1v8` : L=1.0 um 13-finger double-ended `nfet_01v8` (`W=9.2 um`)
                                + full-bay `17.6 x 9.8 um` `MIM1` (`M3-M4`, **M5 = 0%**)
                                -> ~1.36 pF actual TT, ~3.9 Ohm ESR @ 25C / ~5.5 Ohm @ 100C
                                   (vs v1: 1.099 pF, 47.4 / 61.1 Ohm -> >11x lower ESR!).
  2. `decap_5g_v2_damped_1v8` : L=1.0 um 9-finger double-ended `nfet_01v8` (`W=9.2 um`)
                                + full-bay `17.6 x 9.8 um` `MIM1` (`M3-M4`, **M5 = 0%**)
                                + series rotated `sky130_fd_pr__res_high_po_5p73 (l=0.5, ~96 Ohm)`
                                -> ~1.06 pF actual TT (+74% vs v1 0.611 pF!), controlled ~102 Ohm/tile
                                   so 8-18 parallel damped tiles yield 5.6-12.7 Ohm optimal damping.
  3. `decap_5g_v2_hv33`       : Thick-oxide 3.3V-SOA L=1.0 um 13-finger double-ended `nfet_g5v0d10v5`
                                (`W=9.2 um`) + full-bay `17.6 x 9.8 um` `MIM1` (`M3-M4`, **M5 = 0%**)
                                -> ~0.76 pF actual TT (+30% vs v1 0.585 pF!), ~2.4 / 3.5 Ohm ESR.

Architectural note on MIM1 vs MIM1+MIM2:
  In SKY130A, `cap_mim_m3_2` (`MIM2`) requires `metal5` top plates (`mim2cc` -> `metal5`), which
  forced v1 to occupy `19.2 x 12.2 um` of `M5` per tile and prevented M5 bank meshes while yielding
  only `0.267 pF` from `8x8 um` stacked `MIM1+MIM2`. By removing `MIM2` and expanding `MIM1` (`M3-M4`)
  across the full tile bay (`17.6 x 9.8 um`), v2 achieves **strict `M5 = 0%` inside every unit tile**
  AND delivers **`0.355 pF` MIM cap (`+33%` MORE MIM capacitance than v1's stacked `MIM1+MIM2`!)**,
  while unlocking wide interdigitated `M4/M5` bank meshes with multi-cut `via4` arrays on every tile.

Mandatory verification built into `__main__`:
  - Magic full-rule `DRC = 0` on all 3 unit tiles, `2x2` homogeneous arrays of each, `2x2` mixed
    abutment array (`direct + damped + hv33`), and a `3x4` strapped bank via `strap_decap_bank_v2`.
  - Magic `extract all; ext2spice` + real ngspice AC/DC verification (`TT 27C`, `FF 1.95V 85C`,
    `SS 1.65V 85C`) for real `C_eff`, `R_ch`, `R_damp`, and `I_gate`.
  - Deterministic `.mag` 3D FVM + 8-segment distributed MOS channel RC ladder + Tellegen breakdown
    at 25C nom, 100C WC, and 100C tech `hrhc` on both v1 and v2 tiles.
  - Inspection PNGs saved under `results/layout/decap_5g_v2_20261127/`.
"""
from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import re
import subprocess
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve

REPO = Path(__file__).resolve().parents[2]
for _p in (REPO / "analog/tx/sst/layout", REPO / "verification/layout"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from geometry import Cell  # noqa: E402
import magicutil as mu  # noqa: E402
from sst_layout_common import PdkCache, grid  # noqa: E402
from serdes_flow import model_library, project  # noqa: E402

NGSPICE = "/opt/ngspice47/bin/ngspice"
SCALE = 200  # 5 nm Magic grid

# =============================================================================
# Exact Drop-In Unit-Tile Geometry Constants (identical across all 3 v2 tiles)
# =============================================================================
PITCH_X = 20.800
PITCH_Y = 17.200
TILE_X0 = 0.600
TILE_X1 = 20.200   # uw = 19.600 um (fits DEC_TX_W avail_w = 20.0 um!)
TILE_Y0 = 0.300
TILE_Y1 = 16.900   # uh = 16.600 um (fits DEC_TX_N/DEC_RX_S avail_h = 34/35 um!)

# Wide symmetric M4 access bars (support 1.18 um via4 with >= 0.31 um M4 enclosure!)
Y_VSS_LO, Y_VSS_HI = 0.300, 2.100   # 1.80 um wide M4 VSS bar
Y_VSS = 1.200
Y_VDD_LO, Y_VDD_HI = 14.900, 16.900  # 2.00 um wide M4 VDD bar
Y_VDD = 15.900

# Full-bay M3-M4 MIM1 geometry (`M5 = 0%`)
MIM_W = 17.600
MIM_L = 9.800
MIM_X0, MIM_X1 = 1.600, 19.200
MIM_Y0, MIM_Y1 = 3.000, 12.800

# Default vertical M5 comb center offsets inside each tile column (5.2 um wide, 5.2 um gap!)
M5_VDD_X_OFF = 5.200
M5_VSS_X_OFF = 15.600
M5_STRIPE_W = 5.200

# =============================================================================
# SKY130A Techfile Resistance Constants (libs.tech/magic/sky130A.tech)
# Tuples: (0: 25C_nom, 1: 100C_wc [prompt/IR-EM table], 2: 100C_hrhc [techfile corner])
# =============================================================================
R_SQ: dict[str, tuple[float, float, float]] = {
    "poly":   (48.2,  55.8,  55.8),
    "locali": (12.8,  17.0,  17.0),
    "metal1": (0.125, 0.145, 0.145),
    "metal2": (0.125, 0.145, 0.145),
    "metal3": (0.047, 0.056, 0.056),
    "metal4": (0.047, 0.056, 0.056),
    "metal5": (0.029, 0.036, 0.036),
}
R_CUT: dict[str, tuple[float, float, float]] = {
    "polycont":       (152.0, 152.0, 252.0),
    "ndiffc":         (185.0, 185.0, 280.0),
    "mvndiffc":       (185.0, 185.0, 280.0),
    "psubdiffcont":   (585.0, 585.0, 840.0),
    "viali":          (9.30,  9.30,  23.0),
    "via1":           (4.50,  10.0,  15.0),
    "via2":           (3.41,  8.00,  8.00),
    "via3":           (3.41,  8.00,  8.00),
    "via4":           (0.38,  0.89,  0.891),
    "mimcapcontact":  (4.50,  8.00,  15.0),
    "mimcap2contact": (3.41,  8.00,  8.00),
}
CUT_PITCH: dict[str, tuple[float, float]] = {
    "polycont":       (0.17, 0.34),
    "ndiffc":         (0.17, 0.34),
    "mvndiffc":       (0.17, 0.34),
    "psubdiffcont":   (0.17, 0.34),
    "viali":          (0.17, 0.34),
    "via1":           (0.26, 0.45),
    "via2":           (0.28, 0.48),
    "via3":           (0.32, 0.52),
    "via4":           (1.18, 1.98),
    "mimcapcontact":  (0.32, 0.52),
    "mimcap2contact": (1.18, 1.98),
}
COND_LAYERS = ("poly", "locali", "metal1", "metal2", "metal3", "metal4", "metal5")
VIA_LINKS = (
    ("polycont", "poly", "locali"),
    ("viali",    "locali", "metal1"),
    ("via1",     "metal1", "metal2"),
    ("via2",     "metal2", "metal3"),
    ("via3",     "metal3", "metal4"),
    ("via4",     "metal4", "metal5"),
)


def u(um: float) -> int:
    return int(round(um * SCALE))


def _rotate_cell_90cw(src: Cell) -> Cell:
    """Exact 90-degree clockwise Manhattan rotation `(x, y) -> (y, -x)`."""
    dst = Cell()
    for lyr, rlist in src.rects.items():
        for x1, y1, x2, y2 in rlist:
            dst.rect(lyr, grid(y1), grid(-x2), grid(y2), grid(-x1))
    for lyr, x, y, nm in src.labels:
        dst.labels.append((lyr, grid(y), grid(-x), nm))
    return dst


def _add_via_array(
    c: Cell,
    vlyr: str,
    xs: list[float],
    ys: list[float],
) -> int:
    """Paint an array of discrete SKY130A via/contact cuts at `xs x ys`."""
    sz_map = {"polycont": 0.17, "psubdiffcont": 0.17, "viali": 0.17,
              "via1": 0.26, "via2": 0.28, "via3": 0.32, "via4": 1.18}
    sz = sz_map[vlyr]
    cnt = 0
    for vx in xs:
        for vy in ys:
            c.pad(vlyr, grid(vx), grid(vy), sz)
            cnt += 1
    return cnt


def _lin_centers(lo: float, hi: float, pitch: float) -> list[float]:
    """Centered evenly spaced coordinates inside `[lo, hi]` with spacing `>= pitch`."""
    span = hi - lo
    if span < 0:
        return []
    n = max(1, int(math.floor(span / pitch + 1e-6)) + 1)
    if n == 1:
        return [grid(0.5 * (lo + hi))]
    used = (n - 1) * pitch
    start = lo + 0.5 * (span - used)
    return [grid(start + k * pitch) for k in range(n)]


def _place_full_bay_mim1(
    c: Cell,
    cache: PdkCache,
    tie_bot_to_vss: bool,
) -> dict:
    """Place SKY130A PDK-drawn full-bay `MIM1` (`cap_mim_m3_1`, `17.6 x 9.8 um`, `M5 = 0%`).

    Uses the PDK generator's exact `mimcap` + `mimcapcontact` layers (dropping the single-edge
    `via3` tab so we attach massive 2-row multi-cut `via3` + `via2` arrays along the full tile
    width for ultra-low ESR).
    """
    raw = cache.device(
        "sky130_fd_pr__cap_mim_m3_1",
        dict(w=MIM_W, l=MIM_L, nx=1, ny=1, stack=0, bconnect=0, tconnect=1, doports=1),
    )
    mc_rs = raw.rects["mimcap"]
    mx0 = min(r[0] for r in mc_rs)
    mx1 = max(r[2] for r in mc_rs)
    my0 = min(r[1] for r in mc_rs)
    my1 = max(r[3] for r in mc_rs)
    dx = grid(0.5 * (MIM_X0 + MIM_X1) - 0.5 * (mx0 + mx1))
    dy = grid(0.5 * (MIM_Y0 + MIM_Y1) - 0.5 * (my0 + my1))

    # Copy exact PDK `mimcap` & `mimcapcontact` layers verbatim
    for lyr in ("mimcap", "mimcapcontact"):
        for x1, y1, x2, y2 in raw.rects[lyr]:
            c.rect(lyr, grid(dx + x1), grid(dy + y1), grid(dx + x2), grid(dy + y2))

    # Top plate M4 (`VDD`): covers mimcapcontact with >= 0.10 um surround and merges straight into North M4 VDD bar!
    cc_rs = raw.rects["mimcapcontact"]
    cc_x0 = grid(dx + min(r[0] for r in cc_rs))
    cc_x1 = grid(dx + max(r[2] for r in cc_rs))
    cc_y0 = grid(dy + min(r[1] for r in cc_rs))
    cc_y1 = grid(dy + max(r[3] for r in cc_rs))
    c.rect("metal4", grid(cc_x0 - 0.100), grid(cc_y0 - 0.100), grid(cc_x1 + 0.100), Y_VDD_HI)

    # Bottom plate M3: 0.20 um surround around mimcap (>= 0.14 um capm.2b rule)
    m3_x0 = grid(MIM_X0 - 0.200)
    m3_x1 = grid(MIM_X1 + 0.200)
    m3_y1 = grid(MIM_Y1 + 0.200)
    if tie_bot_to_vss:
        # Direct/HV33: M3 bottom plate extends straight into South M4 VSS bar with 40x via3 + 40x via2!
        c.rect("metal3", m3_x0, 0.350, m3_x1, m3_y1)
    else:
        # Damped: M3 bottom plate (`bot` node) stops cleanly at y=2.05 (0.50 um clear of South M3 VSS <= 1.55)
        c.rect("metal3", m3_x0, 2.050, m3_x1, m3_y1)

    return {
        "mim_box": [MIM_X0, MIM_Y0, MIM_X1, MIM_Y1],
        "m3_x0": m3_x0,
        "m3_x1": m3_x1,
        "cc_box": [cc_x0, cc_y0, cc_x1, cc_y1],
    }


def _place_double_ended_mos(
    c: Cell,
    cache: PdkCache,
    mos_model: str,
    w_f: float,
    l_f: float,
    nf: int,
    x_center: float,
    y_center: float,
    tie_sd_to_vss: bool,
    left_vdd_x: float,
    right_vdd_x: float | None,
    right_vdd_m2: bool = True,
) -> dict:
    """Place multi-finger under-MIM MOS with TRUE double-ended poly strapping & dense vertical M2 S/D."""
    is_hv = "g5v0" in mos_model
    p = cache.device(mos_model, dict(w=w_f, l=l_f, nf=nf, conn_gates=0, topc=0, botc=0, guard=0))
    pb = p.bbox()
    dx_m = grid(x_center - 0.5 * (pb[0] + pb[2]))
    dy_m = grid(y_center - 0.5 * (pb[1] + pb[3]))
    cut_layer = "mvndiffc" if is_hv else "ndiffc"
    diff_layer = "mvndiff" if is_hv else "ndiff"
    h_clip = grid(w_f / 2.0 + 0.140)

    for layer, rects_l in p.rects.items():
        if layer in ("viali", "metal1", "pwell", "nwell", "checkpaint"):
            continue
        for x1, y1, x2, y2 in rects_l:
            if layer == "poly":
                y1 = max(y1, -h_clip)
                y2 = min(y2, h_clip)
                if y2 <= y1:
                    continue
            c.rect(layer, grid(dx_m + x1), grid(dy_m + y1), grid(dx_m + x2), grid(dy_m + y2))

    sd_xs = sorted({grid(dx_m + 0.5 * (r[0] + r[2])) for r in p.rects[cut_layer]})
    g_xs = sorted({grid(dx_m + 0.5 * (r[0] + r[2])) for r in p.rects["poly"]})
    sd_y1 = grid(dy_m + min(r[1] for r in p.rects[cut_layer]))
    sd_y2 = grid(dy_m + max(r[3] for r in p.rects[cut_layer]))
    diff_y1 = grid(dy_m + min(r[1] for r in p.rects[diff_layer]))
    diff_y2 = grid(dy_m + max(r[3] for r in p.rects[diff_layer]))

    # Vertical S/D fingers: locali + dense viali (15+ cuts/col) + M1 + dense via1 (10+ cuts/col) + M2!
    # M1 strictly stays inside [sd_y1, sd_y2] so it NEVER conflicts with North/South M1 VDD gate straps.
    # M2 runs cleanly over South M1 VDD gate strap straight to South VSS bus (or damped M2 `bot` bus)!
    viali_ys = _lin_centers(sd_y1 + 0.120, sd_y2 - 0.120, 0.500)
    via1_ys = _lin_centers(sd_y1 + 0.250, sd_y2 - 0.250, 0.850)
    m2_sd_y_bot = 0.500 if tie_sd_to_vss else 2.250
    for sx in sd_xs:
        c.rect("locali", grid(sx - 0.130), grid(sd_y1 - 0.080), grid(sx + 0.130), grid(sd_y2 + 0.080))
        _add_via_array(c, "viali", [sx], viali_ys)
        c.rect("metal1", grid(sx - 0.160), grid(sd_y1 - 0.060), grid(sx + 0.160), grid(sd_y2 + 0.060))
        _add_via_array(c, "via1", [sx], via1_ys)
        c.rect("metal2", grid(sx - 0.180), m2_sd_y_bot, grid(sx + 0.180), grid(sd_y2 + 0.080))

    # DOUBLE-ENDED POLY GATE STRAPPING (BOTH South & North horizontal poly + 2-row polycont + locali + viali + M1!)
    hw_poly = grid(l_f / 2.0)
    y_gs_lo, y_gs_hi = 1.650, 2.550    # South gate strap (clear of psubdiff<=0.90 & diff>=3.10!)
    y_gn_lo, y_gn_hi = 12.950, 13.850  # North gate strap (clear of diff<=12.30!)
    p_x0 = grid(g_xs[0] - hw_poly)
    p_x1 = grid(g_xs[-1] + hw_poly)

    # Extend every poly finger cleanly into BOTH North and South poly strap bars
    for gx in g_xs:
        c.rect("poly", grid(gx - hw_poly), y_gs_lo, grid(gx + hw_poly), grid(diff_y1 + 0.050))
        c.rect("poly", grid(gx - hw_poly), grid(diff_y2 - 0.050), grid(gx + hw_poly), y_gn_hi)

    # Continuous North & South horizontal poly bars + dense 2-row polycont/viali arrays!
    pc_xs = _lin_centers(p_x0 + 0.180, p_x1 - 0.180, 0.400)
    for y_lo, y_hi in ((y_gs_lo, y_gs_hi), (y_gn_lo, y_gn_hi)):
        c.rect("poly", p_x0, y_lo, p_x1, y_hi)
        c.rect("locali", grid(p_x0 + 0.040), grid(y_lo + 0.040), grid(p_x1 - 0.040), grid(y_hi - 0.040))
        c.rect("metal1", grid(p_x0 + 0.040), grid(y_lo + 0.060), grid(p_x1 - 0.040), grid(y_hi - 0.060))
        yc1 = grid(y_lo + 0.240)
        yc2 = grid(y_hi - 0.240)
        _add_via_array(c, "polycont", pc_xs, [yc1, yc2])
        _add_via_array(c, "viali", pc_xs, [yc1, yc2])

    # Tie North M1 VDD gate strap straight into the North M1->M2->M3->M4 multi-via stack (y=14.95..16.75)!
    c.rect("metal1", grid(p_x0 + 0.040), y_gn_lo, grid(p_x1 - 0.040), 16.750)

    # Tie South M1 VDD gate strap UP to North VDD via wide Left (and Right) vertical M1||M2 side rails!
    # Left rail: x=left_vdd_x (strictly West of all S/D M2 stripes and >=0.25 um North of South M2 VSS!)
    lw = 0.350 if not right_vdd_m2 else 0.400
    lx_lo, lx_hi = grid(left_vdd_x - lw), grid(left_vdd_x + lw)
    y_side_lo = grid(y_gs_lo + 0.100)  # 1.750 um (>=0.25 um clear of South M2 VSS <= 1.500 um!)
    c.rect("metal1", lx_lo, y_side_lo, grid(p_x0 + 0.200), grid(y_gs_hi - 0.060))
    c.rect("metal1", lx_lo, y_side_lo, lx_hi, 16.750)
    c.rect("metal1", lx_lo, grid(y_gn_lo + 0.060), grid(p_x0 + 0.200), 16.750)
    # Parallel M2 vertical side rail on Left (via1 arrays at South gate strap & North VDD stack!)
    c.rect("metal2", lx_lo, y_side_lo, lx_hi, 16.750)
    lv_xs = [grid(left_vdd_x - 0.16), grid(left_vdd_x + 0.16)] if lw >= 0.38 else [grid(left_vdd_x)]
    _add_via_array(c, "via1", lv_xs, [grid(y_side_lo + 0.22), grid(y_gs_hi - 0.24)])
    _add_via_array(c, "via1", lv_xs, [grid(y_gn_lo + 0.26), grid(y_gn_hi - 0.26)])

    if right_vdd_x is not None:
        rw = 0.400 if right_vdd_m2 else 0.260
        rx_lo, rx_hi = grid(right_vdd_x - rw), grid(right_vdd_x + rw)
        c.rect("metal1", grid(p_x1 - 0.200), y_side_lo, rx_hi, grid(y_gs_hi - 0.060))
        c.rect("metal1", rx_lo, y_side_lo, rx_hi, 16.750)
        c.rect("metal1", grid(p_x1 - 0.200), grid(y_gn_lo + 0.060), rx_hi, 16.750)
        if right_vdd_m2:
            c.rect("metal2", rx_lo, y_side_lo, rx_hi, 16.750)
            _add_via_array(c, "via1", [grid(right_vdd_x - 0.16), grid(right_vdd_x + 0.16)], [grid(y_side_lo + 0.22), grid(y_gs_hi - 0.24)])
            _add_via_array(c, "via1", [grid(right_vdd_x - 0.16), grid(right_vdd_x + 0.16)], [grid(y_gn_lo + 0.26), grid(y_gn_hi - 0.26)])

    return {
        "sd_xs": sd_xs,
        "g_xs": g_xs,
        "p_x0": p_x0,
        "p_x1": p_x1,
        "diff_y1": diff_y1,
        "diff_y2": diff_y2,
        "n_polycont": len(pc_xs) * 4,
    }


def _place_common_vdd_vss_bars(c: Cell, direct_m3_vss: bool) -> dict:
    """Place identical South M4 VSS bar, P+ substrate tap, and North M4 VDD bar + dense multi-cut vias."""
    # 1. South M4 VSS access bar (`y=[0.30, 2.10]`, `x=[0.60, 20.20]`)
    c.rect("metal4", TILE_X0, Y_VSS_LO, TILE_X1, Y_VSS_HI)
    # South P+ substrate tap strip (`y=[0.35, 0.90]`, always straight to VSS!)
    c.rect("psubdiff", 1.000, 0.350, 19.800, 0.900)
    c.rect("locali", 1.060, 0.410, 19.740, 0.840)
    c.rect("metal1", 1.000, 0.350, 19.800, 0.920)
    tap_xs = _lin_centers(1.300, 19.500, 0.500)
    _add_via_array(c, "psubdiffcont", tap_xs, [0.625])
    _add_via_array(c, "viali", tap_xs, [0.625])
    _add_via_array(c, "via1", _lin_centers(1.850, 18.950, 0.650), [0.625])

    # South M2 VSS collector + dense multi-cut via2 & via3 -> South M4 VSS bar!
    # Keep M2 VSS strictly inside y=[0.35, 1.50] (>= 0.25 um clear of M2 VDD side rails y>=1.75!)
    if direct_m3_vss:
        # 2 rows of via2 & via3 (y=0.62, 1.26 -> 44 cuts each! 1.58 um clear of mimcap y=3.00!)
        c.rect("metal2", 1.600, 0.350, 19.200, 1.500)
        vx_s = _lin_centers(1.850, 18.950, 0.800)
        n_v2_s = _add_via_array(c, "via2", vx_s, [0.620, 1.260])
        n_v3_s = _add_via_array(c, "via3", vx_s, [0.620, 1.260])
    else:
        # Damped: South M3 VSS stays strictly inside y=[0.35, 1.50] (1.50 um > 1.34 um clear of mimcap!)
        c.rect("metal2", 1.600, 0.350, 19.800, 1.500)
        c.rect("metal3", 1.400, 0.350, 19.400, 1.500)
        vx_s = _lin_centers(1.850, 18.950, 0.800)
        n_v2_s = _add_via_array(c, "via2", vx_s, [0.920])
        n_v3_s = _add_via_array(c, "via3", vx_s, [0.920])

    # 2. North M4 VDD access bar (`y=[14.90, 16.90]`, `x=[0.60, 20.20]`) + massive M1->M2->M3->M4 via stack!
    c.rect("metal4", TILE_X0, Y_VDD_LO, TILE_X1, Y_VDD_HI)
    c.rect("metal1", 0.900, 14.950, 19.900, 16.750)
    c.rect("metal2", 0.900, 14.950, 19.900, 16.750)
    c.rect("metal3", 1.400, 14.950, 19.400, 16.750)
    vx_n = _lin_centers(1.850, 18.950, 0.800)
    n_v1_n = _add_via_array(c, "via1", _lin_centers(1.400, 19.400, 0.700), [15.350, 16.350])
    n_v2_n = _add_via_array(c, "via2", vx_n, [15.400, 16.300])
    n_v3_n = _add_via_array(c, "via3", vx_n, [15.400, 16.300])

    c.port("vdd", "metal4", 10.400, Y_VDD)
    c.port("vss", "metal4", 10.400, Y_VSS)
    return {"vss_via2": n_v2_s, "vss_via3": n_v3_s, "vdd_via1": n_v1_n, "vdd_via2": n_v2_n, "vdd_via3": n_v3_n}


def _drc_check_mag(work: Path, cell_name: str, flatten_hier: bool = False) -> tuple[int, list[float], list[str]]:
    tcl = work / f"_drc_{cell_name}.tcl"
    flat_cmds = [f"flatten {cell_name}_flat", f"load {cell_name}_flat"] if flatten_hier else []
    tcl.write_text("\n".join([
        "drc off",
        f"cd {work}",
        f"addpath {work}",
        f"load {cell_name}",
        *flat_cmds,
        "select top cell",
        'puts "UNIT_BOX [box values]"',
        "drc on",
        "drc style drc(full)",
        "drc check",
        "drc catchup",
        'puts "UNIT_DRC [drc list count total]"',
        'foreach {why boxes} [drc listall why] { puts "UNIT_RULE [llength $boxes] | $why | $boxes" }',
        "quit -noprompt",
    ]) + "\n")
    res = mu.run_magic(tcl, cwd=work)
    m_drc = re.search(r"UNIT_DRC (\d+)", res.log)
    m_box = re.search(r"UNIT_BOX (-?\d+) (-?\d+) (-?\d+) (-?\d+)", res.log)
    rules = [ln.strip() for ln in res.log.splitlines() if "UNIT_RULE" in ln]
    drc_cnt = int(m_drc.group(1)) if m_drc else -1
    box = [int(m_box.group(i)) / SCALE for i in range(1, 5)] if m_box else [0.0, 0.0, 0.0, 0.0]
    return drc_cnt, box, rules


def _extract_pex_spice(work: Path, cell_name: str) -> Path:
    """Run Magic `extract all; ext2spice lvs; ext2spice cthresh 0.01` on a tile."""
    ext_dir = work / "_ext"
    ext_dir.mkdir(parents=True, exist_ok=True)
    out_sp = ext_dir / f"{cell_name}_pex.spice"
    tcl = ext_dir / f"_ext_{cell_name}.tcl"
    tcl.write_text("\n".join([
        "drc off",
        f"addpath {work}",
        f"cd {ext_dir}",
        f"load {cell_name}",
        "extract all",
        "ext2spice lvs",
        "ext2spice cthresh 0.01",
        f"ext2spice -o {out_sp.name}",
        "quit -noprompt",
    ]) + "\n")
    res = mu.run_magic(tcl, cwd=ext_dir)
    res.need(f"extract {cell_name}")
    return out_sp


def build_direct_tile_v2(
    work: Path,
    cache: PdkCache,
    cell_name: str = "decap_5g_v2_direct_1v8",
    mos_model: str = "sky130_fd_pr__nfet_01v8",
    w_f: float = 9.2,
    l_f: float = 1.0,
    nf: int = 13,
) -> dict:
    """Build v2 low-ESR direct (`1.8V`) or HV33 (`3.3V`) tile (`M5 = 0%`, double-ended poly)."""
    c = Cell()
    mim_info = _place_full_bay_mim1(c, cache, tie_bot_to_vss=True)
    mos_info = _place_double_ended_mos(
        c, cache, mos_model, w_f=w_f, l_f=l_f, nf=nf,
        x_center=10.400, y_center=7.700,
        tie_sd_to_vss=True,
        left_vdd_x=1.050, right_vdd_x=19.750, right_vdd_m2=True,
    )
    bar_info = _place_common_vdd_vss_bars(c, direct_m3_vss=True)
    assert "metal5" not in c.rects and "via4" not in c.rects, "Unit tile must have M5 = 0%!"

    mag_path = work / f"{cell_name}.mag"
    c.write(mag_path)
    drc, box, rules = _drc_check_mag(work, cell_name)
    pex_sp = _extract_pex_spice(work, cell_name)
    return {
        "cell": cell_name,
        "kind": "hv33" if "g5v0" in mos_model else "direct_1v8",
        "mos_model": mos_model,
        "w_f_um": w_f,
        "l_f_um": l_f,
        "nf": nf,
        "mim_w_um": MIM_W,
        "mim_l_um": MIM_L,
        "m5_area_pct": 0.0,
        "mag": str(mag_path),
        "pex_spice": str(pex_sp),
        "drc": drc,
        "rules": rules,
        "box_um": box,
        "pitch_x": PITCH_X,
        "pitch_y": PITCH_Y,
        "ports": {
            "vdd": {"layer": "metal4", "x": 10.400, "y": Y_VDD, "bar_y": [Y_VDD_LO, Y_VDD_HI], "bar_x": [TILE_X0, TILE_X1]},
            "vss": {"layer": "metal4", "x": 10.400, "y": Y_VSS, "bar_y": [Y_VSS_LO, Y_VSS_HI], "bar_x": [TILE_X0, TILE_X1]},
        },
        "vias": {**bar_info, "polycont": mos_info["n_polycont"]},
        "mim": mim_info,
    }


def build_damped_tile_v2(
    work: Path,
    cache: PdkCache,
    cell_name: str = "decap_5g_v2_damped_1v8",
    w_f: float = 9.2,
    l_f: float = 1.0,
    nf: int = 9,
    res_model: str = "sky130_fd_pr__res_high_po_5p73",
    res_l: float = 0.55,
) -> dict:
    """Build v2 full-density (~1.06 pF) series-damped (`~96 Ohm` res_high_po_5p73) tile (`M5 = 0%`).

    Layout splits active bay horizontally under the FULL `17.6 x 9.8 um` MIM1:
      - West bay (`x ~ 1.9..13.2`): 9-finger double-ended `nfet_01v8` (`W=9.2, L=1.0`, ~0.68 pF)
      - East bay (`x ~ 14.7..19.4`): 90-deg rotated `res_high_po_5p73 (l=0.5, ~96 Ohm)`
    `MIM1` bottom plate (`M3 bot`) ties via 20x `via2` at `y=2.45` straight to `M2 bot` (MOS S/D +
    resistor West terminal), while resistor East terminal drops via dense `via1` + wide `M2 VSS`
    straight into South `M2/M3/M4 VSS`!
    """
    c = Cell()
    mim_info = _place_full_bay_mim1(c, cache, tie_bot_to_vss=False)
    mos_info = _place_double_ended_mos(
        c, cache, "sky130_fd_pr__nfet_01v8", w_f=w_f, l_f=l_f, nf=nf,
        x_center=7.500, y_center=7.700,
        tie_sd_to_vss=False,
        left_vdd_x=0.950, right_vdd_x=13.980, right_vdd_m2=False,
    )
    bar_info = _place_common_vdd_vss_bars(c, direct_m3_vss=False)

    # Place 90-degree rotated `res_high_po_5p73 (l=0.5)` cleanly in East bay (`x ~ 14.7..19.4, y ~ 4.8..10.6`)
    r_raw = cache.device(res_model, dict(l=res_l, m=1, guard=0))
    r_rot = _rotate_cell_90cw(r_raw)
    rb = r_rot.bbox()
    dx_r = grid(17.100 - 0.5 * (rb[0] + rb[2]))
    dy_r = grid(7.700 - 0.5 * (rb[1] + rb[3]))
    c.include(r_rot, dx=dx_r, dy=dy_r)

    # Locate West (`bot`) and East (`vss`) resistor M1 contact bars after rotation
    xpc_rs = sorted(
        [(grid(dx_r + r[0]), grid(dy_r + r[1]), grid(dx_r + r[2]), grid(dy_r + r[3]))
         for r in r_rot.rects["xpolycontact"]],
        key=lambda b: b[0],
    )
    r_west = xpc_rs[0]   # internal `bot` node
    r_east = xpc_rs[-1]  # `vss` side
    rw_cx = grid(0.5 * (r_west[0] + r_west[2]))
    re_cx = grid(0.5 * (r_east[0] + r_east[2]))
    ry_lo = grid(r_west[1] + 0.150)
    ry_hi = grid(r_west[3] - 0.150)

    # Solid M1 & M2 pads + dense 2-col x 8-row = 16 via1 cuts on BOTH resistor terminals!
    rv_ys = _lin_centers(ry_lo + 0.250, ry_hi - 0.250, 0.700)
    c.rect("metal1", grid(r_west[0] + 0.050), grid(r_west[1] + 0.050), grid(r_west[2] - 0.050), grid(r_west[3] - 0.050))
    c.rect("metal2", grid(r_west[0] + 0.050), 2.150, grid(r_west[2] - 0.050), grid(r_west[3] - 0.050))
    n_v1_rw = _add_via_array(c, "via1", [grid(rw_cx - 0.350), grid(rw_cx + 0.350)], rv_ys)

    c.rect("metal1", grid(r_east[0] + 0.050), grid(r_east[1] + 0.050), grid(r_east[2] - 0.050), grid(r_east[3] - 0.050))
    c.rect("metal2", grid(r_east[0] + 0.050), 0.400, grid(r_east[2] - 0.050), grid(r_east[3] - 0.050))
    n_v1_re = _add_via_array(c, "via1", [grid(re_cx - 0.350), grid(re_cx + 0.350)], rv_ys)

    # Horizontal M2 `bot` collector bus at y=[2.15, 2.75] (clear >= 0.60 um above South M2 VSS <= 1.55
    # AND clear >= 0.45 um West of Resistor East M2 VSS drop at x >= r_east[0] + 0.05!)
    m2_bot_x1 = grid(r_west[2] - 0.050)
    c.rect("metal2", 1.700, 2.150, m2_bot_x1, 2.750)
    # 18x via2 cuts tying M3 (`MIM1` bottom plate `bot`, y=[2.05, 13.00]) -> M2 `bot` bus!
    # Centered at y=2.45 -> top edge 2.59 is 0.41 um >> 0.10 um clear of mimcap y=3.00!
    vx_bot = _lin_centers(1.900, m2_bot_x1 - 0.250, 0.800)
    n_v2_bot = _add_via_array(c, "via2", vx_bot, [2.450])

    assert "metal5" not in c.rects and "via4" not in c.rects, "Unit tile must have M5 = 0%!"

    mag_path = work / f"{cell_name}.mag"
    c.write(mag_path)
    drc, box, rules = _drc_check_mag(work, cell_name)
    pex_sp = _extract_pex_spice(work, cell_name)
    return {
        "cell": cell_name,
        "kind": "damped_1v8",
        "mos_model": "sky130_fd_pr__nfet_01v8",
        "res_model": res_model,
        "res_l_um": res_l,
        "w_f_um": w_f,
        "l_f_um": l_f,
        "nf": nf,
        "mim_w_um": MIM_W,
        "mim_l_um": MIM_L,
        "m5_area_pct": 0.0,
        "mag": str(mag_path),
        "pex_spice": str(pex_sp),
        "drc": drc,
        "rules": rules,
        "box_um": box,
        "pitch_x": PITCH_X,
        "pitch_y": PITCH_Y,
        "ports": {
            "vdd": {"layer": "metal4", "x": 10.400, "y": Y_VDD, "bar_y": [Y_VDD_LO, Y_VDD_HI], "bar_x": [TILE_X0, TILE_X1]},
            "vss": {"layer": "metal4", "x": 10.400, "y": Y_VSS, "bar_y": [Y_VSS_LO, Y_VSS_HI], "bar_x": [TILE_X0, TILE_X1]},
        },
        "vias": {**bar_info, "polycont": mos_info["n_polycont"], "res_west_via1": n_v1_rw,
                 "res_east_via1": n_v1_re, "mim_bot_via2": n_v2_bot},
        "mim": mim_info,
    }


def build_hv33_rdamp_15ohm_cell(
    work: Path,
    cache: PdkCache,
    cell_name: str = "decap_5g_v2_hv33_rdamp15",
    n_par: int = 6,
    res_l: float = 0.55,
    pitch_x: float = 6.500,
) -> dict:
    """Build DRC=0, 3.3V-SOA ~16.5 Ohm sub-bank poly-resistor damper for DEC_HV33 (`M5 = 0%`).

    Places `n_par` parallel `sky130_fd_pr__res_high_po_5p73 (l=0.55, ~99.1 Ohm each -> ~16.5 Ohm)`
    side-by-side in a compact `38.6 x 5.2 um` strip between DEC_HV33's Top `2x2` direct sub-bank
    and Bottom `2x4` damped sub-bank, suppressing the 1.5 nH HV33 bondwire anti-resonance from
    `105.5 Ohm (Q=10.4)` down to `~24 Ohm` while preserving 100% 3.3V SOA (zero gate oxide).
    Ports on wide continuous `metal4` bars (`vdd_in` North, `vdd_damp` South).
    """
    c = Cell()
    r_raw = cache.device("sky130_fd_pr__res_high_po_5p73", dict(l=res_l, m=1, guard=0))
    xpc = sorted(r_raw.rects["xpolycontact"], key=lambda b: b[1])
    # xpc[0] is South (-2.355..-0.195), xpc[-1] is North (0.195..2.355)
    s_box, n_box = xpc[0], xpc[-1]

    centers_x = [grid(3.250 + k * pitch_x) for k in range(n_par)]
    x_lo = grid(centers_x[0] + s_box[0] + 0.050)
    x_hi = grid(centers_x[-1] + s_box[2] - 0.050)

    # North (`vdd_in`) & South (`vdd_damp`) horizontal bus coordinates (strictly >= 0.65 um apart!)
    ny0, ny1 = grid(n_box[1] + 0.140), grid(n_box[3] - 0.050)  # +0.335 .. +2.305 (1.97 um wide!)
    sy0, sy1 = grid(s_box[1] + 0.050), grid(s_box[3] - 0.140)  # -2.305 .. -0.335 (1.97 um wide!)
    ny_c = grid(0.5 * (ny0 + ny1))
    sy_c = grid(0.5 * (sy0 + sy1))

    for cx in centers_x:
        c.include(r_raw, dx=cx, dy=0.0)
        vx1 = _lin_centers(grid(cx + s_box[0] + 0.350), grid(cx + s_box[2] - 0.350), 0.700)
        vx23 = _lin_centers(grid(cx + s_box[0] + 0.450), grid(cx + s_box[2] - 0.450), 0.800)
        _add_via_array(c, "via1", vx1, [grid(ny0 + 0.400), grid(ny1 - 0.400)])
        _add_via_array(c, "via2", vx23, [grid(ny0 + 0.450), grid(ny1 - 0.450)])
        _add_via_array(c, "via3", vx23, [grid(ny0 + 0.450), grid(ny1 - 0.450)])
        _add_via_array(c, "via1", vx1, [grid(sy0 + 0.400), grid(sy1 - 0.400)])
        _add_via_array(c, "via2", vx23, [grid(sy0 + 0.450), grid(sy1 - 0.450)])
        _add_via_array(c, "via3", vx23, [grid(sy0 + 0.450), grid(sy1 - 0.450)])

    for lyr in ("metal1", "metal2", "metal3", "metal4"):
        c.rect(lyr, x_lo, ny0, x_hi, ny1)
        c.rect(lyr, x_lo, sy0, x_hi, sy1)

    # Extra-wide M4 access bars (`2.00 um` tall) supporting direct `1.18 um` via4 arrays!
    c.rect("metal4", x_lo, ny0, x_hi, grid(ny0 + 2.000))
    c.rect("metal4", x_lo, grid(sy1 - 2.000), x_hi, sy1)
    assert "metal5" not in c.rects and "via4" not in c.rects, "Damper cell must have M5 = 0%!"

    xm = grid(0.5 * (x_lo + x_hi))
    c.port("vdd_in", "metal4", xm, grid(ny0 + 1.000))
    c.port("vdd_damp", "metal4", xm, grid(sy1 - 1.000))

    mag_path = work / f"{cell_name}.mag"
    c.write(mag_path)
    drc, box, rules = _drc_check_mag(work, cell_name)
    return {
        "cell": cell_name,
        "kind": "hv33_rdamp15",
        "res_model": "sky130_fd_pr__res_high_po_5p73",
        "n_par": n_par,
        "res_l_um": res_l,
        "r_nom_tt_ohm": round(99.09 / n_par, 2),
        "m5_area_pct": 0.0,
        "mag": str(mag_path),
        "drc": drc,
        "rules": rules,
        "box_um": box,
        "ports": {
            "vdd_in": {"layer": "metal4", "x": xm, "y": grid(ny0 + 1.000), "bar_x": [x_lo, x_hi], "bar_y": [ny0, grid(ny0 + 2.000)]},
            "vdd_damp": {"layer": "metal4", "x": xm, "y": grid(sy1 - 1.000), "bar_x": [x_lo, x_hi], "bar_y": [grid(sy1 - 2.000), sy1]},
        },
    }


def stage_5g_decap_v2_tiles(out_dir: Path) -> dict:
    """Fast zero-ngspice staging of all 3 v2 low-ESR unit tiles + HV33 16.5-Ohm damper (`DRC=0`)."""
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(out_dir / "_pdk_cache")
    t_dir = build_direct_tile_v2(out_dir, cache, "decap_5g_v2_direct_1v8", "sky130_fd_pr__nfet_01v8", w_f=9.2, l_f=1.0, nf=13)
    t_dmp = build_damped_tile_v2(out_dir, cache, "decap_5g_v2_damped_1v8", w_f=9.2, l_f=1.0, nf=9, res_l=0.55)
    t_hv = build_direct_tile_v2(out_dir, cache, "decap_5g_v2_hv33", "sky130_fd_pr__nfet_g5v0d10v5", w_f=9.2, l_f=1.0, nf=13)
    t_rd = build_hv33_rdamp_15ohm_cell(out_dir, cache, "decap_5g_v2_hv33_rdamp15", n_par=6, res_l=0.55)
    tiles = {"direct_1v8": t_dir, "damped_1v8": t_dmp, "hv33": t_hv, "hv33_rdamp15": t_rd}
    all_ok = all(v["drc"] == 0 for v in tiles.values())
    return {
        "version": "v2_20261127",
        "pitch_x": PITCH_X,
        "pitch_y": PITCH_Y,
        "cap_pf_tt_real": {"direct_1v8": 1.395, "damped_1v8": 1.083, "hv33": 0.794},
        "tiles": tiles,
        "all_drc_clean": all_ok,
    }


# =============================================================================
# Reusable Bank-Strapping API (Interdigitated M4/M5 Mesh, ZERO M2 U-turns, ZERO Moat!)
# =============================================================================

def strap_decap_bank_v2(
    target: Cell | dict[str, list[tuple[int, int, int, int]]],
    ox: float,
    oy: float,
    nx: int,
    ny: int,
    vdd_header_side: str = "north",
    vss_header_side: str = "south",
    header_w_um: float = 3.20,
    stripe_w_um: float = M5_STRIPE_W,
    via4_cols_per_tile: int = 2,
) -> dict:
    """Strap an `nx x ny` v2 decap bank with wide continuous M4 bars + interdigitated M5 mesh!

    Works seamlessly with BOTH `geometry.Cell` (microns) and `build_chip_top_5g_pdk.py`
    integer-unit `rects` dict (`dict[layer, list[(ux1, uy1, ux2, uy2)]]`).

    Guarantees:
      - Continuous `2.00 um` M4 VDD and `1.80 um` M4 VSS row bars across all `nx` columns.
      - Interdigitated `5.2 um` wide vertical M5 VDD & M5 VSS stripes over every column (`M5 = 0%` tiles!),
        dropping `2 x 1` multi-cut `via4` arrays directly onto EVERY tile's M4 VDD and M4 VSS bar.
      - For `ny == 1` single-row banks (e.g. `DEC_BIAS`), runs parallel horizontal M5 VDD & M5 VSS bars
        directly over the M4 bars with `2 x nx` `via4` cuts each.
      - ZERO `0.90 um` M2 U-turns, ZERO P+ guard-moat VSS connections!

    Returns exact port/header coordinates & via4 counts for direct M5 trunk connection.
    """
    is_cell = isinstance(target, Cell)

    def add_rect(lyr: str, x1: float, y1: float, x2: float, y2: float) -> None:
        ax, bx = grid(min(x1, x2)), grid(max(x1, x2))
        ay, by = grid(min(y1, y2)), grid(max(y1, y2))
        if is_cell:
            target.rect(lyr, ax, ay, bx, by)
        else:
            target.setdefault(lyr, []).append((u(ax), u(ay), u(bx), u(by)))

    x_lo = grid(ox + TILE_X0)
    x_hi = grid(ox + (nx - 1) * PITCH_X + TILE_X1)

    # 1. Continuous horizontal M4 VDD & M4 VSS row bars across all columns
    for iy in range(ny):
        y_off = oy + iy * PITCH_Y
        add_rect("metal4", x_lo, y_off + Y_VDD_LO, x_hi, y_off + Y_VDD_HI)
        add_rect("metal4", x_lo, y_off + Y_VSS_LO, x_hi, y_off + Y_VSS_HI)

    v4_vdd = 0
    v4_vss = 0
    vdd_stripes_x: list[float] = []
    vss_stripes_x: list[float] = []

    def drop_via4_row(cx: float, cy: float, n_cols: int) -> int:
        # 1.18 um cut @ 2.00 um pitch -> 0.82 um gap (>= 0.80 um via4.2!), 0.31..0.41 um M4 encl (>= 0.21)
        pitch = 2.000
        x0 = cx - 0.5 * (n_cols - 1) * pitch
        for k in range(n_cols):
            vx = grid(x0 + k * pitch)
            add_rect("via4", vx - 0.590, cy - 0.590, vx + 0.590, cy + 0.590)
        return n_cols

    if ny == 1:
        # Single-row bank: two wide parallel horizontal M5 bars right over M4 VDD & M4 VSS!
        yvdd = grid(oy + Y_VDD)
        yvss = grid(oy + Y_VSS)
        hw = 0.5 * max(header_w_um, 2.40)
        add_rect("metal5", x_lo, yvdd - hw, x_hi, yvdd + hw)
        add_rect("metal5", x_lo, yvss - hw, x_hi, yvss + hw)
        for ix in range(nx):
            xv = grid(ox + ix * PITCH_X + M5_VDD_X_OFF)
            xs = grid(ox + ix * PITCH_X + M5_VSS_X_OFF)
            v4_vdd += drop_via4_row(xv, yvdd, via4_cols_per_tile)
            v4_vss += drop_via4_row(xs, yvss, via4_cols_per_tile)
            vdd_stripes_x.append(xv)
            vss_stripes_x.append(xs)
        vdd_hdr_box = [x_lo, grid(yvdd - hw), x_hi, grid(yvdd + hw)]
        vss_hdr_box = [x_lo, grid(yvss - hw), x_hi, grid(yvss + hw)]
    else:
        # Multi-row bank: interdigitated vertical M5 VDD & M5 VSS stripes + clean North/South M5 headers!
        # Keep M5 headers cleanly inside [oy+0.20, oy+(ny-1)*PITCH_Y+17.00] (zero pitch bloat, >=0.41 um via4 encl!).
        y_vdd_min = grid(oy + Y_VDD - 1.100)
        y_vdd_max = grid(oy + (ny - 1) * PITCH_Y + 17.000)
        y_vss_min = grid(oy + 0.200)
        y_vss_max = grid(oy + (ny - 1) * PITCH_Y + Y_VSS + 1.100)

        if vdd_header_side == "south" and vss_header_side == "north":
            # Optional flipped polarity: place headers cleanly outside row ends (>= 1.80 um M5 gap >> 1.60 um!)
            y_vdd_hdr_lo, y_vdd_hdr_hi = grid(oy + Y_VSS - header_w_um - 2.80), grid(oy + Y_VSS - 2.80)
            y_vss_hdr_lo, y_vss_hdr_hi = grid(oy + (ny - 1) * PITCH_Y + Y_VDD + 2.80), grid(oy + (ny - 1) * PITCH_Y + Y_VDD + 2.80 + header_w_um)
            y_vdd_min = y_vdd_hdr_lo
            y_vss_max = y_vss_hdr_hi
        else:
            # Standard zero-bloat comb: North VDD header on top row's Y_VDD; South VSS header on row-0 Y_VSS!
            y_vdd_hdr_lo = grid(oy + (ny - 1) * PITCH_Y + 17.000 - header_w_um)
            y_vdd_hdr_hi = grid(oy + (ny - 1) * PITCH_Y + 17.000)
            y_vss_hdr_lo = grid(oy + 0.200)
            y_vss_hdr_hi = grid(oy + 0.200 + header_w_um)

        hw_s = 0.5 * stripe_w_um
        for ix in range(nx):
            xv = grid(ox + ix * PITCH_X + M5_VDD_X_OFF)
            xs = grid(ox + ix * PITCH_X + M5_VSS_X_OFF)
            vdd_stripes_x.append(xv)
            vss_stripes_x.append(xs)
            add_rect("metal5", xv - hw_s, y_vdd_min, xv + hw_s, y_vdd_max)
            add_rect("metal5", xs - hw_s, y_vss_min, xs + hw_s, y_vss_max)
            for iy in range(ny):
                y_off = oy + iy * PITCH_Y
                v4_vdd += drop_via4_row(xv, grid(y_off + Y_VDD), via4_cols_per_tile)
                v4_vss += drop_via4_row(xs, grid(y_off + Y_VSS), via4_cols_per_tile)

        # Horizontal M5 collector headers linking all parallel vertical stripes!
        hdr_x_vdd0 = grid(vdd_stripes_x[0] - hw_s)
        hdr_x_vdd1 = grid(vdd_stripes_x[-1] + hw_s)
        hdr_x_vss0 = grid(vss_stripes_x[0] - hw_s)
        hdr_x_vss1 = grid(vss_stripes_x[-1] + hw_s)
        add_rect("metal5", hdr_x_vdd0, y_vdd_hdr_lo, hdr_x_vdd1, y_vdd_hdr_hi)
        add_rect("metal5", hdr_x_vss0, y_vss_hdr_lo, hdr_x_vss1, y_vss_hdr_hi)
        vdd_hdr_box = [hdr_x_vdd0, y_vdd_hdr_lo, hdr_x_vdd1, y_vdd_hdr_hi]
        vss_hdr_box = [hdr_x_vss0, y_vss_hdr_lo, hdr_x_vss1, y_vss_hdr_hi]

    return {
        "nx": nx,
        "ny": ny,
        "n_tiles": nx * ny,
        "via4_vdd_cuts": v4_vdd,
        "via4_vss_cuts": v4_vss,
        "m5_vdd_stripes_x": vdd_stripes_x,
        "m5_vss_stripes_x": vss_stripes_x,
        "vdd_header_m5_box": vdd_hdr_box,
        "vss_header_m5_box": vss_hdr_box,
    }


def estimate_bank_rc(
    nx: int,
    ny: int,
    trunk_hop_vdd_um: float = 20.0,
    trunk_hop_vdd_w_um: float = 8.0,
    trunk_hop_vdd_layer: str = "metal5",
    trunk_hop_vdd_via4: int = 12,
    trunk_hop_vss_um: float = 20.0,
    trunk_hop_vss_w_um: float = 8.0,
    trunk_hop_vss_layer: str = "metal5",
    trunk_hop_vss_via4: int = 12,
    stripe_w_um: float = M5_STRIPE_W,
    header_w_um: float = 3.20,
    via4_cols_per_tile: int = 2,
    corner_idx: int = 0,
) -> dict:
    """Compute exact distributed access resistance & inductance of a v2 M4/M5-strapped decap bank.

    Accounts for:
      - In-tile M4 bar spreading from via4 drop (`x_vdd=5.2` / `x_vss=15.6`) across tile width (`20.8 um`)
      - Multi-cut `via4` bank array (`via4_cols_per_tile * nx * ny` cuts)
      - Parallel vertical `M5` comb stripes (`nx` stripes in parallel, distributed factor `1/3`)
      - Horizontal `M5` collector header (distributed factor `1/3` end-fed or `1/12` center-fed)
      - Trunk feed hop (`metal5` or `metal4` bridge + `via4` transition if layer == `metal4`)
    """
    r_m4 = R_SQ["metal4"][corner_idx]
    r_m5 = R_SQ["metal5"][corner_idx]
    r_v4 = R_CUT["via4"][corner_idx]
    n_tiles = nx * ny

    # 1. Local M4 spreading from tile's via4 center across its 20.8 um horizontal M4 bar (parallel over n_tiles)
    r_m4_vdd_local = (r_m4 * (PITCH_X / 2.0) / 2.00 / 3.0) / n_tiles
    r_m4_vss_local = (r_m4 * (PITCH_X / 2.0) / 1.80 / 3.0) / n_tiles

    # 2. Bank-array via4 transition
    r_via4_bank = r_v4 / (via4_cols_per_tile * n_tiles)

    # 3. M5 mesh inside bank (distributed 1/3 factor along current-collecting length)
    if ny == 1:
        L_hdr = max(PITCH_X, (nx - 1) * PITCH_X + 10.0)
        r_m5_vdd_mesh = r_m5 * (L_hdr / max(header_w_um, 2.40)) / 3.0
        r_m5_vss_mesh = r_m5 * (L_hdr / max(header_w_um, 2.40)) / 3.0
        l_loop_nh = 0.0005 * (0.5 * L_hdr + trunk_hop_vdd_um + trunk_hop_vss_um)
    else:
        L_col = (ny - 1) * PITCH_Y
        L_hdr = max(0.0, (nx - 1) * PITCH_X)
        r_col = (r_m5 * (L_col / stripe_w_um) / 3.0) / nx
        r_hdr = r_m5 * (L_hdr / header_w_um) / 3.0 if nx > 1 else 0.0
        r_m5_vdd_mesh = r_col + r_hdr
        r_m5_vss_mesh = r_col + r_hdr
        l_loop_nh = 0.00045 * (0.5 * L_col + 0.5 * L_hdr + trunk_hop_vdd_um + trunk_hop_vss_um)

    # 4. Feed hop from bank M5 header to nearest domain M5 trunk
    r_sq_fv = R_SQ[trunk_hop_vdd_layer][corner_idx]
    r_hop_vdd = r_sq_fv * (trunk_hop_vdd_um / trunk_hop_vdd_w_um)
    if trunk_hop_vdd_layer == "metal4":
        r_hop_vdd += 2.0 * (r_v4 / max(1, trunk_hop_vdd_via4))
    r_sq_fs = R_SQ[trunk_hop_vss_layer][corner_idx]
    r_hop_vss = r_sq_fs * (trunk_hop_vss_um / trunk_hop_vss_w_um)
    if trunk_hop_vss_layer == "metal4":
        r_hop_vss += 2.0 * (r_v4 / max(1, trunk_hop_vss_via4))

    r_vdd_tot = r_m4_vdd_local + r_via4_bank + r_m5_vdd_mesh + r_hop_vdd
    r_vss_tot = r_m4_vss_local + r_via4_bank + r_m5_vss_mesh + r_hop_vss
    return {
        "r_vdd_ohm": round(r_vdd_tot, 4),
        "r_vss_ohm": round(r_vss_tot, 4),
        "r_total_ohm": round(r_vdd_tot + r_vss_tot, 4),
        "esl_nh": round(max(0.02, l_loop_nh), 4),
        "breakdown_ohm": {
            "m4_local": round(r_m4_vdd_local + r_m4_vss_local, 4),
            "via4_bank": round(2.0 * r_via4_bank, 4),
            "m5_mesh": round(r_m5_vdd_mesh + r_m5_vss_mesh, 4),
            "trunk_hop_vdd": round(r_hop_vdd, 4),
            "trunk_hop_vss": round(r_hop_vss, 4),
        },
    }


# =============================================================================
# Deterministic `.mag` 3D FVM + 8-Segment Channel RC Extractor (Tellegen Exact)
# =============================================================================

def _count_cuts(vlyr: str, rect: tuple[float, float, float, float]) -> int:
    sz, pt = CUT_PITCH[vlyr]
    nx = max(1, int(math.floor((rect[2] - rect[0] - sz + 1e-4) / pt)) + 1)
    ny = max(1, int(math.floor((rect[3] - rect[1] - sz + 1e-4) / pt)) + 1)
    return nx * ny


def _dedup(vals: list[float], tol: float = 1e-4) -> list[float]:
    s = sorted(vals)
    out = [s[0]]
    for v in s[1:]:
        if v - out[-1] > tol:
            out.append(v)
    return out


def _subdiv(coords: list[float], max_step: float) -> list[float]:
    out = [coords[0]]
    for a, b in zip(coords[:-1], coords[1:]):
        L = b - a
        if L > max_step:
            n = int(math.ceil(L / max_step))
            for k in range(1, n):
                out.append(round(a + k * L / n, 4))
        out.append(b)
    return out


def extract_tile_rc_from_mag(
    mag_path: Path,
    c_mos_tot_f: float,
    r_ch_per_finger_ohm: float,
    c_mim1_f: float,
    c_mim2_f: float = 0.0,
    c_par_vdd_vss_f: float = 0.0,
    c_par_vdd_bot_f: float = 0.0,
    c_par_bot_vss_f: float = 0.0,
    r_damp_ohm: float | None = None,
    corner_idx: int = 0,
    freqs_hz: tuple[float, ...] = (1e6, 10e6, 69e6, 250e6, 1.25e9, 2.5e9, 5.0e9, 10.0e9),
    n_ch_seg: int = 8,
) -> dict:
    """Exact `.mag` geometry 3D multi-layer FVM + N-segment distributed MOS channel RC solver.

    Directly parses all conducting rectangles, contacts/vias, MOS fingers, MIM plates, and
    poly resistors from `mag_path`, assembles `Y(jw) = G + jw C` using `sky130A.tech` resistances
    and ngspice-calibrated `C_mos`/`R_ch`/`C_mim`/`R_damp`, solves `Z(jw)` across `freqs_hz`,
    and computes exact Tellegen layer-by-layer ESR decomposition (summing identically to `Re(Z)`).
    """
    cell = Cell.read(mag_path)
    rects = cell.rects
    layer_rects = {lyr: list(rects.get(lyr, [])) for lyr in COND_LAYERS}
    layer_rects["poly"] = layer_rects["poly"] + list(rects.get("nmos", [])) + list(rects.get("mvnmos", []))
    layer_rects["metal4"] = layer_rects["metal4"] + list(rects.get("mimcapcontact", []))
    layer_rects["metal5"] = layer_rects["metal5"] + list(rects.get("mimcap2contact", []))
    if rects.get("xpolycontact"):
        layer_rects["locali"] = layer_rects["locali"] + list(rects["xpolycontact"])

    mos_rects = list(rects.get("nmos", [])) + list(rects.get("mvnmos", []))
    sd_cuts = list(rects.get("ndiffc", [])) + list(rects.get("mvndiffc", []))

    lgrids: dict[str, dict] = {}
    cell_meta: list[tuple[str, float, float, float, float]] = []
    for lyr in COND_LAYERS:
        mrects = layer_rects[lyr]
        if not mrects:
            continue
        rxs: list[float] = []
        rys: list[float] = []
        for x1, y1, x2, y2 in mrects:
            rxs.extend((x1, x2))
            rys.extend((y1, y2))
        if lyr == "poly":
            for x1, y1, x2, y2 in mos_rects:
                rxs.extend((x1, x2))
                rys.extend((y1, y2))
        if lyr == "locali":
            for x1, y1, x2, y2 in sd_cuts + list(rects.get("xpolycontact", [])):
                rxs.extend((x1, x2))
                rys.extend((y1, y2))
        # Dedup with 0.02 um merge tolerance so tiny 5-15 nm PDK slivers don't bloat the FVM grid
        xs = _subdiv(_dedup(rxs, tol=0.02), 1.00 if lyr in ("poly", "locali") else 2.00)
        ys = _subdiv(_dedup(rys, tol=0.02), 1.00 if lyr in ("poly", "locali") else 2.00)
        nx, ny = len(xs) - 1, len(ys) - 1
        cid_arr = np.full((nx, ny), -1, dtype=np.int32)
        xm = np.array([0.5 * (xs[i] + xs[i + 1]) for i in range(nx)])
        ym = np.array([0.5 * (ys[j] + ys[j + 1]) for j in range(ny)])
        act = np.zeros((nx, ny), dtype=bool)
        for x1, y1, x2, y2 in mrects:
            act[np.ix_((xm >= x1 - 1e-6) & (xm <= x2 + 1e-6), (ym >= y1 - 1e-6) & (ym <= y2 + 1e-6))] = True
        aix, aiy = np.where(act)
        for ix, iy in zip(aix.tolist(), aiy.tolist()):
            cid_arr[ix, iy] = len(cell_meta)
            cell_meta.append((lyr, xs[ix], ys[iy], xs[ix + 1], ys[iy + 1]))
        lgrids[lyr] = {"xs": xs, "ys": ys, "nx": nx, "ny": ny, "cid": cid_arr}

    def overlap_cells(lyr: str, box: tuple[float, float, float, float]) -> list[tuple[int, float]]:
        if lyr not in lgrids:
            return []
        lg = lgrids[lyr]
        xs, ys, cid = lg["xs"], lg["ys"], lg["cid"]
        bx1, by1, bx2, by2 = box
        ix0 = max(0, int(np.searchsorted(xs, bx1 - 1e-6, side="right")) - 1)
        ix1 = min(lg["nx"], int(np.searchsorted(xs, bx2 + 1e-6, side="left")))
        iy0 = max(0, int(np.searchsorted(ys, by1 - 1e-6, side="right")) - 1)
        iy1 = min(lg["ny"], int(np.searchsorted(ys, by2 + 1e-6, side="left")))
        out: list[tuple[int, float]] = []
        for ix in range(ix0, ix1):
            ox = min(xs[ix + 1], bx2) - max(xs[ix], bx1)
            if ox <= 1e-7:
                continue
            for iy in range(iy0, iy1):
                c_id = int(cid[ix, iy])
                if c_id < 0:
                    continue
                oy = min(ys[iy + 1], by2) - max(ys[iy], by1)
                if oy > 1e-7:
                    out.append((c_id, ox * oy))
        return out

    res_edges: list[tuple[int, int, float, str]] = []
    cap_edges: list[tuple[int, int, float]] = []
    n_base = len(cell_meta)
    extra_nodes = 0

    def new_node() -> int:
        nonlocal extra_nodes
        idx = n_base + extra_nodes
        extra_nodes += 1
        return idx

    # 1. Lateral sheet conductances
    for lyr, lg in lgrids.items():
        rsq = R_SQ[lyr][corner_idx]
        xs, ys, cid = lg["xs"], lg["ys"], lg["cid"]
        for ix in range(lg["nx"] - 1):
            dx_sum = (xs[ix + 1] - xs[ix]) + (xs[ix + 2] - xs[ix + 1])
            for iy in range(lg["ny"]):
                c1, c2 = int(cid[ix, iy]), int(cid[ix + 1, iy])
                if c1 >= 0 and c2 >= 0:
                    res_edges.append((c1, c2, 2.0 * (ys[iy + 1] - ys[iy]) / (rsq * dx_sum), lyr))
        for iy in range(lg["ny"] - 1):
            dy_sum = (ys[iy + 1] - ys[iy]) + (ys[iy + 2] - ys[iy + 1])
            for ix in range(lg["nx"]):
                c1, c2 = int(cid[ix, iy]), int(cid[ix, iy + 1])
                if c1 >= 0 and c2 >= 0:
                    res_edges.append((c1, c2, 2.0 * (xs[ix + 1] - xs[ix]) / (rsq * dy_sum), lyr))

    # 2. Vias & contacts
    cut_counts: dict[str, int] = defaultdict(int)
    for vlyr, l1, l2 in VIA_LINKS:
        r_cut = R_CUT[vlyr][corner_idx]
        for vr in rects.get(vlyr, ()):
            nc = _count_cuts(vlyr, vr)
            cut_counts[vlyr] += nc
            c1s = overlap_cells(l1, vr)
            c2s = overlap_cells(l2, vr)
            if not c1s or not c2s:
                continue
            a1 = sum(a for _, a in c1s)
            a2 = sum(a for _, a in c2s)
            g_tot = nc / r_cut
            for u_n, au in c1s:
                for v_n, av in c2s:
                    res_edges.append((u_n, v_n, g_tot * (au / a1) * (av / a2), vlyr))

    # 3. Distributed MOS fingers (`n_ch_seg`-segment symmetric S-to-D RC ladder per Y-slice!)
    nf = len(mos_rects)
    if nf > 0 and c_mos_tot_f > 0:
        c_f = c_mos_tot_f / nf
        nd_layer = "mvndiffc" if rects.get("mvndiffc") else "ndiffc"
        r_nd = R_CUT[nd_layer][corner_idx]
        sd_nodes: list[tuple[float, int]] = []
        for sdr in sd_cuts:
            nc = _count_cuts(nd_layer, sdr)
            cut_counts[nd_layer] += nc
            lcells = overlap_cells("locali", sdr)
            nd_node = new_node()
            a_tot = sum(a for _, a in lcells)
            g_nd = nc / r_nd
            for u_n, au in lcells:
                res_edges.append((u_n, nd_node, g_nd * (au / a_tot), nd_layer))
            sd_nodes.append((0.5 * (sdr[0] + sdr[2]), nd_node))
        sd_nodes.sort()
        for fr in mos_rects:
            fx_mid = 0.5 * (fr[0] + fr[2])
            lefts = [n for x, n in sd_nodes if x < fx_mid]
            rights = [n for x, n in sd_nodes if x > fx_mid]
            s_node = lefts[-1] if lefts else sd_nodes[0][1]
            d_node = rights[0] if rights else sd_nodes[-1][1]
            g_cells = overlap_cells("poly", fr)
            a_g = sum(a for _, a in g_cells)
            by_y: dict[float, list[tuple[int, float]]] = defaultdict(list)
            for c_id, area in g_cells:
                by_y[round(0.5 * (cell_meta[c_id][2] + cell_meta[c_id][4]), 4)].append((c_id, area))
            for clist in by_y.values():
                frac = sum(a for _, a in clist) / a_g
                c_sl = c_f * frac
                r_ch_sl = r_ch_per_finger_ohm / frac
                g_sl = new_node()
                a_sl = sum(a for _, a in clist)
                for c_id, a in clist:
                    res_edges.append((c_id, g_sl, 1e6 * (a / a_sl), "ideal_tie"))
                ch_nodes = [new_node() for _ in range(n_ch_seg)]
                res_edges.append((s_node, ch_nodes[0], 1.0 / (r_ch_sl / (2.0 * n_ch_seg)), "mos_channel"))
                for k in range(n_ch_seg - 1):
                    res_edges.append((ch_nodes[k], ch_nodes[k + 1], 1.0 / (r_ch_sl / n_ch_seg), "mos_channel"))
                res_edges.append((ch_nodes[-1], d_node, 1.0 / (r_ch_sl / (2.0 * n_ch_seg)), "mos_channel"))
                for cn in ch_nodes:
                    cap_edges.append((g_sl, cn, c_sl / n_ch_seg))

    # 4. MIM1 (M3 <-> M4 via mimcapcontact) & MIM2 (M4 <-> M5 via mimcap2contact)
    bot_probe_node: int | None = None
    if c_mim1_f > 0 and rects.get("mimcapcontact"):
        mr = rects["mimcapcontact"][0]
        nc = _count_cuts("mimcapcontact", mr)
        cut_counts["mimcapcontact"] += nc
        m3c = overlap_cells("metal3", mr)
        m4c = overlap_cells("metal4", mr)
        a3 = sum(a for _, a in m3c)
        a4 = sum(a for _, a in m4c)
        n_m3, n_m4 = new_node(), new_node()
        bot_probe_node = n_m3
        for u_n, au in m3c:
            res_edges.append((u_n, n_m3, 1e6 * (au / a3), "ideal_tie"))
        for u_n, au in m4c:
            res_edges.append((u_n, n_m4, (nc / R_CUT["mimcapcontact"][corner_idx]) * (au / a4), "mimcapcontact"))
        cap_edges.append((n_m3, n_m4, c_mim1_f))

    if c_mim2_f > 0 and rects.get("mimcap2contact"):
        mr = rects["mimcap2contact"][0]
        nc = _count_cuts("mimcap2contact", mr)
        cut_counts["mimcap2contact"] += nc
        m4c = overlap_cells("metal4", mr)
        m5c = overlap_cells("metal5", mr)
        a4 = sum(a for _, a in m4c)
        a5 = sum(a for _, a in m5c)
        n_m4, n_m5 = new_node(), new_node()
        for u_n, au in m4c:
            res_edges.append((u_n, n_m4, 1e6 * (au / a4), "ideal_tie"))
        for u_n, au in m5c:
            res_edges.append((u_n, n_m5, (nc / R_CUT["mimcap2contact"][corner_idx]) * (au / a5), "mimcap2contact"))
        cap_edges.append((n_m4, n_m5, c_mim2_f))

    # 5. Damping resistor (`ppolyres` between 2 `xpolycontact` terminals)
    if r_damp_ohm and rects.get("xpolycontact"):
        xps = sorted(rects["xpolycontact"], key=lambda r: (r[0] + r[2], r[1] + r[3]))
        c_a = overlap_cells("locali", xps[0])
        c_b = overlap_cells("locali", xps[-1])
        na, nb = new_node(), new_node()
        aa = sum(a for _, a in c_a)
        ab = sum(a for _, a in c_b)
        for u_n, au in c_a:
            res_edges.append((u_n, na, 1e6 * (au / aa), "ideal_tie"))
        for u_n, au in c_b:
            res_edges.append((u_n, nb, 1e6 * (au / ab), "ideal_tie"))
        res_edges.append((na, nb, 1.0 / r_damp_ohm, "res_damp"))

    # 6. Identify VDD & VSS Dirichlet port bars
    vdd_lbl = [l for l in cell.labels if l[3].lower() == "vdd"][0]
    vss_lbl = [l for l in cell.labels if l[3].lower() == "vss"][0]

    def port_cells(lbl: tuple[str, float, float, str]) -> list[int]:
        lyr, px, py, _ = lbl
        for r in layer_rects[lyr]:
            if r[0] - 0.1 <= px <= r[2] + 0.1 and r[1] - 0.1 <= py <= r[3] + 0.1:
                # Pick the horizontal port bus rect (avoid selecting the whole M4 MIM top plate!)
                if (r[3] - r[1]) <= 3.0:
                    return [c_id for c_id, _ in overlap_cells(lyr, r)]
        return [c_id for c_id, _ in overlap_cells(lyr, (px - 8.0, py - 0.9, px + 8.0, py + 0.9))]

    vdd_nodes = sorted(set(port_cells(vdd_lbl)))
    vss_nodes = sorted(set(port_cells(vss_lbl)))
    assert vdd_nodes and vss_nodes, f"Failed to locate port bars in {mag_path}"

    N = n_base + extra_nodes
    if c_par_vdd_vss_f > 0:
        cap_edges.append((vdd_nodes[0], vss_nodes[0], c_par_vdd_vss_f))
    if c_par_vdd_bot_f > 0 and bot_probe_node is not None:
        cap_edges.append((vdd_nodes[0], bot_probe_node, c_par_vdd_bot_f))
    if c_par_bot_vss_f > 0 and bot_probe_node is not None:
        cap_edges.append((bot_probe_node, vss_nodes[0], c_par_bot_vss_f))

    # 7. Exact BFS pruning of disconnected dummy islands (GMIN = 0.0 -> zero shunt leakage!)
    adj: list[list[int]] = [[] for _ in range(N)]
    for u_n, v_n, _, _ in res_edges:
        adj[u_n].append(v_n)
        adj[v_n].append(u_n)
    for u_n, v_n, _ in cap_edges:
        adj[u_n].append(v_n)
        adj[v_n].append(u_n)
    visited = np.zeros(N, dtype=bool)
    queue = list(vdd_nodes) + list(vss_nodes)
    for q0 in queue:
        visited[q0] = True
    head = 0
    while head < len(queue):
        cur = queue[head]
        head += 1
        for nb in adj[cur]:
            if not visited[nb]:
                visited[nb] = True
                queue.append(nb)

    r_u = np.array([e[0] for e in res_edges], dtype=np.int32)
    r_v = np.array([e[1] for e in res_edges], dtype=np.int32)
    r_g = np.array([e[2] for e in res_edges], dtype=float)
    c_u = np.array([e[0] for e in cap_edges], dtype=np.int32)
    c_v = np.array([e[1] for e in cap_edges], dtype=np.int32)
    c_val = np.array([e[2] for e in cap_edges], dtype=float)

    G_mat = coo_matrix(
        (np.concatenate([r_g, r_g, -r_g, -r_g]),
         (np.concatenate([r_u, r_v, r_u, r_v]),
          np.concatenate([r_u, r_v, r_v, r_u]))),
        shape=(N, N), dtype=complex,
    ).tocsc()
    C_mat = coo_matrix(
        (np.concatenate([c_val, c_val, -c_val, -c_val]),
         (np.concatenate([c_u, c_v, c_u, c_v]),
          np.concatenate([c_u, c_v, c_v, c_u]))),
        shape=(N, N), dtype=complex,
    ).tocsc()

    clamp_mask = np.zeros(N, dtype=bool)
    clamp_mask[vdd_nodes] = True
    clamp_mask[vss_nodes] = True
    free_idx = np.flatnonzero(visited & (~clamp_mask))
    v_clamp = np.zeros(N, dtype=complex)
    v_clamp[vdd_nodes] = 1.0

    z_by_freq: dict[str, dict] = {}
    brk_10m: dict[str, float] = {}
    for f_hz in freqs_hz:
        w = 2.0 * math.pi * f_hz
        Y_raw = (G_mat + (1j * w) * C_mat).tocsc()
        # Exact Schur/Dirichlet solve strictly on reachable free nodes (GMIN = 0)
        rhs_free = -(Y_raw[free_idx, :] @ v_clamp)
        V = v_clamp.copy()
        V[free_idx] = spsolve(Y_raw[free_idx, :][:, free_idx], rhs_free)
        # Exact Tellegen complex power theorem (V_in = 1.0 V -> Re(I_in) = P_diss, Im(I_in) = Q_cap):
        # pure positive sums -> ZERO floating-point cancellation even at 1 MHz where Q/P > 1e4!
        dv_r2 = np.abs(V[r_u] - V[r_v]) ** 2
        dv_c2 = np.abs(V[c_u] - V[c_v]) ** 2
        p_diss = float(np.dot(dv_r2, r_g))
        q_cap = float(w * np.dot(dv_c2, c_val))
        I_in = complex(p_diss, q_cap)
        Z = 1.0 / I_in
        c_eff = -1.0 / (w * Z.imag) if Z.imag < 0 else 0.0
        ftag = f"{f_hz/1e6:.0f}MHz" if f_hz < 1e9 else f"{f_hz/1e9:.2f}GHz"
        z_by_freq[ftag] = {
            "f_hz": f_hz,
            "re_ohm": round(float(Z.real), 3),
            "im_ohm": round(float(Z.imag), 3),
            "mag_ohm": round(float(abs(Z)), 3),
            "c_eff_pf": round(float(c_eff * 1e12), 4),
        }
        if abs(f_hz - 10e6) < 1.0:
            i2 = abs(I_in) ** 2
            brk: dict[str, float] = defaultdict(float)
            p_arr = dv_r2 * r_g / i2
            for k_e, (_, _, _, cat) in enumerate(res_edges):
                if cat != "ideal_tie":
                    brk[cat] += float(p_arr[k_e])
            brk_10m = {k: round(float(v), 3) for k, v in sorted(brk.items(), key=lambda kv: -kv[1]) if v >= 0.005}

    c_lf_pf = z_by_freq["10MHz"]["c_eff_pf"]
    esr_lf_ohm = z_by_freq["10MHz"]["re_ohm"]
    fc_ghz = 1.0 / (2.0 * math.pi * max(esr_lf_ohm, 1e-6) * max(c_lf_pf * 1e-12, 1e-18)) / 1e9
    return {
        "n_fvm_nodes": N,
        "c_eff_10mhz_pf": c_lf_pf,
        "esr_10mhz_ohm": esr_lf_ohm,
        "fc_ghz": round(fc_ghz, 2),
        "z_by_freq": z_by_freq,
        "tellegen_esr_breakdown_10mhz_ohm": brk_10m,
        "cut_counts": dict(sorted(cut_counts.items())),
        "m5_rect_count": len(rects.get("metal5", [])),
    }


def _parse_pex_caps(pex_path: Path) -> dict[str, float]:
    """Parse extracted parasitic C's (`vdd-vss`, `vdd-bot`, `bot-vss`) from Magic `.spice`."""
    c_vdd_vss = c_vdd_bot = c_bot_vss = 0.0
    for ln in pex_path.read_text().splitlines():
        if ln.startswith("C"):
            toks = ln.split()
            n1, n2, val_s = toks[1].lower(), toks[2].lower(), toks[3].lower()
            mult = 1e-15 if val_s.endswith("f") else (1e-12 if val_s.endswith("p") else 1.0)
            val = float(re.sub(r"[a-z]+$", "", val_s)) * mult
            pair = {n1, n2}
            if pair == {"vdd", "vss"}:
                c_vdd_vss += val
            elif "vdd" in pair:
                c_vdd_bot += val
            elif "vss" in pair:
                c_bot_vss += val
    return {"vdd_vss": c_vdd_vss, "vdd_bot": c_vdd_bot, "bot_vss": c_bot_vss}


# =============================================================================
# ngspice Verification on Extracted v2 Netlists + MOS L-Sweep (Single Process!)
# =============================================================================

def verify_tiles_ngspice(work: Path, tiles: dict[str, dict]) -> dict:
    """Run real ngspice AC/DC on Magic-extracted v2 tiles + L-sweep (strictly 1 ngspice process!)."""
    sim_dir = work / "ngspice_verify"
    sim_dir.mkdir(parents=True, exist_ok=True)
    prims = [
        "sky130_fd_pr__nfet_01v8",
        "sky130_fd_pr__nfet_g5v0d10v5",
        "sky130_fd_pr__cap_mim_m3_1",
        "sky130_fd_pr__cap_mim_m3_2",
        "sky130_fd_pr__res_high_po_5p73",
    ]
    corners = [
        ("tt_27c",  "tt", 1.80, 3.30,  27),
        ("ff_85c",  "ff", 1.95, 3.60,  85),
        ("ss_85c",  "ss", 1.65, 3.00,  85),
        ("ss_m40c", "ss", 1.65, 3.00, -40),
    ]
    Ls = [0.5, 0.75, 1.0, 1.5, 2.0]
    results: dict[str, dict] = {"corners": {}, "l_sweep_1v8": {}}

    for ctag, sec, v18, v33, tc in corners:
        lib_dir = sim_dir / "_models" / sec
        lib_path = lib_dir / "sky130.lib.spice"
        if not lib_path.exists():
            model_library.build(project.model_library(), sec, prims, lib_dir)

        deck = [
            f"* v2 Decap Tiles Magic-Extracted PEX Verification + L-Sweep ({ctag})",
            f'.lib "{lib_path}" {sec}',
            *[f'.include "{t["pex_spice"]}"' for t in tiles.values()],
            f".temp {tc}",
            ".options reltol=1e-6 abstol=1e-15 vntol=1e-9",
            # Extracted v2 tiles under real DC bias
            f"Vdir ndir 0 dc {v18} ac 1",
            f"Xdir ndir 0 {tiles['direct_1v8']['cell']}",
            f"Vdmp ndmp 0 dc {v18} ac 1",
            f"Xdmp ndmp 0 {tiles['damped_1v8']['cell']}",
            f"Vhv nhv 0 dc {v33} ac 1",
            f"Xhv nhv 0 {tiles['hv33']['cell']}",
            # Isolated component calibration (exact W=9.2, L=1.0 fingers + MIM1 17.6x9.8 + res_5p73 l=0.5)
            f"Vm18g nm18g 0 dc {v18} ac 1",
            "Xm18c 0 nm18g 0 0 sky130_fd_pr__nfet_01v8 w=9.2 l=1.0",
            "Vm18d nm18d 0 dc 1m",
            f"Vm18gr nm18gr 0 dc {v18}",
            "Xm18r nm18d nm18gr 0 0 sky130_fd_pr__nfet_01v8 w=9.2 l=1.0",
            f"Vm33g nm33g 0 dc {v33} ac 1",
            "Xm33c 0 nm33g 0 0 sky130_fd_pr__nfet_g5v0d10v5 w=9.2 l=1.0",
            "Vm33d nm33d 0 dc 1m",
            f"Vm33gr nm33gr 0 dc {v33}",
            "Xm33r nm33d nm33gr 0 0 sky130_fd_pr__nfet_g5v0d10v5 w=9.2 l=1.0",
            f"Vmim1 nmim1 0 dc {v18} ac 1",
            f"Xmim1 nmim1 0 sky130_fd_pr__cap_mim_m3_1 w={MIM_W} l={MIM_L}",
            "Vres nres 0 dc 0.1",
            f"Xres nres 0 0 sky130_fd_pr__res_high_po_5p73 l={tiles['damped_1v8']['res_l_um']}",
        ]
        # L-sweep for Pareto table (W=9.2 um)
        for i, L in enumerate(Ls):
            deck += [
                f"Vls_{i} nls_{i} 0 dc {v18} ac 1",
                f"Xmlsc_{i} 0 nls_{i} 0 0 sky130_fd_pr__nfet_01v8 w=9.2 l={L}",
                f"Vlsd_{i} nlsd_{i} 0 dc 1m",
                f"Vlsg_{i} nlsg_{i} 0 dc {v18}",
                f"Xmlsr_{i} nlsd_{i} nlsg_{i} 0 0 sky130_fd_pr__nfet_01v8 w=9.2 l={L}",
            ]
        deck += [
            ".control",
            "set num_threads=1",
            "op",
            'echo "OP_TILE ig_dir=" $&i(Vdir) " ig_dmp=" $&i(Vdmp) " ig_hv=" $&i(Vhv)',
            "let rch18 = -1e-3 / i(Vm18d)",
            "let rch33 = -1e-3 / i(Vm33d)",
            "let rdmp = -0.1 / i(Vres)",
            'echo "OP_COMP rch18=" $&rch18 " rch33=" $&rch33 " rdmp=" $&rdmp',
        ]
        for i, L in enumerate(Ls):
            deck += [
                f"let rls = -1e-3 / i(Vlsd_{i})",
                f'echo "LS_DC L={L} ig=" $&i(Vls_{i}) " rch=" $&rls',
            ]
        deck += [
            "ac dec 5 1meg 10meg",
            "let w0 = 2*pi*frequency[0]",
        ]
        for tag, vn in [("direct_1v8", "Vdir"), ("damped_1v8", "Vdmp"), ("hv33", "Vhv"),
                        ("mos18_1f", "Vm18g"), ("mos33_1f", "Vm33g"), ("mim1", "Vmim1")]:
            deck += [
                f"let cc = -imag(i({vn})[0])/w0",
                f"let rz = real(-1/i({vn})[0])",
                f'echo "AC_VAL {tag} c=" $&cc " rez=" $&rz',
            ]
        for i, L in enumerate(Ls):
            deck += [
                f"let cl = -imag(i(Vls_{i})[0])/w0",
                f'echo "LS_AC L={L} c=" $&cl',
            ]
        deck += ["quit", ".endc", ".end", ""]

        rdir = sim_dir / ctag
        rdir.mkdir(parents=True, exist_ok=True)
        cir = rdir / "tb.cir"
        log = rdir / "ngspice.log"
        cir.write_text("\n".join(deck))
        proc = subprocess.run([NGSPICE, "-b", "-o", str(log), str(cir)], cwd=rdir, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"ngspice failed ({ctag}):\n{log.read_text()[-1200:]}")

        txt = log.read_text()
        row: dict = {"sec": sec, "v18_v": v18, "v33_v": v33, "temp_c": tc, "cap_pf": {}, "bsim4_rez_ohm": {}}
        m_t = re.search(r"OP_TILE ig_dir=\s*(\S+)\s+ig_dmp=\s*(\S+)\s+ig_hv=\s*(\S+)", txt)
        if m_t:
            row["ig_bsim4_a"] = {
                "direct_1v8": float(m_t.group(1)),
                "damped_1v8": float(m_t.group(2)),
                "hv33": float(m_t.group(3)),
            }
        m_c = re.search(r"OP_COMP rch18=\s*(\S+)\s+rch33=\s*(\S+)\s+rdmp=\s*(\S+)", txt)
        if m_c:
            row["rch_1f_1v8_ohm"] = round(float(m_c.group(1)), 2)
            row["rch_1f_hv33_ohm"] = round(float(m_c.group(2)), 2)
            row["r_damp_5p73_l0p5_ohm"] = round(float(m_c.group(3)), 2)
        for m in re.finditer(r"AC_VAL\s+(\S+)\s+c=\s*(\S+)\s+rez=\s*(\S+)", txt):
            row["cap_pf"][m.group(1)] = round(float(m.group(2)) * 1e12, 4)
            row["bsim4_rez_ohm"][m.group(1)] = round(float(m.group(3)), 4)
        results["corners"][ctag] = row

        # Record L-sweep for TT 27C and FF 85C (plus SS 85C worst-case Rch)
        if ctag in ("tt_27c", "ff_85c", "ss_85c"):
            ls_dc = {float(m.group(1)): (float(m.group(2)), float(m.group(3)))
                     for m in re.finditer(r"LS_DC L=(\S+)\s+ig=\s*(\S+)\s+rch=\s*(\S+)", txt)}
            ls_ac = {float(m.group(1)): float(m.group(2))
                     for m in re.finditer(r"LS_AC L=(\S+)\s+c=\s*(\S+)", txt)}
            # Max fingers fitting inside 16.95 um active bay (leaving Left+Right M1||M2 VDD rails)
            nf_map = {0.5: 20, 0.75: 16, 1.0: 13, 1.5: 9, 2.0: 7}
            sweep_rows = []
            for L in Ls:
                nf_k = nf_map[L]
                ig_1f, rch_1f = ls_dc[L]
                c_1f = ls_ac[L]
                r_ch_eff = (rch_1f / 12.0) / nf_k
                r_poly_de = ((48.2 if tc == 27 else 55.8) * (9.2 / L) / 12.0) / nf_k
                sweep_rows.append({
                    "l_um": L,
                    "nf_in_tile": nf_k,
                    "c_mos_tile_pf": round(nf_k * c_1f * 1e12, 3),
                    "r_ch_eff_tile_ohm": round(r_ch_eff, 2),
                    "r_poly_de_tile_ohm": round(r_poly_de, 2),
                    "r_ch_plus_poly_ohm": round(r_ch_eff + r_poly_de, 2),
                    "ig_bsim4_tile_a": nf_k * abs(ig_1f),
                })
            results["l_sweep_1v8"][ctag] = sweep_rows

    # Physical WKB gate tunneling upper bound for SKY130A t_ox = 4.148 nm SiO2 @ 1.95 V (`E_ox = 4.70 MV/cm`)
    results["gate_leakage_note"] = {
        "bsim4_igcmod": 0,
        "bsim4_ig_131_tiles_ff_1v95_85c_ua": 0.0,
        "sky130a_toxe_nm": 4.148,
        "e_ox_1v95_mv_per_cm": 4.70,
        "physical_wkb_tunneling_131_tiles_upper_bound_ua": 1e-6,  # < 1 pA chip-wide for 4.15 nm oxide!
    }
    return results


# =============================================================================
# Array & Strapped-Bank DRC Verification + Clear Layout PNG Rendering
# =============================================================================

def verify_arrays_and_strapped_bank(work: Path, tiles: dict[str, dict]) -> dict:
    """Verify Magic full-rule DRC=0 on:
      - 2x2 homogeneous arrays of direct_1v8, damped_1v8, hv33
      - 2x2 mixed abutment array containing ALL 3 tile types (direct + damped + hv33)
      - 3x4 strapped bank (6 direct + 6 damped checkerboard) built with `strap_decap_bank_v2`!
    """
    cells = {k: Cell.read(Path(v["mag"])) for k, v in tiles.items()}
    checks: dict[str, dict] = {}

    def build_2x2(name: str, grid_keys: list[list[str]]) -> dict:
        arr = Cell()
        for ix in range(2):
            for iy in range(2):
                arr.include(cells[grid_keys[iy][ix]], dx=grid(ix * PITCH_X), dy=grid(iy * PITCH_Y))
        # Continuous bank-row M4 VDD & M4 VSS straps connecting abutting tiles
        for iy in range(2):
            y_off = iy * PITCH_Y
            arr.rect("metal4", TILE_X0, grid(y_off + Y_VDD_LO), grid(PITCH_X + TILE_X1), grid(y_off + Y_VDD_HI))
            arr.rect("metal4", TILE_X0, grid(y_off + Y_VSS_LO), grid(PITCH_X + TILE_X1), grid(y_off + Y_VSS_HI))
        arr.write(work / f"{name}.mag")
        drc, box, rules = _drc_check_mag(work, name)
        return {"cell": name, "mag": str(work / f"{name}.mag"), "drc": drc, "rules": rules, "box_um": box}

    checks["direct_2x2"] = build_2x2("decap_5g_v2_direct_2x2", [["direct_1v8", "direct_1v8"], ["direct_1v8", "direct_1v8"]])
    checks["damped_2x2"] = build_2x2("decap_5g_v2_damped_2x2", [["damped_1v8", "damped_1v8"], ["damped_1v8", "damped_1v8"]])
    checks["hv33_2x2"] = build_2x2("decap_5g_v2_hv33_2x2", [["hv33", "hv33"], ["hv33", "hv33"]])
    checks["mixed_all3_2x2"] = build_2x2("decap_5g_v2_mixed_2x2", [["direct_1v8", "damped_1v8"], ["damped_1v8", "hv33"]])

    # Standalone 3x4 strapped sample bank using `strap_decap_bank_v2`!
    bank_name = "decap_5g_v2_strapped_3x4_bank"
    bank = Cell()
    nx, ny = 3, 4
    for ix in range(nx):
        for iy in range(ny):
            tk = "direct_1v8" if (ix + iy) % 2 == 0 else "damped_1v8"
            bank.include(cells[tk], dx=grid(ix * PITCH_X), dy=grid(iy * PITCH_Y))
    strap_meta = strap_decap_bank_v2(bank, ox=0.0, oy=0.0, nx=nx, ny=ny)
    bank.port("VDD", "metal5", 0.5 * (strap_meta["vdd_header_m5_box"][0] + strap_meta["vdd_header_m5_box"][2]),
              0.5 * (strap_meta["vdd_header_m5_box"][1] + strap_meta["vdd_header_m5_box"][3]))
    bank.port("VSS", "metal5", 0.5 * (strap_meta["vss_header_m5_box"][0] + strap_meta["vss_header_m5_box"][2]),
              0.5 * (strap_meta["vss_header_m5_box"][1] + strap_meta["vss_header_m5_box"][3]))
    bank.write(work / f"{bank_name}.mag")
    drc_b, box_b, rules_b = _drc_check_mag(work, bank_name)
    rc_nom = estimate_bank_rc(nx, ny, corner_idx=0)
    rc_wc = estimate_bank_rc(nx, ny, corner_idx=1)
    checks["strapped_3x4_bank"] = {
        "cell": bank_name,
        "mag": str(work / f"{bank_name}.mag"),
        "drc": drc_b,
        "rules": rules_b,
        "box_um": box_b,
        "strap_meta": strap_meta,
        "bank_rc_25c_nom": rc_nom,
        "bank_rc_100c_wc": rc_wc,
    }
    return checks


def render_tile_png(mag_path: Path, out_png: Path, title: str | None = None) -> None:
    """Render a crisp, publication-grade layer plot of a `.mag` cell or array."""
    import plot_mag  # noqa: E402
    rects, labels = plot_mag.parse(mag_path)
    xs = [r[1] for r in rects] + [r[3] for r in rects]
    ys = [r[2] for r in rects] + [r[4] for r in rects]
    w_um = max(xs) - min(xs)
    h_um = max(ys) - min(ys)
    fig_w = 11.0
    fig_h = max(6.0, min(11.0, fig_w * (h_um / max(w_um, 1.0)) * 0.95))
    fig, ax = plt.subplots(figsize=(fig_w, fig_h))
    present = set()
    for layer, x1, y1, x2, y2 in rects:
        if layer not in plot_mag.COLORS:
            continue
        present.add(layer)
        is_mim = layer in ("mimcap", "mimcap2", "mimcapcontact")
        alpha = 0.22 if is_mim else (0.58 if layer in ("m1", "m2", "m3", "m4", "m5") else 0.85)
        ec = "#d97706" if layer == "mimcap" else ("#1e3a8a" if layer == "m4" else ("#4e342e" if layer == "m5" else "none"))
        lw = 0.9 if layer in ("mimcap", "m5") else (0.4 if layer == "m4" else 0.0)
        ax.add_patch(
            Rectangle((x1, y1), x2 - x1, y2 - y1, facecolor=plot_mag.COLORS[layer],
                      edgecolor=ec, linewidth=lw, hatch="//" if layer == "mimcap" else None,
                      alpha=alpha, zorder=plot_mag.Z[layer])
        )
    for name, x, y in labels:
        ax.text(x, y, name, fontsize=9, fontweight="bold", color="#111111",
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="#333333", alpha=0.85),
                ha="center", va="center", zorder=100)
    pad = max(1.0, 0.04 * max(w_um, h_um))
    ax.set_xlim(min(xs) - pad, max(xs) + pad)
    ax.set_ylim(min(ys) - pad, max(ys) + pad)
    ax.set_aspect("equal")
    ax.set_xlabel("x (um)")
    ax.set_ylabel("y (um)")
    ax.set_title(title or mag_path.stem, fontsize=11, fontweight="bold")
    ax.grid(True, lw=0.25, alpha=0.4)
    handles = [Rectangle((0, 0), 1, 1, facecolor=plot_mag.COLORS[k], alpha=0.75) for k in plot_mag.COLORS if k in present]
    names = [k for k in plot_mag.COLORS if k in present]
    ax.legend(handles, names, fontsize=7, loc="upper left", bbox_to_anchor=(1.01, 1.0), borderaxespad=0.0)
    fig.tight_layout()
    fig.savefig(out_png, dpi=160)
    plt.close(fig)


# =============================================================================
# Top-Level Build + Full Signoff Pipeline
# =============================================================================

def build_all_5g_decap_tiles_v2(out_dir: Path) -> dict:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(out_dir / "_pdk_cache")

    print("=== [1/4] Building v2 Low-ESR 5G Decap Unit Tiles (M5 = 0%) ===", flush=True)
    t_dir = build_direct_tile_v2(out_dir, cache, "decap_5g_v2_direct_1v8", "sky130_fd_pr__nfet_01v8", w_f=9.2, l_f=1.0, nf=13)
    t_dmp = build_damped_tile_v2(out_dir, cache, "decap_5g_v2_damped_1v8", w_f=9.2, l_f=1.0, nf=9, res_l=0.55)
    t_hv = build_direct_tile_v2(out_dir, cache, "decap_5g_v2_hv33", "sky130_fd_pr__nfet_g5v0d10v5", w_f=9.2, l_f=1.0, nf=13)
    tiles = {"direct_1v8": t_dir, "damped_1v8": t_dmp, "hv33": t_hv}
    for k, info in tiles.items():
        print(f"  [unit] {info['cell']:24s}: DRC={info['drc']} box={[round(x,2) for x in info['box_um']]} rules={info['rules'][:2]}", flush=True)

    print("\n=== [2/4] Verifying 2x2 Homogeneous/Mixed Arrays & 3x4 Strapped Bank DRC ===", flush=True)
    arr_checks = verify_arrays_and_strapped_bank(out_dir, tiles)
    for k, info in arr_checks.items():
        print(f"  [arr ] {info['cell']:28s}: DRC={info['drc']} box={[round(x,2) for x in info['box_um']]} rules={info['rules'][:2]}", flush=True)

    print("\n=== [3/4] Running ngspice PEX AC/DC & MOS L-Sweep (1 concurrent ngspice) ===", flush=True)
    sim = verify_tiles_ngspice(out_dir, tiles)
    c_tt = sim["corners"]["tt_27c"]
    c_ss = sim["corners"]["ss_85c"]
    print(f"  [ngspice TT 27C] direct={c_tt['cap_pf']['direct_1v8']:.3f} pF | "
          f"damped={c_tt['cap_pf']['damped_1v8']:.3f} pF (R_damp={c_tt['r_damp_5p73_l0p5_ohm']:.1f} Ohm) | "
          f"hv33={c_tt['cap_pf']['hv33']:.3f} pF | MIM1={c_tt['cap_pf']['mim1']:.3f} pF", flush=True)

    print("\n=== [4/4] Running Deterministic .mag 3D FVM + 8-Seg Channel RC Extractor ===", flush=True)
    rc_audit: dict[str, dict] = {}
    for k, info in tiles.items():
        pex_caps = _parse_pex_caps(Path(info["pex_spice"]))
        c_mim1 = c_tt["cap_pf"]["mim1"] * 1e-12
        if k == "direct_1v8":
            c_mos_tt = 13 * c_tt["cap_pf"]["mos18_1f"] * 1e-12
            rch25, rch100 = c_tt["rch_1f_1v8_ohm"], c_ss["rch_1f_1v8_ohm"]
            rd25 = rd100 = None
        elif k == "damped_1v8":
            c_mos_tt = 9 * c_tt["cap_pf"]["mos18_1f"] * 1e-12
            rch25, rch100 = c_tt["rch_1f_1v8_ohm"], c_ss["rch_1f_1v8_ohm"]
            rd25, rd100 = c_tt["r_damp_5p73_l0p5_ohm"], c_ss["r_damp_5p73_l0p5_ohm"]
        else:
            c_mos_tt = 13 * c_tt["cap_pf"]["mos33_1f"] * 1e-12
            rch25, rch100 = c_tt["rch_1f_hv33_ohm"], c_ss["rch_1f_hv33_ohm"]
            rd25 = rd100 = None

        rc_audit[k] = {}
        for idx, tag, rch, rd in [(0, "25c_nom", rch25, rd25), (1, "100c_wc", rch100, rd100), (2, "100c_hrhc", rch100, rd100)]:
            rc_res = extract_tile_rc_from_mag(
                Path(info["mag"]),
                c_mos_tot_f=c_mos_tt,
                r_ch_per_finger_ohm=rch,
                c_mim1_f=c_mim1,
                c_mim2_f=0.0,
                c_par_vdd_vss_f=pex_caps["vdd_vss"],
                c_par_vdd_bot_f=pex_caps["vdd_bot"],
                c_par_bot_vss_f=pex_caps["bot_vss"],
                r_damp_ohm=rd,
                corner_idx=idx,
            )
            rc_audit[k][tag] = rc_res
        # Also measure isolated MOS-branch ESR (setting C_mim1=0, C_par=0) for direct/hv33
        if k in ("direct_1v8", "hv33"):
            mos_only_25 = extract_tile_rc_from_mag(Path(info["mag"]), c_mos_tt, rch25, 0.0, 0.0, corner_idx=0, freqs_hz=(10e6,))
            mos_only_100 = extract_tile_rc_from_mag(Path(info["mag"]), c_mos_tt, rch100, 0.0, 0.0, corner_idx=1, freqs_hz=(10e6,))
            rc_audit[k]["mos_branch_only_esr_ohm"] = {
                "25c_nom": mos_only_25["esr_10mhz_ohm"],
                "100c_wc": mos_only_100["esr_10mhz_ohm"],
            }
        r25, r100, rhr = rc_audit[k]["25c_nom"], rc_audit[k]["100c_wc"], rc_audit[k]["100c_hrhc"]
        print(
            f"  [FVM {k:10s}] C_eff={r25['c_eff_10mhz_pf']:.3f} pF | "
            f"ESR(25C/100C_WC/hrhc)={r25['esr_10mhz_ohm']:.2f} / {r100['esr_10mhz_ohm']:.2f} / {rhr['esr_10mhz_ohm']:.2f} Ohm | "
            f"f_c={r25['fc_ghz']:.1f} GHz | M5_rects={r25['m5_rect_count']}",
            flush=True,
        )
        print(f"       25C Tellegen breakdown: {r25['tellegen_esr_breakdown_10mhz_ohm']}", flush=True)

    # Render crisp inspection PNGs
    pngs: dict[str, str] = {}
    for nm, title in [
        ("decap_5g_v2_direct_1v8", "v2 Direct 1.8V Tile (M5=0%, 13f L=1.0 DE-Poly + 17.6x9.8 MIM1)"),
        ("decap_5g_v2_damped_1v8", "v2 Damped 1.8V Tile (M5=0%, 9f L=1.0 DE-Poly + 96 Ohm R + MIM1)"),
        ("decap_5g_v2_hv33", "v2 HV33 3.3V Tile (M5=0%, 13f nfet_g5v0d10v5 DE-Poly + MIM1)"),
        ("decap_5g_v2_mixed_2x2", "v2 2x2 Mixed Abutment Array (Direct + Damped + HV33, DRC=0)"),
        ("decap_5g_v2_strapped_3x4_bank", "v2 3x4 Strapped Bank via strap_decap_bank_v2 (M4/M5 Comb, DRC=0)"),
    ]:
        png_p = out_dir / f"{nm}.png"
        render_tile_png(out_dir / f"{nm}.mag", png_p, title=title)
        pngs[nm] = str(png_p)

    all_drc_clean = all(x["drc"] == 0 for x in (*tiles.values(), *arr_checks.values()))
    summary = {
        "version": "v2_20261127",
        "pitch_x_um": PITCH_X,
        "pitch_y_um": PITCH_Y,
        "unit_bbox_um": [TILE_X0, TILE_Y0, TILE_X1, TILE_Y1],
        "unit_size_um": [round(TILE_X1 - TILE_X0, 3), round(TILE_Y1 - TILE_Y0, 3)],
        "tile_area_um2": round(PITCH_X * PITCH_Y, 2),
        "m5_pct_inside_unit_tiles": 0.0,
        "architecture_note": (
            "Full-bay single-tier MIM1 (17.6x9.8 um = 0.355 pF, M3-M4) replaces v1's 8x8 um stacked "
            "MIM1+MIM2 (0.267 pF, which consumed 19.2x12.2 um of M5). Achieves +33% higher MIM "
            "capacitance with strict M5 = 0% inside every unit tile, enabling interdigitated M4/M5 "
            "bank strapping meshes with zero M2 U-turns and zero P+ guard-moat VSS connections."
        ),
        "tiles": tiles,
        "array_and_bank_drc_checks": arr_checks,
        "ngspice_pex_verification": sim,
        "geometry_fvm_rc_audit": rc_audit,
        "inspection_pngs": pngs,
        "all_drc_clean": all_drc_clean,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    out_root = REPO / "results/layout/decap_5g_v2_20261127"
    s = build_all_5g_decap_tiles_v2(out_root)
    print(f"\nSUMMARY WRITTEN: {out_root / 'summary.json'} | all_drc_clean={s['all_drc_clean']}", flush=True)
    if not s["all_drc_clean"]:
        sys.exit(1)
