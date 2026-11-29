#!/usr/bin/env python3
"""Slim-Strip Distributed V_drv LDO Builder & Signoff (`sst_vdrv_ldo_v6_strip_pdk`).

Implements the EXACT frozen `sst_vdrv_ldo_v6` subcircuit from
`analog/tx/sst/spice/tx_sst_driver_5g_v6.spice` (zero schematic edits) as a slim
horizontal strip (`~262 x 46 um = ~12,052 um^2`) designed to mate directly onto
the North edge of the Y-compressed 30-slice TX v6 R2 core (which after chip-top
`R270_MX` places this strip along the Chip WEST edge adjacent to the 24 um Central
M5 VSS Spine and `bias_top_v2.vbg`).

Five-Stage Physical Architecture (sky130-analog-layout):
  - North Perimeter (`y_vss_n = 44.60`): Full-width M5 + M3 VSS bus tying all 6
    `mim_cd` outer plates (`b3`/`b5`), 9 distributed `via34_pillar`s, all 10
    resistor bodies/grounded ends, OTA NMOS mirrors, and West/Central VSS spines.
    `vbg` (`metal2`) enters cleanly at North perimeter `(x=88.055, y=46.000)`.
  - West/Center MIM Wall (`x in [2.7..191.5], y in [14.6..41.4]`):
      * 6x1 array of 26.0x26.0 um stacked MIM1+MIM2 bypass caps (`Xc0..5`, ~28 pF):
        outer plates (`b3`/`b5`) exit North -> `vss`; inner plates (`a`, M4) drop
        straight South across all 6 columns -> South distributed `vdrv` M4+M5 bus!
      * 3D Under-MIM (`<= M2` only): 9 of 10 `res_high_po_1p41` bars rotated 90 deg
        horizontal (`Xrt, Xrs3..1, Xrb0, Xrfb1/2, Xrb, Xrbld`) in 3 crisp rows with
        strict vertical-M1 / horizontal-M2 discipline (zero M3/M4 under MIM!).
  - South Active Strip (`x in [4..182], y in [1.5..13.7]`, MIM-free):
      * West (`x=5.5..28.5`): 2-to-4 CMOS decoder (`Xis0/1, Xd00..11`, M1-M3 only)
        with `sw0`/`sw1` cleanly exported on West perimeter (`x=0.0`, `metal3`, plus
        unobstructed South tap on `sw1` at `x=3.200` strictly West of `vdrv`!).
      * Mid-West (`x=34..56`): 4x `Xsw11..00` LVT-NMOS Vref MUX directly beneath
        the 4 reference ladder taps (`vr11..00` drop straight South on M1!).
      * Mid-East (`x=127..177`): 3x `10.0/0.35 nf=18` LVT-PMOS pass device `Xpass`
        (`540/0.35`, `guard=1`) with South-facing `D` (`vdrv` -> South M4+M5 bus)
        and North-facing `S+B` (`vdd` -> collinear M2+M3+M5 VDD bus!).
  - East Bay (`x in [193..262], y in [1.0..45.8]`):
      * E1 (`x=194..231`, MIM-free): Symmetrical PMOS-Input OTA (`Xn3/4/1/2` North
        near VSS, unified-nwell ABBA `Xinp/Xinn` Middle, `Xbp0/Xtail/Xp3/Xp4` South
        collinear with `Xpass` VDD!).
      * E2 (`x=232..262`): 20x20 um stacked MIM1+MIM2 Miller cap (`Xcm1/2`) with
        horizontal `Xrz` (`l=12.0`, `<= M2`) tucked directly underneath for ultra-short
        `vg`/`cm1` interconnect, plus solid East + South-East M5 `VDD` landing pad
        (`x in [254..262], y in [1.0..12.0]`).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import sst_layout_common as slc  # noqa: E402
from sst_layout_common import (  # noqa: E402
    Cell,
    PdkCache,
    ManhattanRouter,
    N_STD,
    N_LVT,
    P_STD,
    P_LVT,
    R_1P41,
    MIM1,
    MIM2,
    W_M1,
    grid,
    via2_clean,
    via3_pad,
    via3_array,
    via4_array,
    via34_pillar,
)
import sst_analog_blocks as sab  # noqa: E402
import sst_cmos_cells as scc  # noqa: E402
import build_tx_sst_v4_pdk as v4b  # noqa: E402
import build_tx_sst_v5_pdk as v5b  # noqa: E402
import build_tx_sst_v6_pdk as v6b  # noqa: E402

VARIANT_DIR = HERE / "variants" / "v6_r2_pdk"
RESULTS_DIR = slc.REPO / "results" / "layout" / "tx_sst_v6_r2_pdk" / "ldo_strip"
CELL_NAME = "sst_vdrv_ldo_v6_strip_pdk"
SRC_SUBCKT = "sst_vdrv_ldo_v6"


# ---------------------------------------------------------------------------
# Helpers: 90-degree rotated res_high_po_1p41, directional stacked MIM, Xpass
# ---------------------------------------------------------------------------

def _rotate_cell_90(src: Cell, cw: bool = True) -> Cell:
    """Rotate a flat Cell by 90 degrees CW ((x,y)->(y,-x)) or CCW ((x,y)->(-y,x))."""
    out = Cell()
    for lyr, rects in src.rects.items():
        for x1, y1, x2, y2 in rects:
            if cw:
                out.rect(lyr, grid(y1), grid(-x2), grid(y2), grid(-x1))
            else:
                out.rect(lyr, grid(-y2), grid(x1), grid(-y1), grid(x2))
    for lyr, x, y, lbl in src.labels:
        if cw:
            out.labels.append((lyr, grid(y), grid(-x), lbl))
        else:
            out.labels.append((lyr, grid(-y), grid(x), lbl))
    return out


def _place_res_1p41_horiz(
    c: Cell,
    cache: PdkCache,
    length: float,
    dx: float,
    dy: float,
    cw: bool = True,
    add_via1: bool = False,
) -> dict:
    """Place a 90-deg horizontal `res_high_po_1p41` strictly <= M1 (optional via1).

    cw=True  -> R1 on East (+x), R2 on West (-x), B just West of R2.
    cw=False -> R1 on West (-x), R2 on East (+x), B just East of R2.
    """
    raw = cache.device(R_1P41, dict(l=length, nx=1, m=1, guard=1))
    rot = _rotate_cell_90(raw, cw=cw)
    r1 = rot.pins("R1")[0]
    r2 = rot.pins("R2")[0]
    b = rot.pins("B")[0]
    bb = rot.bbox()
    rot.labels.clear()
    dx, dy = grid(dx), grid(dy)
    c.include(rot, dx=dx, dy=dy)
    p1 = (grid(r1[0] + dx), grid(r1[1] + dy))
    p2 = (grid(r2[0] + dx), grid(r2[1] + dy))
    pb = (grid(b[0] + dx), grid(b[1] + dy))
    # Body contact down to M1 (viali + M1 pad; avoid via1 unless needed so M2 passes freely overhead!)
    c.pad("viali", pb[0], pb[1], 0.17)
    c.pad("metal1", pb[0], pb[1], 0.32)
    if add_via1:
        c.via1(*p1)
        c.via1(*p2)
        c.via1(*pb)
    return {
        "R1": p1,
        "R2": p2,
        "B": pb,
        "bbox": (grid(bb[0] + dx), grid(bb[1] + dy), grid(bb[2] + dx), grid(bb[3] + dy)),
    }


def _place_stacked_mim_dir(
    c: Cell,
    cache: PdkCache,
    side: float,
    cols: int,
    rows: int,
    dx_c: float,
    dy_c: float,
    a_dir: str = "south",
    b_dir: str = "north",
    a_y_target: float | None = None,
    b3_y_target: float | None = None,
    b5_y_target: float | None = None,
    a_w: float = 1.20,
    b3_w: float = 1.00,
    b5_w: float = 1.60,
    strap_a: bool = False,
    strap_b3: bool = False,
    strap_b5: bool = False,
) -> dict:
    """Place an aligned stacked MIM1+MIM2 (M3-M4-M5) array with selectable North/South plate exits.

    Polarity:
      - Inner plate `a` (M4)     = C1 of MIM1 + C2 of MIM2
      - Outer plates `b` (M3+M5) = C2 of MIM1 + C1 of MIM2
    """
    lower = cache.device(MIM1, dict(w=side, l=side, nx=cols, ny=rows, stack=1, doports=1))
    upper = cache.device(MIM2, dict(w=side, l=side, nx=cols, ny=rows, doports=1))
    lp = sorted(lower.rects["mimcapcontact"], key=lambda r: (r[0], r[1]))
    up = sorted([(-r[2], r[1], -r[0], r[3]) for r in upper.rects["mimcap2contact"]], key=lambda r: (r[0], r[1]))
    if len(lp) != cols * rows or len(up) != cols * rows:
        raise RuntimeError(f"MIM plate count mismatch: {len(lp)} vs {len(up)}")
    adx = grid((lp[0][0] + lp[0][2] - up[0][0] - up[0][2]) / 2.0)
    ady = grid((lp[0][1] + lp[0][3] - up[0][1] - up[0][3]) / 2.0)
    for a, b in zip(lp, up):
        if max(abs(a[k] - b[k] - (adx if k % 2 == 0 else ady)) for k in range(4)) > 0.02:
            raise RuntimeError("MIM1/MIM2 plate alignment mismatch")

    dx_c, dy_c = grid(dx_c), grid(dy_c)
    a_pts = sorted([(grid(x + dx_c), grid(y + dy_c)) for _, x, y, nm in lower.labels if nm.startswith("C1")])
    b3_pts = sorted([(grid(x + dx_c), grid(y + dy_c)) for _, x, y, nm in lower.labels if nm.startswith("C2")])
    b5_pts = sorted([(grid(-x + adx + dx_c), grid(y + ady + dy_c)) for _, x, y, nm in upper.labels if nm.startswith("C1")])
    # Upper C2 (also `a` node, metal5 via4 bar on left edge of each cap)
    a5_pts = sorted([(grid(-x + adx + dx_c), grid(y + ady + dy_c)) for _, x, y, nm in upper.labels if nm.startswith("C2")])
    lower.labels.clear()
    upper.labels.clear()

    c.include(lower, dx=dx_c, dy=dy_c)
    c.include(upper, dx=grid(dx_c + adx), dy=grid(dy_c + ady), mirror_x=True)

    lx1, ly1, lx2, ly2 = lower.bbox()
    ux1, uy1, ux2, uy2 = upper.bbox()
    bx1 = grid(min(lx1 + dx_c, -ux2 + adx + dx_c))
    bx2 = grid(max(lx2 + dx_c, -ux1 + adx + dx_c))
    by1 = grid(min(ly1 + dy_c, uy1 + ady + dy_c))
    by2 = grid(max(ly2 + dy_c, uy2 + ady + dy_c))

    ya = grid(a_y_target) if a_y_target is not None else grid(by1 - 1.90 if a_dir == "south" else by2 + 1.90)
    yb3 = grid(b3_y_target) if b3_y_target is not None else grid(by2 + 1.90 if b_dir == "north" else by1 - 1.90)
    yb5 = grid(b5_y_target) if b5_y_target is not None else grid(by2 + 2.60 if b_dir == "north" else by1 - 2.60)

    for x, y in a_pts:
        c.wire("metal4", [(x, y), (x, ya)], a_w)
    if strap_a and len(a_pts) > 1:
        c.wire("metal4", [(a_pts[0][0], ya), (a_pts[-1][0], ya)], a_w)

    for x, y in b3_pts:
        c.wire("metal3", [(x, y), (x, yb3)], b3_w)
    if strap_b3 and len(b3_pts) > 1:
        c.wire("metal3", [(b3_pts[0][0], yb3), (b3_pts[-1][0], yb3)], b3_w)

    for x, y in b5_pts:
        c.wire("metal5", [(x, y), (x, yb5)], b5_w)
    if strap_b5 and len(b5_pts) > 1:
        c.wire("metal5", [(b5_pts[0][0], yb5), (b5_pts[-1][0], yb5)], b5_w)

    return {
        "a_pts": a_pts,
        "a5_pts": a5_pts,
        "ya": ya,
        "b3_pts": b3_pts,
        "yb3": yb3,
        "b5_pts": b5_pts,
        "yb5": yb5,
        "bbox": (bx1, by1, bx2, by2),
    }


def _strap_xpass_unit(
    c: Cell,
    prim: Cell,
    dx: float,
    dy: float,
    y_d_bus: float,
    y_s_bus: float,
) -> dict:
    """Place one 18-finger LVT-PMOS pass unit (`w=10.0, l=0.35, nf=18, guard=1`) with:
      - South-facing dual-via1 Drain (`vdrv`) M2 bus at `y_d_bus`
      - North-facing dual-via1 Source (`vdd`) M2 bus at `y_s_bus`, tied symmetrically
        to Left & Right vertical `nsubdiff` guard-ring body contacts!
      - North Gate (`vg`) M2 tap at `dy + 5.48`.
    """
    dx, dy = grid(dx), grid(dy)
    y_d_bus, y_s_bus = grid(y_d_bus), grid(y_s_bus)
    p = slc.clone_cell(prim)
    sd_xs = sorted({grid((r[0] + r[2]) / 2.0 + dx) for r in prim.rects["pdiffc"]})
    g_pts = sorted({(grid(x + dx), grid(y + dy)) for _, x, y, lbl in prim.labels if lbl.startswith("G")})
    # Left & Right vertical nsubdiff/locali guard ring centers (`dx +- 6.330`)
    nx_min = grid(min(r[0] for r in prim.rects["nsubdiff"]) + 0.085 + dx)
    nx_max = grid(max(r[2] for r in prim.rects["nsubdiff"]) - 0.085 + dx)
    p.labels.clear()
    c.include(p, dx=dx, dy=dy)

    d_xs = sd_xs[::2]  # 10 drain fingers -> vdrv (South)
    s_xs = sd_xs[1::2]  # 9 source fingers -> vdd (North)

    # Dual via1 rows on D (`y_d_bus +- 0.40`) for >20 mA EM margin
    for x in d_xs:
        c.via1(x, grid(y_d_bus - 0.400))
        c.via1(x, grid(y_d_bus + 0.400))
    c.wire("metal2", [(d_xs[0], y_d_bus), (d_xs[-1], y_d_bus)], 1.200)

    # Dual via1 rows on S (`y_s_bus +- 0.40`) + Left/Right body contacts straight on S M2 bus!
    for x in s_xs:
        c.via1(x, grid(y_s_bus - 0.400))
        c.via1(x, grid(y_s_bus + 0.400))
    for bx in (nx_min, nx_max):
        c.body_contact(bx, grid(y_s_bus - 0.400))
        c.body_contact(bx, grid(y_s_bus + 0.400))
    c.wire("metal2", [(nx_min, y_s_bus), (nx_max, y_s_bus)], 1.200)

    # Gate tap on top gate bar (`dy + 5.48`)
    gx = g_pts[0][0]
    gy = grid(g_pts[0][1] + 0.160)
    c.via1(gx, gy)
    return {
        "D": (d_xs[0], y_d_bus),
        "D_right": (d_xs[-1], y_d_bus),
        "S": (nx_min, y_s_bus),
        "S_right": (nx_max, y_s_bus),
        "G": (gx, gy),
        "d_xs": d_xs,
        "s_xs": s_xs,
    }


# ---------------------------------------------------------------------------
# Main Builder: `build_sst_vdrv_ldo_v6_strip`
# ---------------------------------------------------------------------------

def build_sst_vdrv_ldo_v6_strip(
    cache: PdkCache,
    add_ports: bool = True,
) -> tuple[Cell, dict]:
    """Build Slim-Strip Distributed 4-Level PMOS-Pass V_drv LDO (`sst_vdrv_ldo_v6_strip_pdk`).

    Returns `(cell, meta)` where `meta` exposes exact perimeter coordinates and spans
    for seamless welding onto the North edge of `serdes_tx_sst_driver_v6_r2_pdk`.
    """
    c = Cell()

    # Master envelope (`262.00 x 46.00 um = 12,052 um^2`)
    x_west = 0.000
    x_east = 262.000
    y_south = 0.000
    y_north = 46.000

    y_vdrv_s = 1.200     # South distributed VDRV M4+M5 bus (`[0.0..2.4]` flush South on M5!)
    y_vss_n = 44.700     # North full-width VSS M5+M3 bus (`[43.4..46.0]` flush North on M5!)
    y_vdd_bus = 9.800    # Collinear VDD M5 (`[8.6..11.0]`) + M3 (`y=10.0`) bus
    y_vdd_m3 = 10.000
    x_vss_w = 1.400      # West M1+M2 VSS return spine (clear of sw0/sw1 M3!)
    x_vss_mid = 193.200  # Central M3 VSS spine between mim_cd and OTA
    x_vdd_e = 259.000    # East/SE VDD M5 spine center (pad flush to x=262.0!)

    vdrv_x_lo = 12.000
    vdrv_x_hi = 240.000

    # =========================================================================
    # ZONE 1: 6x1 Distributed MIM Bypass Cap Wall (`Xc0..5`, 26x26 stacked MIM)
    # =========================================================================
    mim_cd = _place_stacked_mim_dir(
        c, cache, side=26.0, cols=6, rows=1,
        dx_c=98.500, dy_c=28.000,
        a_dir="south", b_dir="north",
        a_y_target=y_vdrv_s, b3_y_target=y_vss_n, b5_y_target=y_vss_n,
        a_w=1.20, b3_w=1.00, b5_w=1.60,
        strap_a=False, strap_b3=False, strap_b5=False,
    )
    # mim_cd plates: x in [2.695..191.545], y in [14.595..41.405]
    # a_pts:  x = [18.895, 50.385, 81.875, 113.365, 144.855, 176.345] -> straight South on M4 to y_vdrv_s!
    # b3_pts: x = [33.595, 65.085, 96.575, 128.065, 159.555, 191.045] -> straight North on M3 to y_vss_n!
    # b5_pts: x = [18.895, 50.385, 81.875, 113.365, 144.855, 176.345] -> straight North on M5 to y_vss_n!

    # Also drop M5 straight South from the 3 West-of-VDD `upper.C2` (`vdrv`!) bars (`a5_pts[1..3]`)
    # into the South M5 VDRV bus (`x ~ 35.9, 67.4, 98.9` — strictly West of VDD M5 at x>=128!).
    for ax5, ay5 in mim_cd["a5_pts"][1:4]:
        c.wire("metal5", [(ax5, y_vdrv_s), (ax5, ay5)], 1.600)

    # =========================================================================
    # GLOBAL NORTH VSS BUS (`y_vss_n = 44.600`) & SOUTH VDRV BUS (`y_vdrv_s = 1.600`)
    # =========================================================================
    # Full-width North VSS M5 (`y in [43.4..46.0]` flush!) & M3 (`y in [44.0..45.4]`)
    c.rect("metal5", x_west, grid(y_vss_n - 1.300), x_east, y_north)
    c.rect("metal3", x_west, grid(y_vss_n - 0.700), 258.500, grid(y_vss_n + 0.700))
    # Distributed via34_pillars along North VSS (strictly >= 1.99 um North of mim_cd & mim_cm!)
    vss_pillar_xs = [p[0] for p in mim_cd["b5_pts"]] + [x_vss_mid, 224.000, 256.500]
    for px in vss_pillar_xs:
        via34_pillar(c, px, y_vss_n, big=False)

    # Resistor ground collection rail on M1 ONLY at y=42.600 (keeps M2 100% open for North `vbg`!)
    y_res_vss_m1 = 42.600
    c.rect("metal1", x_vss_w, grid(y_res_vss_m1 - 0.350), x_vss_mid, grid(y_res_vss_m1 + 0.350))
    # Tie y_res_vss_m1 up to North VSS M3 (`y=44.700`) via M1+via1+via2 strictly clear of vbg (x=88.055)!
    for vx in (x_vss_w, 15.205, 30.800, 47.000, 62.600, 84.000, 120.000, 134.645, 148.100, 170.000, x_vss_mid):
        c.wire("metal1", [(vx, y_res_vss_m1), (vx, y_vss_n)], 0.440)
        c.via1(vx, y_vss_n)
        via2_clean(c, vx, y_vss_n)

    # Distributed South VDRV M5 (`y in [0.0..2.4]` flush!) + M4 (`y in [0.15..2.25]`) bus across [12.0..240.0]
    c.rect("metal5", vdrv_x_lo, y_south, vdrv_x_hi, grid(y_vdrv_s + 1.200))
    c.rect("metal4", vdrv_x_lo, grid(y_vdrv_s - 1.050), vdrv_x_hi, grid(y_vdrv_s + 1.050))
    for ax, _ in mim_cd["a_pts"]:
        via4_array(c, ax, y_vdrv_s, nx=1, ny=1)

    # =========================================================================
    # ZONE 2: 3D Under-MIM Horizontal Resistors (`<= M2` ONLY, 9 bars under mim_cd!)
    # =========================================================================
    # Strict discipline: vertical segments = M1, horizontal segments = M2!
    # Row R3 (`y = 36.000`): Xrt (68.30), Xrbld (20.00), Xrb (32.00)
    r_rt   = _place_res_1p41_horiz(c, cache, 68.30, dx=52.000,  dy=36.000, cw=True)   # R1=vbg(88.055), R2=vr11(15.945), B(15.205)
    r_rbld = _place_res_1p41_horiz(c, cache, 20.00, dx=122.000, dy=36.000, cw=False)  # R1=vdrv(110.095), R2=vss(133.905), B(134.645)
    r_rb   = _place_res_1p41_horiz(c, cache, 32.00, dx=164.000, dy=36.000, cw=True)   # R1=vbp(181.905), R2=vss(146.095), B(145.355)

    # Row R2 (`y = 28.000`): Xrs3 (5.05), Xrs2 (5.65), Xrs1 (4.80), Xrb0 (10.65), Xrfb1 (56.00)
    r_rs3  = _place_res_1p41_horiz(c, cache,  5.05, dx=24.000,  dy=28.000, cw=False)  # R1=vr11(19.570), R2=vr10(28.430), B(29.170)
    r_rs2  = _place_res_1p41_horiz(c, cache,  5.65, dx=40.000,  dy=28.000, cw=False)  # R1=vr10(35.270), R2=vr01(44.730), B(45.470)
    r_rs1  = _place_res_1p41_horiz(c, cache,  4.80, dx=56.000,  dy=28.000, cw=False)  # R1=vr01(51.695), R2=vr00(60.305), B(61.045)
    r_rb0  = _place_res_1p41_horiz(c, cache, 10.65, dx=76.000,  dy=28.000, cw=False)  # R1=vr00(68.770), R2=vss(83.230), B(83.970)
    # Xrfb1 (cw=True: R1=vfb East 181.905, R2=vdrv West 122.095, B=vss West 121.355)
    r_rfb1 = _place_res_1p41_horiz(c, cache, 56.00, dx=152.000, dy=28.000, cw=True)

    # Row R1 (`y = 20.000`): Xrfb2 (30.00, cw=True: R1=vfb East 181.905, R2=vss West 148.095, B=vss West 147.355)
    r_rfb2 = _place_res_1p41_horiz(c, cache, 30.00, dx=165.000, dy=20.000, cw=True)

    # --- Tie all 9 resistor bodies & grounded R2 ends straight North on M1 to y_res_vss_m1 (42.600)! ---
    def m1_up_to_vss(pt: tuple[float, float], x_col: float | None = None) -> None:
        px, py = pt
        xc = grid(x_col) if x_col is not None else px
        c.wire("metal1", [(px, py), (xc, py), (xc, y_res_vss_m1)], 0.340)

    # Row R3 VSS ties (straight North — zero intermediate pads!)
    m1_up_to_vss(r_rt["B"],    15.205)
    m1_up_to_vss(r_rbld["R2"], 134.645)
    m1_up_to_vss(r_rbld["B"],  134.645)
    m1_up_to_vss(r_rb["R2"],   145.355)
    m1_up_to_vss(r_rb["B"],    145.355)
    # Row R2 VSS ties (jog slightly East/West to clear R3 end-pads; pass cleanly over R3 poly bodies!)
    m1_up_to_vss(r_rs3["B"],   30.800)
    m1_up_to_vss(r_rs2["B"],   47.000)
    m1_up_to_vss(r_rs1["B"],   62.600)
    m1_up_to_vss(r_rb0["R2"],  84.000)
    m1_up_to_vss(r_rb0["B"],   84.000)
    m1_up_to_vss(r_rfb1["B"],  120.000)  # passes cleanly over Xrbld poly body (R1=110.1, R2=133.9!)
    # Row R1 VSS tie (Xrfb2.R2=148.095, B=147.355 -> up at x=148.100, >2.0 um clear of Xrb.R2=146.095!)
    m1_up_to_vss(r_rfb2["R2"], 148.100)
    m1_up_to_vss(r_rfb2["B"],  148.100)

    # --- Vbg port: straight North on M2 from Xrt.R1 (88.055, 36.0) flush to North perimeter (88.055, 46.000)! ---
    x_vbg = grid(r_rt["R1"][0])  # 88.055 (dead center of [60..140]!)
    c.via1(*r_rt["R1"])
    c.rect("metal2", grid(x_vbg - 0.250), grid(r_rt["R1"][1] - 0.250), grid(x_vbg + 0.250), y_north)

    # --- Feedback divider `vfb`: Xrfb1.R1 (181.905, 28.0) -> M1 South -> Xrfb2.R1 (181.905, 20.0) -> M2 East! ---
    x_vfb_join = grid(r_rfb1["R1"][0])  # 181.905
    y_vfb_out = 24.000
    c.wire("metal1", [r_rfb1["R1"], r_rfb2["R1"]], 0.340)
    c.via1(x_vfb_join, y_vfb_out)
    c.wire("metal2", [(x_vfb_join, y_vfb_out), (194.600, y_vfb_out)], 0.340)

    # --- Bias node `vbp`: Xrb.R1 (181.905, 36.0) -> M1 East to 185.0 -> M1 South to 16.6 -> via1 -> M2 East! ---
    y_vbp_out = 16.600
    c.wire("metal1", [r_rb["R1"], (185.000, r_rb["R1"][1]), (185.000, y_vbp_out)], 0.340)
    c.via1(185.000, y_vbp_out)
    c.wire("metal2", [(185.000, y_vbp_out), (194.600, y_vbp_out)], 0.340)

    # --- Resistor VDRV drops (`Xrbld.R1` at 110.095 & `Xrfb1.R2` at 122.095): straight South on M1 to y=4.600! ---
    y_xpass_d = 4.600
    for rx_pt in (r_rbld["R1"], r_rfb1["R2"]):
        c.wire("metal1", [rx_pt, (rx_pt[0], y_xpass_d)], 0.400)
        c.via1(rx_pt[0], y_xpass_d)

    # =========================================================================
    # ZONE 3: South Active Strip (`y in [1.5..13.7]`, MIM-free!)
    #   3A. 2-to-4 CMOS Decoder (`x=5.5..28.5`, M1-M3 ONLY!)
    #   3B. 4x LVT-NMOS Vref MUX (`x=34..56`, aligned under Xrs3..Xrb0!)
    #   3C. 3x 10.0/0.35 nf=18 LVT-PMOS Pass Device (`x=127..177`)
    # =========================================================================

    # --- 3A. 2-to-4 CMOS Decoder (`ROW_SER`, H=9.500, y_dec=3.200 -> y_vdd=12.700) ---
    row_dec = scc.ROW_SER
    y_dec = 3.200
    x_dec0 = 5.500
    dec_c = Cell()
    dec_p: dict[str, list[tuple[float, float, str]]] = {}
    xd = 0.0
    u_i0, xd = scc.place_inv(dec_c, cache, row_dec, xd, 1.0, 2.0, 1, 1, gap_l=0.60, trk_g=2)
    u_i1, xd = scc.place_inv(dec_c, cache, row_dec, xd, 1.0, 2.0, 1, 1, gap_l=0.80, trk_g=2)
    dec_p.setdefault("sw0",  []).append((*u_i0["a"], "metal1"))
    dec_p.setdefault("sw0b", []).append((*u_i0["y"], "metal1"))
    dec_p.setdefault("sw1",  []).append((*u_i1["a"], "metal1"))
    dec_p.setdefault("sw1b", []).append((*u_i1["y"], "metal1"))
    y2_dec = row_dec.y_tracks[2]
    # Order decoder outputs s11, s10, s01, s00 (West -> East) matching Xsw11..Xsw00!
    for a_n, b_n, s_n in (("sw1", "sw0", "s11"), ("sw1", "sw0b", "s10"), ("sw1b", "sw0", "s01"), ("sw1b", "sw0b", "s00")):
        un, xd = scc.place_nand2(dec_c, cache, row_dec, xd, 1.0, 2.0, 1, 1, gap_l=0.80, trk_a=1, trk_b=3)
        ui, xd = scc.place_inv(dec_c, cache, row_dec, xd, 1.6, 3.2, 1, 1, gap_l=0.68, trk_g=2)
        dec_c.wire("metal1", [(un["y_col_x"], y2_dec), ui["a"]], W_M1)
        dec_p.setdefault(a_n, []).append((*un["a"], "metal1"))
        dec_p.setdefault(b_n, []).append((*un["b"], "metal1"))
        dec_p.setdefault(s_n, []).append((*ui["y"], "metal1"))
    x_dec_r = grid(x_dec0 + xd + 0.800)
    scc.finish_cmos_row(dec_c, row_dec, -0.800, grid(x_dec_r - x_dec0), tap_pitch=2.0)
    mapped_dec = v5b._add_row_transformed(c, dec_c, dec_p, x_dec0, y_dec, False, False)

    # Tie Decoder VSS (y=3.200) -> West M1+M2 VSS spine (x_vss_w=1.400) straight North to y_res_vss_m1 (42.600)!
    c.wire("metal1", [(x_vss_w, y_dec), (x_dec0 - 0.800, y_dec)], 0.500)
    c.wire("metal1", [(x_vss_w, y_dec), (x_vss_w, y_res_vss_m1)], 0.600)
    c.via1(x_vss_w, y_dec)
    c.via1(x_vss_w, y_res_vss_m1)
    c.wire("metal2", [(x_vss_w, y_dec), (x_vss_w, y_res_vss_m1)], 0.600)

    # Tie Decoder VDD (y_dec_vdd = 12.700) East on M2 -> jog down at x=125.0 -> Xpass.S VDD bus (y=10.000)!
    y_dec_vdd = grid(y_dec + row_dec.height)  # 12.700
    c.via1(x_dec_r - 0.300, y_dec_vdd)
    c.wire("metal2", [(x_dec_r - 0.300, y_dec_vdd), (125.000, y_dec_vdd), (125.000, y_vdd_m3)], 0.440)

    # Deterministic M2-vertical / M3-horizontal routing for decoder (ZERO M4 so mim_cd a_pts[0] passes cleanly!)
    y_sw1_port = 5.400
    y_sw1b_trk = 6.300
    y_sw0_port = 7.450
    y_sw0b_trk = 8.450
    dec_trks = {
        "sw1":  y_sw1_port,
        "sw1b": y_sw1b_trk,
        "sw0":  y_sw0_port,
        "sw0b": y_sw0b_trk,
    }
    for nm, yt in dec_trks.items():
        xs = []
        for px, py, _ in mapped_dec[nm]:
            c.via1(px, py)
            if abs(py - yt) > 0.01:
                c.wire("metal2", [(px, py), (px, yt)], 0.300)
            via2_clean(c, px, yt)
            xs.append(px)
        x_lo = x_west if nm in ("sw0", "sw1") else min(xs)
        if nm in ("sw0", "sw1"):
            c.rect("metal3", x_west, grid(yt - 0.180), grid(max(xs) + 0.180), grid(yt + 0.180))
        else:
            c.wire("metal3", [(x_lo, yt), (max(xs), yt)], 0.360)

    # Expose unobstructed sw1 South-tap point at (x_sw1_tap=3.200, y_sw1_port=5.400) strictly West of Decoder & VDRV!
    x_sw1_tap = 3.200
    via3_pad(c, x_sw1_tap, y_sw1_port)

    # --- 3B. 4x LVT-NMOS Vref MUX Switches (`Xsw11, Xsw10, Xsw01, Xsw00`, y_sw=6.200) ---
    p_sw = cache.device(N_LVT, dict(w=2.0, l=0.15, nf=1, m=1, conn_gates=1, guard=1))
    sw_xs = [34.000, 41.000, 48.000, 55.000]
    y_sw_row = 6.200
    sel_trks = {"s11": 9.400, "s10": 10.300, "s01": 11.200, "s00": 12.100}
    u_sws: dict[str, dict] = {}
    for sx, vr_n, sel_n in zip(sw_xs, ("vr11", "vr10", "vr01", "vr00"), ("s11", "s10", "s01", "s00")):
        u_sw = sab._strap_mos_guard1(c, p_sw, "ndiffc", sx, y_sw_row, tie_sb=False)
        u_sws[vr_n] = u_sw
        # Route decoder output `sel_n` on M2 up to its dedicated M3 track -> East -> via2 -> M2 down to Xsw.G!
        dx_p, dy_p, _ = mapped_dec[sel_n][0]
        yt = sel_trks[sel_n]
        c.via1(dx_p, dy_p)
        c.wire("metal2", [(dx_p, dy_p), (dx_p, yt)], 0.300)
        via2_clean(c, dx_p, yt)
        gx, gy = u_sw["G"]
        c.wire("metal3", [(dx_p, yt), (gx, yt)], 0.360)
        via2_clean(c, gx, yt)
        c.wire("metal2", [(gx, gy), (gx, yt)], 0.300)

    # Tie all 4 switch bodies (`y=4.415`) on M2 West -> Decoder VSS (`y=3.200`)!
    y_sw_b = u_sws["vr11"]["B"][1]  # 4.415
    c.wire("metal2", [(30.200, y_sw_b), u_sws["vr00"]["B"]], 0.340)
    c.wire("metal2", [(30.200, y_dec), (30.200, y_sw_b)], 0.340)
    c.via1(30.200, y_dec)
    c.wire("metal1", [(x_dec_r - 0.500, y_dec), (30.200, y_dec)], 0.440)

    # Wire Vref ladder taps (`vr11, vr10, vr01, vr00`):
    # Series join on horizontal M2 at y = 23.0, 22.0, 21.0, 20.0 -> vertical M1 straight South to Xsw.S!
    # Vertical M1 drop is at `x_drop = sx - 1.90` (strictly clear of Xsw guard ring `sx - 1.055`!)
    # and passes cleanly UNDER M2 (`vref`, `VDD_dec`) & M3 (`s11..s00`)!
    def connect_vr_tap(
        hi_pt: tuple[float, float],
        lo_pt: tuple[float, float],
        y_m2: float,
        u_sw: dict,
        x_drop: float,
    ) -> None:
        # Both hi_pt and lo_pt are resistor M1 pins
        c.wire("metal1", [hi_pt, (hi_pt[0], y_m2)], 0.340)
        c.via1(hi_pt[0], y_m2)
        c.wire("metal1", [lo_pt, (lo_pt[0], y_m2)], 0.340)
        c.via1(lo_pt[0], y_m2)
        xs_m2 = [hi_pt[0], lo_pt[0], x_drop]
        c.wire("metal2", [(min(xs_m2), y_m2), (max(xs_m2), y_m2)], 0.340)
        c.via1(x_drop, y_m2)
        sx_pin, sy_pin = u_sw["S"]
        c.wire("metal1", [(x_drop, y_m2), (x_drop, sy_pin)], 0.340)
        c.via1(x_drop, sy_pin)
        c.wire("metal2", [(x_drop, sy_pin), (sx_pin, sy_pin)], 0.300)

    # vr11: Xrt.R2 (15.945, 36.0) -> M1 to 32.0 -> M2 East to 19.570 -> M1 to Xrs3.R1 (19.570, 28.0) -> drop to Xsw11!
    c.wire("metal1", [r_rt["R2"], (r_rt["R2"][0], 32.000)], 0.340)
    c.via1(r_rt["R2"][0], 32.000)
    c.wire("metal2", [(r_rt["R2"][0], 32.000), (r_rs3["R1"][0], 32.000)], 0.340)
    c.via1(r_rs3["R1"][0], 32.000)
    c.wire("metal1", [(r_rs3["R1"][0], 32.000), r_rs3["R1"]], 0.340)
    # Now drop vr11 from Xrs3.R1 (19.570, 28.0) at y_m2=23.0 -> x_drop=32.1 -> Xsw11.S!
    y_m2_11 = 23.000
    x_drop_11 = grid(sw_xs[0] - 1.900)  # 32.100
    c.wire("metal1", [r_rs3["R1"], (r_rs3["R1"][0], y_m2_11)], 0.340)
    c.via1(r_rs3["R1"][0], y_m2_11)
    c.wire("metal2", [(r_rs3["R1"][0], y_m2_11), (x_drop_11, y_m2_11)], 0.340)
    c.via1(x_drop_11, y_m2_11)
    c.wire("metal1", [(x_drop_11, y_m2_11), (x_drop_11, u_sws["vr11"]["S"][1])], 0.340)
    c.via1(x_drop_11, u_sws["vr11"]["S"][1])
    c.wire("metal2", [(x_drop_11, u_sws["vr11"]["S"][1]), u_sws["vr11"]["S"]], 0.300)

    connect_vr_tap(r_rs3["R2"], r_rs2["R1"], 22.000, u_sws["vr10"], grid(sw_xs[1] - 1.900))
    connect_vr_tap(r_rs2["R2"], r_rs1["R1"], 21.000, u_sws["vr01"], grid(sw_xs[2] - 1.900))
    connect_vr_tap(r_rs1["R2"], r_rb0["R1"], 20.000, u_sws["vr00"], grid(sw_xs[3] - 1.900))

    # Strap all 4 switch drains (`vref`, y=6.890) -> East to x=58.0 -> M1 underpass under VDD_dec M2 -> M2 East to OTA!
    y_vref_bus = 15.200
    y_sw_d = u_sws["vr00"]["D"][1]
    c.wire("metal2", [u_sws["vr11"]["D"], u_sws["vr00"]["D"]], 0.340)
    c.wire("metal2", [u_sws["vr00"]["D"], (58.000, y_sw_d)], 0.340)
    c.via1(58.000, y_sw_d)
    c.wire("metal1", [(58.000, y_sw_d), (58.000, y_vref_bus)], 0.340)
    c.via1(58.000, y_vref_bus)
    c.wire("metal2", [(58.000, y_vref_bus), (193.500, y_vref_bus)], 0.340)

    # --- 3C. Wide LVT-PMOS Pass Device `Xpass` (`3x 10.0/0.35 nf=18 = 540/0.35`, `guard=1`) ---
    p_pass = cache.device(P_LVT, dict(w=10.0, l=0.35, nf=18, m=1, conn_gates=1, guard=1))
    y_pass = 7.600  # bbox y in [1.505..13.695], strictly MIM-free (< 14.595)!
    pass_xs = [134.000, 152.000, 170.000]
    u_passes = [_strap_xpass_unit(c, p_pass, px, y_pass, y_xpass_d, y_vdd_m3) for px in pass_xs]
    # Unified N-well across all 3 pass units for clean LDE symmetry!
    c.rect("nwell", grid(pass_xs[0] - 6.595), grid(y_pass - 6.095), grid(pass_xs[-1] + 6.595), grid(y_pass + 6.095))

    # Heavy VDRV bus along Xpass.D (`y_xpass_d = 4.600`) -> joins Xrbld/Xrfb1 M1 drops -> M4 straight South to y_vdrv_s!
    c.wire("metal2", [(r_rbld["R1"][0], y_xpass_d), (u_passes[-1]["D_right"][0], y_xpass_d)], 1.200)
    c.wire("metal3", [(u_passes[0]["D"][0], y_xpass_d), (u_passes[-1]["D_right"][0], y_xpass_d)], 1.200)
    for px in pass_xs:
        for ox in (-4.0, -2.0, 0.0, +2.0, +4.0):
            via2_clean(c, grid(px + ox), y_xpass_d)
        via3_array(c, px, y_xpass_d, nx=3, ny=2)
        c.wire("metal4", [(px, y_vdrv_s), (px, y_xpass_d)], 2.200)
        via4_array(c, px, y_vdrv_s, nx=1, ny=1)

    # Heavy VDD bus along Xpass.S (`y_vdd_m3 = 10.000`) -> collinear with OTA Row O3 & East/SE M5 VDD!
    c.wire("metal2", [(125.000, y_vdd_m3), (231.400, y_vdd_m3)], 1.200)
    c.wire("metal3", [(u_passes[0]["S"][0], y_vdd_m3), (x_vdd_e, y_vdd_m3)], 1.400)
    for px in pass_xs:
        for ox in (-4.0, -2.0, 0.0, +2.0, +4.0):
            via2_clean(c, grid(px + ox), y_vdd_m3)
        via3_array(c, px, y_vdd_bus, nx=3, ny=2)
        via4_array(c, px, y_vdd_bus, nx=1, ny=1)

    # Heavy horizontal VDD M5 bus (`y_vdd_bus = 9.800`, [8.6..11.0]) from Xpass[0] all the way to East edge (262.0)!
    c.rect("metal5", grid(pass_xs[0] - 2.000), grid(y_vdd_bus - 1.200), x_east, grid(y_vdd_bus + 1.200))
    # Solid East & South-East VDD M5 landing pad (`x in [254.0..262.0], y in [0.0..12.0]`, flush East & South!)
    c.rect("metal5", 254.000, y_south, x_east, 12.000)
    via34_pillar(c, x_vdd_e, y_vdd_bus, big=False)
    via34_pillar(c, x_vdd_e, 3.600, big=False)
    c.wire("metal3", [(x_vdd_e, 3.600), (x_vdd_e, y_vdd_m3)], 1.600)
    # Also stitch VDD M5 <-> M3 at x=231.0 (West of vdrv M4 drop at 235.0, East of OTA Row O3!)
    via34_pillar(c, 231.000, y_vdd_bus, big=False)

    # Strap all 3 Xpass gates (`vg`, y=13.080) horizontally on M2 straight East into OTA router at (192.4, 13.080)!
    y_pass_g = u_passes[0]["G"][1]  # 13.080
    c.wire("metal2", [u_passes[0]["G"], (192.400, y_pass_g)], 0.440)

    # =========================================================================
    # ZONE 4: East Bay (`x in [193..262]`) — Symmetrical PMOS-Input OTA + Miller Cap + Xrz
    # =========================================================================
    all_nets: dict[str, list[tuple[float, float, str]]] = {}

    def add_pt(net: str, pt: tuple[float, float], lyr: str = "metal2") -> None:
        all_nets.setdefault(net, []).append((grid(pt[0]), grid(pt[1]), lyr))

    def tap_mos(u: dict, term: str, dx_off: float) -> tuple[float, float]:
        px, py = u[term]
        pt = (grid(px + dx_off), py)
        if abs(dx_off) > 0.01:
            c.wire("metal2", [(px, py), pt], 0.340)
        return pt

    # Register West-entering signals into OTA ManhattanRouter (staggered in X so M4 never collides!)
    add_pt("vg",   (192.400, y_pass_g),   "metal2")
    add_pt("vref", (193.500, y_vref_bus), "metal2")
    add_pt("vbp",  (194.600, y_vbp_out),  "metal2")
    add_pt("vfb",  (194.600, y_vfb_out),  "metal2")

    # Central VSS M3 spine (`x_vss_mid = 193.200`) from North VSS (44.6) down to OTA Row O1 VSS (34.0)
    c.wire("metal3", [(x_vss_mid, 34.000), (x_vss_mid, y_vss_n)], 1.200)

    # --- Sub-bay E1: Symmetrical PMOS-Input OTA (`x in [195.6..230.0]`, MIM-free!) ---
    # Row O3 (South, y_o3=11.200): Xbp0 (16/0.5 nf=4), Xtail/Xp3/Xp4 (32/0.5 nf=8), S=VDD at y=10.000!
    p_p4 = cache.device(P_STD, dict(w=4.0, l=0.50, nf=4, m=1, conn_gates=1, guard=1))
    p_p8 = cache.device(P_STD, dict(w=4.0, l=0.50, nf=8, m=1, conn_gates=1, guard=1))
    y_o3 = 11.200
    u_bp0  = sab._strap_mos_guard1(c, p_p4, "pdiffc", 198.000, y_o3, tie_sb=True)
    u_tail = sab._strap_mos_guard1(c, p_p8, "pdiffc", 206.000, y_o3, tie_sb=True)
    u_p3   = sab._strap_mos_guard1(c, p_p8, "pdiffc", 216.000, y_o3, tie_sb=True)
    u_p4   = sab._strap_mos_guard1(c, p_p8, "pdiffc", 226.000, y_o3, tie_sb=True)
    # Unified N-well across Row O3 PMOS
    c.rect("nwell", 195.400, grid(y_o3 - 3.200), 230.200, grid(y_o3 + 3.200))
    # Tie Row O3 S (y=10.000) directly onto collinear VDD M2+M3 bus!
    for vx in (198.000, 206.000, 216.000, 226.000):
        via2_clean(c, vx, y_vdd_m3)
    c.wire("metal2", [u_bp0["G"], u_tail["G"]], 0.340)
    c.wire("metal2", [u_p3["G"], u_p4["G"]], 0.340)
    add_pt("vbp",  tap_mos(u_bp0,  "D", +1.400), "metal2")
    add_pt("vbp",  tap_mos(u_bp0,  "G", -1.000), "metal2")
    add_pt("tail", tap_mos(u_tail, "D", +1.400), "metal2")
    add_pt("n3",   tap_mos(u_p3,   "D", +1.400), "metal2")
    add_pt("n3",   tap_mos(u_p3,   "G", -1.400), "metal2")
    add_pt("vg",   tap_mos(u_p4,   "D", +1.400), "metal2")

    # Row O2 (Middle, y_o2=24.000): ABBA PMOS-LVT Diff Pair `Xinp` (outer) & `Xinn` (inner), unified N-well!
    p_dp = cache.device(P_LVT, dict(w=4.0, l=0.50, nf=6, m=1, conn_gates=1, guard=1))
    xs_o2 = [200.000, 208.400, 216.800, 225.200]
    y_o2 = 24.000
    u_ip_l = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o2[0], y_o2, tie_sb=False)
    u_in_l = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o2[1], y_o2, tie_sb=False)
    u_in_r = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o2[2], y_o2, tie_sb=False)
    u_ip_r = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o2[3], y_o2, tie_sb=False)
    # Oversized shared N-well across all 4 ABBA diff-pair segments (`>= 1.0 um` active-to-well LDE margin!)
    c.rect("nwell", grid(xs_o2[0] - 3.600), grid(y_o2 - 3.400), grid(xs_o2[-1] + 3.600), grid(y_o2 + 3.400))
    # Common `tail` source bus across all 4 segments + common N-well body tie (`VDD`) to x_vdd_ota = 231.0
    c.wire("metal2", [(u_ip_l["S"][0], u_ip_l["S"][1]), (u_ip_r["S_right"][0], u_ip_l["S"][1])], 0.440)
    add_pt("tail", (grid(u_ip_l["S"][0] + 3.500), u_ip_l["S"][1]), "metal2")
    y_dp_b = u_ip_l["B"][1]  # 21.170
    c.wire("metal2", [(u_ip_l["B"][0], y_dp_b), (231.000, y_dp_b)], 0.440)
    via2_clean(c, 231.000, y_dp_b)
    c.wire("metal3", [(231.000, y_vdd_m3), (231.000, y_dp_b)], 0.800)
    # Direct M2 straps for inner pair `Xinn` gates (`vref`) & drains (`n2`)
    c.wire("metal2", [u_in_l["G"], u_in_r["G"]], 0.340)
    c.wire("metal2", [u_in_l["D"], u_in_r["D"]], 0.340)
    for seg in (u_ip_l, u_ip_r):
        add_pt("vfb", tap_mos(seg, "G", -0.800), "metal2")
        add_pt("n1",  tap_mos(seg, "D", +1.400), "metal2")
    add_pt("vref", tap_mos(u_in_l, "G", 0.000), "metal2")
    add_pt("n2",   tap_mos(u_in_r, "D", +1.400), "metal2")

    # Row O1 (North, y_o1=36.200): 4x NMOS mirrors `Xn3, Xn4, Xn1, Xn2` (S=VSS -> Central VSS spine!)
    p_n4 = cache.device(N_STD, dict(w=4.0, l=0.50, nf=4, m=1, conn_gates=1, guard=1))
    y_o1 = 36.200
    u_n3 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o2[0], y_o1, tie_sb=True)
    u_n4 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o2[1], y_o1, tie_sb=True)
    u_n1 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o2[2], y_o1, tie_sb=True)
    u_n2 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o2[3], y_o1, tie_sb=True)
    c.rect("pwell", grid(xs_o2[0] - 2.800), grid(y_o1 - 3.200), grid(xs_o2[-1] + 2.800), grid(y_o1 + 3.200))
    # Shared NMOS VSS source bus -> West into x_vss_mid (193.200) M3 spine!
    y_o1_s = u_n3["S"][1]  # 35.000
    c.wire("metal2", [(x_vss_mid, y_o1_s), (u_n2["S_right"][0], y_o1_s)], 0.560)
    via2_clean(c, x_vss_mid, y_o1_s)
    # Direct M2 gate straps (`Xn3.G==Xn4.G -> n2`, `Xn1.G==Xn2.G -> n1`)
    c.wire("metal2", [u_n3["G"], u_n4["G"]], 0.340)
    c.wire("metal2", [u_n1["G"], u_n2["G"]], 0.340)
    add_pt("n2", tap_mos(u_n3, "D", +1.400), "metal2")
    add_pt("n2", tap_mos(u_n3, "G", -1.400), "metal2")
    add_pt("n3", tap_mos(u_n4, "D", +1.400), "metal2")
    add_pt("n1", tap_mos(u_n1, "D", +1.400), "metal2")
    add_pt("n1", tap_mos(u_n1, "G", -1.400), "metal2")
    add_pt("vg", tap_mos(u_n2, "D", +1.400), "metal2")

    # --- Sub-bay E2: 20x20 Stacked MIM1+MIM2 Miller Cap (`Xcm1/2`) + Under-MIM `Xrz` (`l=12.0`) ---
    # mim_cm centered at (246.500, 29.000): plates x in [232.42..257.77], y in [18.595..39.405]
    #   - Inner plate `a` (M4) = `cm1` -> exits NORTH to y=41.000
    #   - Outer plates `b3` (M3) + `b5` (M5) = `vdrv` -> exit SOUTH to y=15.800 -> M4 drop at x=235.0 (under VDD M5!) -> y_vdrv_s!
    y_cm_a = 41.000
    y_cm_b = 15.800
    mim_cm = _place_stacked_mim_dir(
        c, cache, side=20.0, cols=1, rows=1,
        dx_c=246.500, dy_c=29.000,
        a_dir="north", b_dir="south",
        a_y_target=y_cm_a, b3_y_target=y_cm_b, b5_y_target=y_cm_b,
        a_w=0.80, b3_w=0.80, b5_w=1.60,
    )
    ax_cm = mim_cm["a_pts"][0][0]   # 245.620
    bx3_cm = mim_cm["b3_pts"][0][0]  # 257.320
    bx5_cm = mim_cm["b5_pts"][0][0]  # 245.620

    # Stitch mim_cm outer plates `b5` (M5) + `b3` (M3) -> M4 at (245.620, 15.800) -> West to x=235.0 -> South to South VDRV bus!
    x_cm_vdrv_drop = 235.000
    via4_array(c, bx5_cm, y_cm_b, nx=1, ny=1)
    via3_array(c, bx5_cm, y_cm_b, nx=2, ny=2)
    c.wire("metal3", [(bx5_cm, y_cm_b), (bx3_cm, y_cm_b)], 0.800)
    c.wire("metal4", [(bx5_cm, y_cm_b), (x_cm_vdrv_drop, y_cm_b), (x_cm_vdrv_drop, y_vdrv_s)], 1.000)
    via4_array(c, x_cm_vdrv_drop, y_vdrv_s, nx=1, ny=1)

    # 10th Resistor: `Xrz` (`l=12.0`, 17.82x3.07 um horizontal) tucked directly UNDER `mim_cm` (`<= M2` only!)
    # CCW90 -> R1 West (238.595 -> vg!), R2 East (254.405 -> cm1!), B East (255.145 -> vss!)
    r_rz = _place_res_1p41_horiz(c, cache, 12.00, dx=246.500, dy=29.000, cw=False, add_via1=True)
    # Xrz.B -> straight North on M2 at x=256.500 -> via2_clean into North VSS M3 at (256.500, 44.600)!
    c.wire("metal2", [r_rz["B"], (256.500, r_rz["B"][1]), (256.500, y_vss_n)], 0.340)
    via2_clean(c, 256.500, y_vss_n)
    # Xrz.R2 (`cm1`) -> straight North on M2 to y=41.000 -> West to (ax_cm, 41.000) -> via2+via3 onto mim_cm `a` M4!
    c.wire("metal2", [r_rz["R2"], (r_rz["R2"][0], y_cm_a), (ax_cm, y_cm_a)], 0.400)
    via2_clean(c, ax_cm, y_cm_a)
    via3_pad(c, ax_cm, y_cm_a)
    # Xrz.R1 (`vg`) -> straight West on M2 (`7.8 um`!) into OTA router at (229.8, 29.0)!
    c.wire("metal2", [(229.800, r_rz["R1"][1]), r_rz["R1"]], 0.400)
    add_pt("vg", (229.800, r_rz["R1"][1]), "metal2")

    # --- Route all 8 East-Bay OTA nets via ManhattanRouter (M3 horiz + M4 vert, x in [194..230]) ---
    raw_tracks = [grid(13.000 + 0.900 * k) for k in range(int((41.800 - 13.000) / 0.900) + 1)]
    m3_tracks = [yt for yt in raw_tracks if yt >= 13.000 and yt <= 41.800]
    router = ManhattanRouter(m3_tracks, m4_min_pitch=0.920)
    # Reserve central VSS M3 spine, East OTA VDD M3 spine & pillar, and mim_cm box!
    for yt in m3_tracks:
        if yt >= 33.0:
            router.reserve_m3_pad(x_vss_mid, yt, "__vss_mid__")
        if yt <= 22.5:
            router.reserve_m3_pad(231.000, yt, "__vdd_ota__")
        if 17.5 <= yt <= 41.5:
            router.reserve_m3_span(yt, 232.000, 258.500, "__mim_cm__")
    for xr in range(232, 259, 1):
        router.reserve_m4_seg(float(xr), 14.5, 42.0, "__mim_cm__")
    router.reserve_m4_seg(231.000, 8.0, 11.6, "__vdd_pil__")
    router.pre_register_nets(all_nets)
    pref_ota = {
        "vg":   29.200,
        "vbp":  16.600,
        "vref": 18.400,
        "vfb":  28.300,
        "tail": 20.200,
        "n1":   31.000,
        "n2":   31.900,
        "n3":   32.800,
    }
    for net_name, plist in sorted(all_nets.items(), key=lambda kv: (0 if kv[0] in ("vg", "vfb", "vref") else 1, len(kv[1]))):
        router.route_net(c, net_name, plist, pref_y=pref_ota.get(net_name))

    # =========================================================================
    # PERIMETER PORTS (exact 6 schematic ports: vbg, sw0, sw1, vdrv, vdd, vss)
    # =========================================================================
    port_locs = {
        "vbg":  ("metal2", x_vbg,       y_north),
        "sw0":  ("metal3", x_west,      y_sw0_port),
        "sw1":  ("metal3", x_west,      y_sw1_port),
        "vdrv": ("metal5", 134.000,     y_south),
        "vdd":  ("metal5", x_east,      y_vdd_bus),
        "vss":  ("metal5", x_west,      y_vss_n),
    }
    if add_ports:
        for pnm in ("vbg", "sw0", "sw1", "vdrv", "vdd", "vss"):
            lyr, px, py = port_locs[pnm]
            c.port(pnm, lyr, px, py)

    bb = tuple(round(v, 3) for v in c.bbox())
    meta = {
        "bbox": bb,
        "width_um": round(bb[2] - bb[0], 3),
        "height_um": round(bb[3] - bb[1], 3),
        "ports": port_locs,
        "y_vdrv_s": y_vdrv_s,
        "y_vss_n": y_vss_n,
        "y_vdd_bus": y_vdd_bus,
        "x_vdd_e": x_east,
        "vdd_se_box": (254.000, y_south, x_east, 12.000),
        "vdrv_x_span": (vdrv_x_lo, vdrv_x_hi),
        "vdrv_tap_xs": [p[0] for p in mim_cd["a_pts"]] + pass_xs + [x_cm_vdrv_drop],
        "vbg": (x_vbg, y_north),
        "sw0": (x_west, y_sw0_port),
        "sw1": (x_west, y_sw1_port),
        "sw1_south_tap": ("metal4", x_sw1_tap, y_sw1_port),
        "vdrv": (134.000, y_south),
        "vdd": (x_east, y_vdd_bus),
        "vss": (x_west, y_vss_n),
    }
    return c, meta


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skip-review", action="store_true")
    ap.add_argument("--skip-png", action="store_true")
    args = ap.parse_args()

    VARIANT_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(RESULTS_DIR / "_pdk_cache")

    mag_path = VARIANT_DIR / f"{CELL_NAME}.mag"
    ref_path = VARIANT_DIR / f"{CELL_NAME}_ref.spice"
    png_path = VARIANT_DIR / f"{CELL_NAME}.png"
    review_dir = RESULTS_DIR / "review" / CELL_NAME

    print(f"=== Building {CELL_NAME} (from {SRC_SUBCKT}) ===", flush=True)
    cell, meta = build_sst_vdrv_ldo_v6_strip(cache, add_ports=True)
    cell.write(mag_path)
    expected_ports = v6b.generate_ref_spice_v6(SRC_SUBCKT, CELL_NAME, ref_path)
    print(f"  BBox: {meta['bbox']} -> {meta['width_um']:.3f} x {meta['height_um']:.3f} um ({meta['width_um']*meta['height_um']:,.1f} um^2)", flush=True)

    if not args.skip_png:
        slc.render_png_plot_mag(mag_path, png_path)
        print(f"  PNG:  {png_path}", flush=True)

    if args.skip_review:
        return

    print(f"=== Running independent review (`review_cell.py --rc`) ===", flush=True)
    rev = slc.run_independent_review(mag_path, ref_path, review_dir, timeout_s=180)
    chk = v4b._parse_check_log(review_dir / "check.log")
    fp = v4b._count_floating_poly(mag_path)
    lvs_log = review_dir / f"{CELL_NAME}_lvs.log"
    lvs_txt = lvs_log.read_text() if lvs_log.exists() else ""
    lvs_match = "Circuits match uniquely" in lvs_txt
    lvs_prop_err = "Property errors were found" in lvs_txt
    w_um, h_um = round(rev["size_um"][0], 3), round(rev["size_um"][1], 3)
    pcaps = rev.get("parasitics", {}).get("port_caps_fF", {})

    summary = {
        "cell": CELL_NAME,
        "source_subckt": SRC_SUBCKT,
        "mag": str(mag_path.relative_to(slc.REPO)),
        "ref_spice": str(ref_path.relative_to(slc.REPO)),
        "png": str(png_path.relative_to(slc.REPO)) if not args.skip_png else None,
        "pex_spice": str((review_dir / f"{CELL_NAME}_pex.spice").relative_to(slc.REPO)),
        "rcx_spice": str((review_dir / f"{CELL_NAME}_rcx.spice").relative_to(slc.REPO)),
        "bbox_um": list(meta["bbox"]),
        "width_um": w_um,
        "height_um": h_um,
        "area_um2": round(w_um * h_um, 2),
        "aspect_ratio": round(w_um / max(h_um, 1e-6), 2),
        "expected_port_count": len(expected_ports),
        "exported_port_count": len(rev["ports"]),
        "exported_ports": rev["ports"],
        "ports": {k: list(v) for k, v in meta["ports"].items()},
        "interface_meta": {
            "y_vdrv_s": meta["y_vdrv_s"],
            "y_vss_n": meta["y_vss_n"],
            "y_vdd_bus": meta["y_vdd_bus"],
            "x_vdd_e": meta["x_vdd_e"],
            "vdd_se_box": list(meta["vdd_se_box"]),
            "vdrv_x_span": list(meta["vdrv_x_span"]),
            "sw1_south_tap": list(meta["sw1_south_tap"]),
        },
        "physical_passed": rev["physical_passed"],
        "drc_total": chk["drc_total"],
        "floating_poly": fp,
        "lvs_match": lvs_match,
        "lvs_property_errors": lvs_prop_err,
        "rc_devices_preserved": rev.get("rc", {}).get("devices_preserved", False),
        "port_caps_fF": pcaps,
        "merged_device_count": chk["merged_device_count"],
        "net_count": chk["net_count"],
    }
    out_json = VARIANT_DIR / "ldo_strip_summary.json"
    out_json.write_text(json.dumps(summary, indent=2) + "\n")
    print(
        f"  RESULT {CELL_NAME}: {w_um:.2f}x{h_um:.2f}um ({w_um*h_um:,.1f}um^2) | "
        f"DRC={chk['drc_total']} FP={fp} LVS={lvs_match} prop_err={lvs_prop_err} | "
        f"ports={len(rev['ports'])}/{len(expected_ports)} phys={rev['physical_passed']} "
        f"rc_ok={summary['rc_devices_preserved']}",
        flush=True,
    )
    print(f"  Summary: {out_json}", flush=True)


if __name__ == "__main__":
    main()
